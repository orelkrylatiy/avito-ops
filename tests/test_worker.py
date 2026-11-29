"""Offline tests: no Avito network, browser, Telegram or secrets."""
import asyncio
import tempfile
import unittest
from pathlib import Path

from avito_worker.adapters import FixtureReader, CDPReader
from avito_worker.core import run_once
from avito_worker.guards import OperationBlocked, ReconRequired, cdp_endpoint, guarded_send
from avito_worker.models import Chat, Message
from avito_worker.store import Store

FIXTURES = Path(__file__).parent / "fixtures"


class WorkerTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.store = Store(Path(self.tmp.name) / "state.sqlite3")

    def tearDown(self):
        self.store.close()
        self.tmp.cleanup()

    def run_reader(self, fixture, bootstrap=False):
        return asyncio.run(run_once(FixtureReader(FIXTURES / fixture), self.store, bootstrap=bootstrap))

    def test_requires_explicit_initial_seed(self):
        with self.assertRaises(RuntimeError):
            self.run_reader("inbox-initial.json")

    def test_no_historical_tasks_then_one_new_lead(self):
        self.assertEqual(self.run_reader("inbox-initial.json", bootstrap=True)["review_tasks"], 0)
        self.assertEqual(self.run_reader("inbox-new.json")["review_tasks"], 1)
        self.assertEqual(self.run_reader("inbox-new.json")["review_tasks"], 0)
        self.assertEqual(len(self.store.tasks()), 1)
        self.assertEqual(self.store.tasks()[0]["status"], "needs_review")

    def test_bootstrap_refuses_repeat(self):
        self.run_reader("inbox-initial.json", bootstrap=True)
        with self.assertRaises(RuntimeError):
            self.run_reader("inbox-new.json", bootstrap=True)

    def test_outgoing_last_does_not_trigger_draft(self):
        self.run_reader("inbox-initial.json", bootstrap=True)
        chats = [Chat("different-chat", "x", (
            Message("a", "in", "Привет"),
            Message("b", "out", "Здравствуйте"),
        ))]
        self.assertEqual(self.store.ingest(chats)["review_tasks"], 0)

    def test_direction_required(self):
        with self.assertRaises(ValueError):
            Message("id", "unknown", "content")

    def test_live_reader_fails_closed(self):
        with self.assertRaises(ReconRequired):
            asyncio.run(CDPReader("http://127.0.0.1:9222").read_chats())

    def test_no_send_without_approval_transport(self):
        with self.assertRaises(OperationBlocked):
            guarded_send("chat", "text")

    def test_remote_cdp_denied(self):
        for url in ("http://0.0.0.0:9222", "http://example.org:9222", "https://127.0.0.1:9222"):
            with self.assertRaises(ValueError):
                cdp_endpoint(url)


if __name__ == "__main__":
    unittest.main()

