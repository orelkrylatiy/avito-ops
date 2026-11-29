"""Offline tests: no Avito network, browser, Telegram or secrets."""

import asyncio
import os
import stat
import tempfile
import unittest
from contextlib import asynccontextmanager
from pathlib import Path
from unittest.mock import AsyncMock, patch

from avito_worker.adapters import FixtureReader, normalize_live_snapshot
from avito_worker.browser_session import chrome_command, ensure_messenger_open
from avito_worker.cli import parser
from avito_worker.core import run_once
from avito_worker.guards import (
    HumanRequired,
    OperationBlocked,
    ReconRequired,
    cdp_endpoint,
    guarded_send,
)
from avito_worker.humanizer import run_fixture_dry_run
from avito_worker.models import Chat, Message
from avito_worker.notifications import telegram_dry_run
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
        return asyncio.run(
            run_once(FixtureReader(FIXTURES / fixture), self.store, bootstrap=bootstrap)
        )

    def test_requires_explicit_initial_seed(self):
        with self.assertRaises(RuntimeError):
            self.run_reader("inbox-initial.json")

    def test_no_historical_tasks_then_one_new_lead(self):
        self.assertEqual(
            self.run_reader("inbox-initial.json", bootstrap=True)["review_tasks"], 0
        )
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
        chats = [
            Chat(
                "different-chat",
                "x",
                (
                    Message("a", "in", "Привет"),
                    Message("b", "out", "Здравствуйте"),
                ),
            )
        ]
        self.assertEqual(self.store.ingest(chats)["review_tasks"], 0)

    def test_direction_required(self):
        with self.assertRaises(ValueError):
            Message("id", "unknown", "content")

    def test_live_reader_fails_closed(self):
        with self.assertRaisesRegex(ReconRequired, "complete conversation coverage"):
            normalize_live_snapshot(
                {
                    "origin": "https://www.avito.ru",
                    "path": "/profile/messenger",
                    "account_verified": True,
                    "inbox_loaded": True,
                    "loading": False,
                    "filter_known": True,
                    "filtered": False,
                    "complete": False,
                    "chats": [],
                }
            )

    def test_live_snapshot_explicit_empty_is_the_only_empty_success(self):
        ready = {
            "origin": "https://www.avito.ru",
            "path": "/profile/messenger",
            "account_verified": True,
            "inbox_loaded": True,
            "loading": False,
            "filter_known": True,
            "filtered": False,
            "complete": True,
            "chats": [],
        }
        with self.assertRaisesRegex(ReconRequired, "not explicitly shown"):
            normalize_live_snapshot(ready)
        self.assertEqual(normalize_live_snapshot(ready | {"explicit_empty": True}), [])

    def test_live_snapshot_stops_for_login_challenge_and_unknown_filter(self):
        ready = {
            "origin": "https://www.avito.ru",
            "path": "/profile/messenger",
            "account_verified": True,
            "inbox_loaded": True,
            "loading": False,
            "filter_known": True,
            "filtered": False,
            "complete": True,
            "chats": [],
        }
        with self.assertRaises(HumanRequired):
            normalize_live_snapshot(ready | {"captcha": True})
        with self.assertRaisesRegex(ReconRequired, "filter"):
            normalize_live_snapshot(ready | {"filter_known": False})

    def test_live_snapshot_requires_expected_account_match(self):
        snapshot = {
            "origin": "https://www.avito.ru",
            "path": "/profile/messenger",
            "inbox_loaded": True,
            "loading": False,
            "filter_known": True,
            "filtered": False,
            "complete": True,
            "chats": [],
            "explicit_empty": True,
        }
        with self.assertRaisesRegex(HumanRequired, "expected account name"):
            normalize_live_snapshot(snapshot)

    def test_live_snapshot_rejects_timestamp_without_timezone(self):
        snapshot = {
            "origin": "https://www.avito.ru",
            "path": "/profile/messenger",
            "account_verified": True,
            "inbox_loaded": True,
            "loading": False,
            "filter_known": True,
            "filtered": False,
            "complete": True,
            "chats": [
                {
                    "chat_id": "c-1",
                    "messages": [
                        {
                            "message_id": "m-1",
                            "direction": "in",
                            "text": "text",
                            "at": "2026-01-01T10:00:00",
                        }
                    ],
                }
            ],
        }
        with self.assertRaisesRegex(ReconRequired, "timestamp"):
            normalize_live_snapshot(snapshot)

    def test_live_snapshot_keeps_identical_messages_distinct_by_stable_ids(self):
        snapshot = {
            "origin": "https://www.avito.ru",
            "path": "/profile/messenger",
            "account_verified": True,
            "inbox_loaded": True,
            "loading": False,
            "filter_known": True,
            "filtered": False,
            "complete": True,
            "chats": [
                {
                    "chat_id": "channel-stable-1",
                    "title": "Synthetic buyer",
                    "messages": [
                        {
                            "message_id": "m-1",
                            "direction": "in",
                            "text": "Одинаково",
                            "at": "2026-01-01T10:00:00Z",
                        },
                        {
                            "message_id": "m-2",
                            "direction": "in",
                            "text": "Одинаково",
                            "at": "2026-01-01T10:00:00Z",
                        },
                    ],
                }
            ],
        }
        chats = normalize_live_snapshot(snapshot)
        self.assertEqual([m.message_id for m in chats[0].messages], ["m-1", "m-2"])
        self.assertEqual(
            [m.text for m in chats[0].messages], ["Одинаково", "Одинаково"]
        )

    def test_live_snapshot_rejects_unknown_direction_and_duplicate_chat_ids(self):
        message = {
            "message_id": "m-1",
            "direction": "unknown",
            "text": "Hello",
            "at": "2026-01-01T10:00:00Z",
        }
        chat = {"chat_id": "c-1", "messages": [message]}
        ready = {
            "origin": "https://www.avito.ru",
            "path": "/profile/messenger",
            "account_verified": True,
            "inbox_loaded": True,
            "loading": False,
            "filter_known": True,
            "filtered": False,
            "complete": True,
            "chats": [chat],
        }
        with self.assertRaisesRegex(ReconRequired, "direction"):
            normalize_live_snapshot(ready)
        with self.assertRaisesRegex(ReconRequired, "duplicate conversation"):
            normalize_live_snapshot(
                ready
                | {
                    "chats": [
                        chat | {"messages": []},
                        chat | {"messages": []},
                    ]
                }
            )

    def test_reader_error_does_not_advance_durable_ingestion(self):
        self.run_reader("inbox-initial.json", bootstrap=True)
        before = self.store.db.execute("SELECT COUNT(*) FROM messages").fetchone()[0]

        class RecoveringReader:
            calls = 0

            async def read_chats(inner_self):
                inner_self.calls += 1
                if inner_self.calls == 1:
                    raise ReconRequired("Synthetic transient DOM mismatch")
                return await FixtureReader(FIXTURES / "inbox-new.json").read_chats()

        reader = RecoveringReader()
        with self.assertRaisesRegex(ReconRequired, "transient DOM mismatch"):
            asyncio.run(run_once(reader, self.store))
        self.assertEqual(
            self.store.db.execute("SELECT COUNT(*) FROM messages").fetchone()[0], before
        )
        self.assertEqual(len(self.store.tasks()), 0)
        self.assertEqual(asyncio.run(run_once(reader, self.store))["review_tasks"], 1)
        self.assertEqual(asyncio.run(run_once(reader, self.store))["review_tasks"], 0)
        self.store.close()
        self.store = Store(Path(self.tmp.name) / "state.sqlite3")
        self.assertEqual(len(self.store.tasks()), 1)

    def test_no_send_without_approval_transport(self):
        with self.assertRaises(OperationBlocked):
            guarded_send("chat", "text")

    def test_humanizer_dry_run_uses_local_mock_and_returns_metadata_only(self):
        result = run_fixture_dry_run(FIXTURES / "humanizer-dry-run.json")
        self.assertEqual(result["status"], "ok")
        self.assertEqual(result["provider"], "mock")
        self.assertEqual(result["provider_calls"], 1)
        self.assertFalse(result["sent"])
        self.assertNotIn("text", result)

    def test_humanizer_dry_run_rejects_extra_fixture_fields(self):
        path = Path(self.tmp.name) / "bad-humanizer.json"
        path.write_text('{"conversation": [], "mock_output": "ok", "secret": "x"}')
        with self.assertRaisesRegex(ValueError, "only conversation and mock_output"):
            run_fixture_dry_run(path)

    def test_telegram_dry_run_reports_count_without_sending_or_ids(self):
        result = telegram_dry_run(
            [
                {"id": 19, "chat_id": "private-chat", "status": "needs_review"},
                {"id": 20, "chat_id": "private-chat-2", "status": "approved"},
            ]
        )
        self.assertEqual(result["pending_review_tasks"], 1)
        self.assertEqual(result["sent"], 0)
        self.assertEqual(result["telegram_transport"], "disabled")
        self.assertNotIn("chat_id", result)

    def test_chrome_launcher_uses_existing_profile_and_loopback_cdp(self):
        command = chrome_command(
            "/usr/bin/google-chrome", "/private/profile", "Default", 9224
        )
        self.assertEqual(command[0], "/usr/bin/google-chrome")
        self.assertIn("--user-data-dir=/private/profile", command)
        self.assertIn("--profile-directory=Default", command)
        self.assertIn("--remote-debugging-port=9224", command)
        self.assertIn("--remote-debugging-address=127.0.0.1", command)
        self.assertEqual(command[-1], "https://www.avito.ru/profile/messenger")

    def test_live_cli_uses_private_expected_account_setting_by_default(self):
        with patch.dict(
            os.environ, {"AVITO_EXPECTED_ACCOUNT_NAME": "Synthetic Seller"}
        ):
            args = parser().parse_args(["once", "--cdp", "http://127.0.0.1:9224"])
        self.assertEqual(args.expected_account_name, "Synthetic Seller")

    def test_repeated_text_distinct_ids_and_durable_restart(self):
        self.run_reader("inbox-initial.json", bootstrap=True)
        chat = Chat(
            "chat-2",
            "demo",
            (
                Message("id-a", "in", "Одинаковый текст", "2026-01-02T10:00:00Z"),
                Message("id-b", "in", "Одинаковый текст", "2026-01-02T10:00:00Z"),
            ),
        )
        self.assertEqual(self.store.ingest([chat])["new_messages"], 2)
        self.assertEqual(self.store.ingest([chat])["review_tasks"], 0)
        self.assertEqual(len(self.store.tasks()), 1)
        self.store.close()
        self.store = Store(Path(self.tmp.name) / "state.sqlite3")
        self.assertEqual(len(self.store.tasks()), 1)
        self.assertEqual(self.store.ingest([chat])["new_messages"], 0)

    @unittest.skipUnless(os.name == "posix", "POSIX permissions and file locks")
    def test_unsafe_parent_rejected_without_chmod(self):
        directory = Path(self.tmp.name) / "shared"
        directory.mkdir(mode=0o755)
        os.chmod(directory, 0o755)
        with self.assertRaises(PermissionError):
            Store(directory / "state.sqlite3")
        self.assertEqual(stat.S_IMODE(directory.stat().st_mode), 0o755)

    @unittest.skipUnless(os.name == "posix", "POSIX file locks")
    def test_parallel_instance_rejected(self):
        with self.assertRaisesRegex(RuntimeError, "already owns"):
            Store(self.store.path)

    @unittest.skipUnless(os.name == "posix", "POSIX symlinks")
    def test_symlink_database_rejected(self):
        target = Path(self.tmp.name) / "state.sqlite3"
        linked = Path(self.tmp.name) / "linked.sqlite3"
        linked.symlink_to(target)
        with self.assertRaises(PermissionError):
            Store(linked)

    def test_remote_cdp_denied(self):
        for url in (
            "http://0.0.0.0:9222",
            "http://example.org:9222",
            "https://127.0.0.1:9222",
        ):
            with self.assertRaises(ValueError):
                cdp_endpoint(url)


class BrowserSessionTest(unittest.IsolatedAsyncioTestCase):
    async def test_starts_profile_when_cdp_is_down_and_opens_only_inbox(self):
        try:
            from playwright.async_api import Error as PlaywrightError
        except ImportError:
            self.skipTest("Playwright optional dependency is not installed")

        class Page:
            url = "about:blank"

            async def goto(self, url, **_kwargs):
                self.url = url

            async def wait_for_load_state(self, *_args, **_kwargs):
                return None

        class Context:
            def __init__(self, page):
                self.pages = [page]

            async def new_page(self):
                return self.pages[0]

        class Browser:
            def __init__(self, page):
                self.contexts = [Context(page)]
                self.closed = False

            async def close(self):
                self.closed = True

        page = Page()
        browser = Browser(page)
        chromium = type("Chromium", (), {})()
        chromium.connect_over_cdp = AsyncMock(
            side_effect=[PlaywrightError("offline"), browser]
        )
        playwright = type("Playwright", (), {"chromium": chromium})()

        @asynccontextmanager
        async def fake_playwright():
            yield playwright

        with tempfile.TemporaryDirectory() as profile:
            process = type("Process", (), {"pid": 4321, "returncode": None})()
            with (
                patch(
                    "avito_worker.browser_session.local_cdp_playwright", fake_playwright
                ),
                patch(
                    "avito_worker.browser_session._running_chrome_uses_profile",
                    side_effect=[False, True],
                ),
                patch(
                    "avito_worker.browser_session._chrome_executable",
                    return_value="/usr/bin/chrome",
                ),
                patch(
                    "avito_worker.browser_session.asyncio.create_subprocess_exec",
                    new=AsyncMock(return_value=process),
                ) as launch,
                patch("avito_worker.browser_session.asyncio.sleep", new=AsyncMock()),
            ):
                result = await ensure_messenger_open(
                    "http://127.0.0.1:9224", profile, "Default"
                )

        self.assertTrue(result["launched_chrome"])
        self.assertEqual(result["path"], "/profile/messenger")
        self.assertFalse(result["clicked_conversations"])
        self.assertTrue(browser.closed)
        self.assertIn("--remote-debugging-address=127.0.0.1", launch.await_args.args)
        self.assertEqual(
            launch.await_args.args[-1], "https://www.avito.ru/profile/messenger"
        )


if __name__ == "__main__":
    unittest.main()
