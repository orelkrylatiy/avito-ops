import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from avito_worker.models import Chat, Message
from avito_worker.notifications import send_pending_telegram_notifications
from avito_worker.store import Store


class Response:
    def __init__(self, value):
        self.value = value

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return None

    def read(self):
        return json.dumps(self.value).encode()


class TelegramNotificationTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.store = Store(Path(self.tmp.name) / "state.sqlite3")
        self.old = Message("old", "out", "synthetic reply", "2026-12-01T10:00:00+00:00")
        self.chat = Chat("stable-channel", "synthetic buyer", (self.old,), "route")

    def tearDown(self):
        self.store.close()
        self.tmp.cleanup()

    def test_bootstrap_excluded_new_message_is_delivered_once_without_message_text(self):
        self.store.ingest([self.chat], bootstrap=True)
        self.assertEqual(self.store.pending_telegram_notifications(), [])
        inbound = Message("inbound-1", "in", "PRIVATE BUYER TEXT", "2026-12-01T10:01:00+00:00")
        updated = Chat("stable-channel", "synthetic buyer", (self.old, inbound), "route")
        self.store.ingest([updated])
        captured = []

        def opener(request, timeout):
            captured.append((request, timeout))
            return Response({"ok": True, "result": {"message_id": 9}})

        result = send_pending_telegram_notifications(
            self.store, token="test-token", recipient="123", opener=opener
        )
        self.assertEqual(result, {"pending": 0, "sent": 1, "unknown": 0})
        self.assertEqual(len(captured), 1)
        sent = json.loads(captured[0][0].data)
        self.assertNotIn("PRIVATE BUYER TEXT", sent["text"])
        self.assertNotIn("synthetic buyer", sent["text"])
        self.assertIn("/channel/stable-channel", sent["text"])
        second = send_pending_telegram_notifications(
            self.store, token="test-token", recipient="123", opener=opener
        )
        self.assertEqual(second["sent"], 0)
        self.assertEqual(len(captured), 1)

    def test_ambiguous_attempt_is_not_retried(self):
        self.store.ingest([self.chat], bootstrap=True)
        inbound = Message("inbound-2", "in", "synthetic", "2026-12-01T10:02:00+00:00")
        self.store.ingest([Chat("stable-channel", "buyer", (self.old, inbound), "route")])
        calls = []

        def fail(_request, timeout):
            calls.append(timeout)
            raise TimeoutError("synthetic timeout")

        result = send_pending_telegram_notifications(
            self.store, token="test-token", recipient="123", opener=fail
        )
        self.assertEqual(result, {"pending": 0, "sent": 0, "unknown": 1})
        again = send_pending_telegram_notifications(
            self.store, token="test-token", recipient="123", opener=fail
        )
        self.assertEqual(again["unknown"], 0)
        self.assertEqual(len(calls), 1)

    def test_missing_configuration_does_not_attempt_delivery(self):
        self.store.ingest([self.chat], bootstrap=True)
        inbound = Message("inbound-3", "in", "synthetic", "2026-12-01T10:03:00+00:00")
        self.store.ingest([Chat("stable-channel", "buyer", (self.old, inbound), "route")])
        with patch.dict("os.environ", {}, clear=True):
            result = send_pending_telegram_notifications(self.store, opener=lambda *_a, **_k: self.fail())
        self.assertEqual(result, {"pending": 1, "sent": 0, "unknown": 0})


if __name__ == "__main__":
    unittest.main()
