import json
import os
import sqlite3
import tempfile
import unittest
from datetime import UTC, datetime
from pathlib import Path
from unittest.mock import patch
from avito_worker.models import Chat, Message
from avito_worker.notifications import _dialog_context, send_pending_telegram_notifications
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
        class FrozenDateTime(datetime):
            @classmethod
            def now(cls, tz=None):
                value = cls(2026, 12, 1, 10, 30, tzinfo=UTC)
                return value if tz is None else value.astimezone(tz)

        self.store_clock = patch("avito_worker.store.datetime", FrozenDateTime)
        self.store_clock.start()
        self.tmp = tempfile.TemporaryDirectory()
        self.store = Store(Path(self.tmp.name) / "state.sqlite3")
        self.old = Message("old", "out", "synthetic reply", "2026-12-01T10:00:00+00:00")
        self.chat = Chat(
            "stable-channel", "synthetic listing", (self.old,), "route",
            peer_name="Synthetic buyer",
        )

    def tearDown(self):
        self.store.close()
        self.tmp.cleanup()
        self.store_clock.stop()

    def test_formatted_dialog_context_escapes_untrusted_html(self):
        lines = _dialog_context({
            "chat_id": "channel",
            "peer_name": "<b>buyer</b>",
            "listing_title": "A & B",
            "notification_number": 2,
        }, "https://www.avito.ru/profile/messenger/channel/channel?x=1&y=2")
        text = "\n".join(lines)
        self.assertIn("&lt;b&gt;buyer&lt;/b&gt;", text)
        self.assertIn("A &amp; B", text)
        self.assertIn("?x=1&amp;y=2", text)

    def test_bootstrap_excluded_new_message_is_delivered_once_without_message_text(self):
        self.store.ingest([self.chat], bootstrap=True)
        self.assertEqual(self.store.pending_telegram_notifications(), [])
        inbound = Message("inbound-1", "in", "PRIVATE BUYER TEXT", "2026-12-01T10:01:00+00:00")
        updated = Chat(
            "stable-channel", "synthetic listing", (self.old, inbound), "route",
            peer_name="Synthetic buyer",
        )
        self.store.ingest([updated])
        captured = []

        def opener(request, timeout):
            captured.append((request, timeout))
            if request.full_url.endswith("/getUpdates"):
                return Response({"ok": True, "result": [{
                    "update_id": 12,
                    "message": {"text": "/start", "chat": {"id": 123, "type": "private"}},
                }]})
            return Response({"ok": True, "result": {"message_id": 9}})

        result = send_pending_telegram_notifications(
            self.store, token="test-token", opener=opener
        )
        self.assertEqual(result, {"pending": 0, "sent": 1, "unknown": 0})
        self.assertEqual(len(captured), 3)
        ack = json.loads(captured[1][0].data)
        self.assertIn("подписка", ack["text"].lower())
        sent = json.loads(captured[2][0].data)
        self.assertNotIn("PRIVATE BUYER TEXT", sent["text"])
        self.assertEqual(sent["parse_mode"], "HTML")
        self.assertIn("<b>📩 Новое сообщение на Avito.</b>", sent["text"])
        self.assertIn("<b>Диалог:</b>", sent["text"])
        self.assertIn("Synthetic buyer", sent["text"])
        self.assertIn("synthetic listing", sent["text"])
        self.assertIn("Первое входящее сообщение", sent["text"])
        self.assertIn("/channel/stable-channel", sent["text"])
        second = send_pending_telegram_notifications(
            self.store, token="test-token", opener=opener
        )
        self.assertEqual(second["sent"], 0)
        self.assertEqual(len(captured), 4)  # only another getUpdates; no duplicate send

    def test_username_and_phone_are_forwarded_as_separate_contact_alerts(self):
        self.store.ingest([self.chat], bootstrap=True)
        self.store.set_telegram_subscriber("123", active=True)
        inbound = Message(
            "contact-inbound", "in",
            "Мой Telegram @maria_smith, номер +7 (999) 123-45-67",
            "2026-12-01T10:01:00+00:00",
        )
        self.store.ingest([Chat(
            "stable-channel", "synthetic listing", (self.old, inbound), "route",
            peer_name="Synthetic buyer",
        )])
        sent = []

        def opener(request, timeout):
            if request.full_url.endswith("/getUpdates"):
                return Response({"ok": True, "result": []})
            sent.append(json.loads(request.data)["text"])
            return Response({"ok": True, "result": {"message_id": len(sent)}})

        result = send_pending_telegram_notifications(
            self.store, token="test-token", opener=opener
        )
        self.assertEqual(result["sent"], 3)
        self.assertEqual(len(sent), 3)
        self.assertIn("Новое сообщение на Avito", sent[0])
        username_alert = next(message for message in sent if "@maria_smith" in message)
        phone_alert = next(message for message in sent if "+7 (999) 123-45-67" in message)
        self.assertIn("отдельно прислали контакт", username_alert.lower())
        self.assertIn("Telegram username", username_alert)
        self.assertIn("Номер телефона", phone_alert)
        self.assertIn("Synthetic buyer", phone_alert)
        again = send_pending_telegram_notifications(
            self.store, token="test-token", opener=opener
        )
        self.assertEqual(again["sent"], 0)
        self.assertEqual(len(sent), 3)

    def test_existing_database_migrates_peer_name_column(self):
        path = Path(self.tmp.name) / "legacy.sqlite3"
        db = sqlite3.connect(path)
        db.execute(
            "CREATE TABLE chats (chat_id TEXT PRIMARY KEY,title TEXT NOT NULL,"
            "listing_id TEXT NOT NULL,observed_at TEXT NOT NULL)"
        )
        db.commit()
        db.close()
        path.chmod(0o600)
        migrated = Store(path)
        try:
            columns = {row[1] for row in migrated.db.execute("PRAGMA table_info(chats)")}
            self.assertIn("peer_name", columns)
            self.assertEqual(
                migrated.db.execute("SELECT peer_name FROM chats").fetchall(), []
            )
        finally:
            migrated.close()

    def test_second_notification_marks_same_dialog_as_repeat(self):
        self.store.ingest([self.chat], bootstrap=True)
        sent = []

        def opener(request, timeout):
            if request.full_url.endswith("/getUpdates"):
                return Response({"ok": True, "result": []})
            sent.append(json.loads(request.data)["text"])
            return Response({"ok": True, "result": {"message_id": len(sent)}})

        self.store.set_telegram_subscriber("123", active=True)
        first = Message("inbound-1", "in", "first synthetic message", "2026-12-01T10:01:00+00:00")
        self.store.ingest([Chat(
            "stable-channel", "synthetic listing", (self.old, first), "route",
            peer_name="Synthetic buyer",
        )])
        send_pending_telegram_notifications(self.store, token="test-token", opener=opener)

        second = Message("inbound-2", "in", "second synthetic message", "2026-12-01T10:02:00+00:00")
        self.store.ingest([Chat(
            "stable-channel", "synthetic listing", (self.old, first, second), "route",
            peer_name="Synthetic buyer",
        )])
        send_pending_telegram_notifications(self.store, token="test-token", opener=opener)
        self.assertEqual(len(sent), 2)
        self.assertIn("Повторное входящее сообщение в этом диалоге (уведомление №2)", sent[1])

    def test_confirmed_avito_reply_is_forwarded_to_telegram_once(self):
        self.store.ingest([self.chat], bootstrap=True)
        inbound = Message("inbound-reply", "in", "synthetic question", "2026-12-01T10:01:00+00:00")
        updated = Chat(
            "stable-channel", "synthetic listing", (self.old, inbound), "route",
            peer_name="Synthetic buyer",
        )
        self.store.ingest([updated])
        self.store.set_telegram_subscriber("123", active=True)
        item = self.store.reserve_autonomous_send(
            chat_id="stable-channel", source_message_id="inbound-reply",
            kind="reply", body="Синтетический ответ от первого лица.",
        )
        self.assertTrue(self.store.begin_autonomous_send(int(item["id"])))
        self.assertTrue(self.store.finish_autonomous_send(
            int(item["id"]), confirmed=True, sent_message_id="sent-message",
        ))
        sent = []

        def opener(request, timeout):
            if request.full_url.endswith("/getUpdates"):
                return Response({"ok": True, "result": []})
            sent.append(json.loads(request.data)["text"])
            return Response({"ok": True, "result": {"message_id": len(sent)}})

        result = send_pending_telegram_notifications(
            self.store, token="test-token", opener=opener
        )
        self.assertEqual(result["sent"], 2)
        self.assertEqual(len(sent), 2)
        self.assertIn("В Avito отправлен автоответ (Ответ)", sent[1])
        self.assertIn(
            "<b>Текст отправленного сообщения:</b>\nСинтетический ответ от первого лица.",
            sent[1],
        )
        self.assertIn("<b>✅ В Avito отправлен автоответ (Ответ)</b>", sent[1])
        self.assertIn("Synthetic buyer", sent[1])
        self.assertIn("synthetic listing", sent[1])
        again = send_pending_telegram_notifications(
            self.store, token="test-token", opener=opener
        )
        self.assertEqual(again["sent"], 0)
        self.assertEqual(len(sent), 2)

    def test_ambiguous_attempt_is_not_retried(self):
        self.store.ingest([self.chat], bootstrap=True)
        inbound = Message("inbound-2", "in", "synthetic", "2026-12-01T10:02:00+00:00")
        self.store.ingest([Chat("stable-channel", "buyer", (self.old, inbound), "route")])
        self.store.set_telegram_subscriber("123", active=True)
        calls = []

        def fail(request, timeout):
            if request.full_url.endswith("/sendMessage"):
                calls.append(timeout)
                raise TimeoutError("synthetic timeout")
            return Response({"ok": True, "result": []})

        result = send_pending_telegram_notifications(
            self.store, token="test-token", opener=fail
        )
        self.assertEqual(result, {"pending": 1, "sent": 0, "unknown": 1})
        again = send_pending_telegram_notifications(
            self.store, token="test-token", opener=fail
        )
        self.assertEqual(again["unknown"], 0)
        self.assertEqual(len(calls), 1)

    def test_manual_review_notification_says_no_auto_reply_was_sent(self):
        self.store.ingest([self.chat], bootstrap=True)
        inbound = Message("identity-inbound", "in", "Вы ИИ?", "2026-12-01T10:03:00+00:00")
        updated = Chat(
            "stable-channel", "synthetic listing", (self.old, inbound), "route",
            peer_name="Synthetic buyer",
        )
        self.store.ingest([updated])
        self.store.mark_telegram_manual_review(
            chat_id="stable-channel", source_message_id="identity-inbound",
            reason="identity_question",
        )
        self.store.set_telegram_subscriber("123", active=True)
        sent = []

        def opener(request, timeout):
            if request.full_url.endswith("/getUpdates"):
                return Response({"ok": True, "result": []})
            sent.append(json.loads(request.data)["text"])
            return Response({"ok": True, "result": {"message_id": 10}})

        result = send_pending_telegram_notifications(
            self.store, token="test-token", opener=opener
        )
        self.assertEqual(result["sent"], 1)
        self.assertIn("ручная проверка", sent[0].lower())
        self.assertIn("не отправлялся", sent[0].lower())

    def test_private_start_subscribes_and_stop_unsubscribes(self):
        self.store.ingest([self.chat], bootstrap=True)
        inbound = Message("inbound-3", "in", "synthetic", "2026-12-01T10:03:00+00:00")
        self.store.ingest([Chat("stable-channel", "buyer", (self.old, inbound), "route")])
        from avito_worker.notifications import poll_telegram_subscriptions

        updates = [
            {"update_id": 20, "message": {"text": "/start", "chat": {"id": 456, "type": "private"}}},
            {"update_id": 21, "message": {"text": "/start", "chat": {"id": 999, "type": "group"}}},
            {"update_id": 22, "message": {"text": "/stop", "chat": {"id": 456, "type": "private"}}},
        ]
        result = poll_telegram_subscriptions(
            self.store, token="test-token", opener=lambda *_a, **_k: Response({"ok": True, "result": updates})
        )
        self.assertEqual(result, {"started": 1, "stopped": 1, "errors": 0})
        self.assertEqual(self.store.active_telegram_subscribers(), [])
        self.assertEqual(self.store.telegram_update_offset(), 23)
        self.assertEqual(len(self.store.pending_telegram_acks()), 3)

    def test_any_telegram_message_receives_one_generic_ack(self):
        from avito_worker.notifications import poll_telegram_subscriptions, send_pending_telegram_acknowledgements

        updates = [
            {"update_id": 30, "message": {"photo": [{}], "chat": {"id": 789, "type": "private"}}},
        ]
        poll_telegram_subscriptions(
            self.store, token="test-token", opener=lambda *_a, **_k: Response({"ok": True, "result": updates})
        )
        sent = []

        def opener(request, timeout):
            sent.append(json.loads(request.data))
            return Response({"ok": True, "result": {"message_id": 13}})

        result = send_pending_telegram_acknowledgements(
            self.store, token="test-token", opener=opener
        )
        self.assertEqual(result, {"sent": 1, "unknown": 0})
        self.assertEqual(len(sent), 1)
        self.assertIn("Спасибо за сообщение", sent[0]["text"])
        self.assertEqual(self.store.pending_telegram_acks(), [])

    def test_status_command_reports_cached_browser_and_worker_health(self):
        from avito_worker.notifications import poll_telegram_subscriptions

        update = [{
            "update_id": 31,
            "message": {"text": "/status", "chat": {"id": 789, "type": "private"}},
        }]
        poll_telegram_subscriptions(
            self.store, token="test-token",
            opener=lambda *_a, **_k: Response({"ok": True, "result": update}),
            status={"browser_ok": True, "last_pass": "12:34 UTC", "started_monotonic": 0},
        )
        ack = self.store.pending_telegram_acks()[0]["body"]
        self.assertIn("Воркер работает", ack)
        self.assertIn("Браузер: подключён", ack)
        self.assertIn("12:34 UTC", ack)

    def test_humanizer_env_values_are_loaded_without_shell_interpretation(self):
        from avito_worker.autonomous import _load_humanizer_environment

        env_file = Path(self.tmp.name) / "humanizer.env"
        env_file.write_text("SYNTHETIC_TEST_KEY=value>tail\nSYNTHETIC_QUOTED='plain value'\n")
        with patch.dict("os.environ", {"HUMANIZER_ENV_FILE": str(env_file)}, clear=False):
            osenv = os.environ
            osenv.pop("SYNTHETIC_TEST_KEY", None)
            osenv.pop("SYNTHETIC_QUOTED", None)
            _load_humanizer_environment()
            self.assertEqual(osenv["SYNTHETIC_TEST_KEY"], "value>tail")
            self.assertEqual(osenv["SYNTHETIC_QUOTED"], "plain value")
            osenv.pop("SYNTHETIC_TEST_KEY", None)
            osenv.pop("SYNTHETIC_QUOTED", None)


if __name__ == "__main__":
    unittest.main()
