"""Offline tests: no Avito network, browser, Telegram or secrets."""

import asyncio
import os
import stat
import tempfile
import unittest
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from pathlib import Path
from unittest.mock import AsyncMock, patch

from avito_worker.adapters import (
    FixtureReader, LiveCDPReader, _INSTALL_INBOX_OBSERVER_JS, _LIVE_THREAD_JS,
    _apply_verified_chat_created_preview, _is_chat_created_preview,
    _recent_read_inbound_preview, _row_needs_read,
    normalize_live_snapshot, normalize_live_thread,
)
from avito_worker.browser_session import (
    _collapse_duplicate_messenger_pages,
    _is_messenger_inbox_page,
    chrome_command,
    chrome_launch_command,
    ensure_messenger_open,
)
from avito_worker.cli import parser
from avito_worker.core import run_once
from avito_worker.conversation_list import (
    ConversationPreview,
    normalize_conversation_rows,
)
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
    def test_live_reader_enforces_fifty_row_scan_cap(self):
        reader = LiveCDPReader("http://127.0.0.1:9224", max_list_rows=50)
        self.assertEqual(reader.max_list_rows, 50)
        with self.assertRaisesRegex(ValueError, "max_list_rows"):
            LiveCDPReader("http://127.0.0.1:9224", max_list_rows=51)
        with self.assertRaisesRegex(ValueError, "max_dialogs"):
            LiveCDPReader("http://127.0.0.1:9224", max_dialogs=51)

    def test_live_reader_watches_top_ten_without_reopening_unchanged_rows(self):
        reader = LiveCDPReader("http://127.0.0.1:9224")
        self.assertEqual(reader.watch_top_rows, 10)
        self.assertFalse(_row_needs_read(
            signature="same", previous_signature=None, read_state="true",
            establishing_baseline=True,
        ))
        self.assertTrue(_row_needs_read(
            signature="unread", previous_signature=None, read_state="false",
            establishing_baseline=True,
        ))
        self.assertTrue(_row_needs_read(
            signature="new-row", previous_signature=None, read_state="true",
        ))
        self.assertFalse(_row_needs_read(
            signature="same", previous_signature="same", read_state="true",
        ))
        self.assertTrue(_row_needs_read(
            signature="new", previous_signature="old", read_state="true",
        ))
        self.assertTrue(_row_needs_read(
            signature="same", previous_signature="same", read_state="true", forced=True,
        ))

    def test_recent_read_inbound_is_recovered_once_after_restart(self):
        now = datetime(2026, 12, 7, 7, 30, tzinfo=UTC)
        self.assertTrue(_recent_read_inbound_preview(
            date="2026-12-07T06:29:56", read_state="true", sender="unknown", now=now,
        ))
        self.assertFalse(_recent_read_inbound_preview(
            date="2026-12-07T06:29:56", read_state="false", sender="unknown", now=now,
        ))
        self.assertFalse(_recent_read_inbound_preview(
            date="2026-12-07T06:29:56", read_state="true", sender="seller", now=now,
        ))
        self.assertFalse(_recent_read_inbound_preview(
            date="2026-12-07T00:00:00", read_state="true", sender="unknown", now=now,
        ))

    def test_exact_chat_created_preview_is_opened_even_when_already_read(self):
        event = "✏️ Пользователь создал чат, но пока ничего не написал. Напишите первыми и ускорьте вашу сделку!"
        self.assertTrue(_is_chat_created_preview(event))
        self.assertTrue(_row_needs_read(
            signature="same", previous_signature="same", read_state="true", forced=True,
        ))
        self.assertFalse(_is_chat_created_preview(event + " Спасибо"))
        self.assertIn("el.innerText || el.textContent", _LIVE_THREAD_JS)

    def test_exact_preview_repairs_only_blank_verified_system_root(self):
        preview = "✏️ Пользователь создал чат, но пока ничего не написал. Напишите первыми и ускорьте вашу сделку!"
        snapshot = {"platform_event": "", "messages": [{
            "kind": "platform_system", "source_marker": "platformMessage/text", "text": "",
        }]}
        repaired = _apply_verified_chat_created_preview(snapshot, preview)
        self.assertEqual(repaired["platform_event"], "empty_chat_created")
        self.assertEqual(repaired["messages"][0]["text"], preview)
        self.assertEqual(snapshot["messages"][0]["text"], "")
        unsafe = {"messages": [{"kind": "conversation", "text": ""}]}
        self.assertIs(_apply_verified_chat_created_preview(unsafe, preview), unsafe)

    def test_inbox_observer_watches_dialog_state_and_preview_without_opening_chats(self):
        self.assertIn("new MutationObserver", _INSTALL_INBOX_OBSERVER_JS)
        self.assertIn("data-read", _INSTALL_INBOX_OBSERVER_JS)
        self.assertIn("characterData: true", _INSTALL_INBOX_OBSERVER_JS)
        self.assertIn("channels/last-message", _INSTALL_INBOX_OBSERVER_JS)

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.store = Store(Path(self.tmp.name) / "state.sqlite3")

    def test_message_times_are_utc_or_unknown(self):
        message = Message('timed', 'out', 'hello', '2026-11-30T00:05:00+03:00')
        self.assertEqual(message.at, '2026-11-29T21:05:00+00:00')
        self.store.ingest([Chat('time-test', 'synthetic', (message,))], bootstrap=True)
        stored = self.store.db.execute("SELECT sent_at FROM messages WHERE message_id='timed'").fetchone()[0]
        self.assertEqual(stored, '2026-11-29T21:05:00+00:00')
        self.assertEqual(Message('unknown-time', 'in', 'hello').at, '')
        with self.assertRaisesRegex(ValueError, 'timezone'):
            Message('naive', 'in', 'hello', '2026-11-30T00:05:00')
        with self.assertRaisesRegex(ValueError, 'ISO'):
            Message('bad', 'in', 'hello', 'not-a-date')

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

    def test_invalid_telegram_offset_is_repaired(self):
        self.store.db.execute(
            "INSERT INTO meta(key,value) VALUES ('telegram_update_offset','bad') "
            "ON CONFLICT(key) DO UPDATE SET value=excluded.value"
        )
        self.assertEqual(self.store.telegram_update_offset(), 0)
        self.assertEqual(
            self.store.db.execute(
                "SELECT value FROM meta WHERE key='telegram_update_offset'"
            ).fetchone()[0],
            "0",
        )

    def test_no_historical_tasks_then_one_new_lead(self):
        self.assertEqual(
            self.run_reader("inbox-initial.json", bootstrap=True)["review_tasks"], 0
        )
        self.assertEqual(self.run_reader("inbox-new.json")["review_tasks"], 1)
        self.assertEqual(self.run_reader("inbox-new.json")["review_tasks"], 0)
        self.assertEqual(len(self.store.tasks()), 1)
        self.assertEqual(self.store.tasks()[0]["status"], "needs_review")

    def test_slovak_fixture_bootstrap_and_new_message_are_idempotent(self):
        self.assertEqual(
            self.run_reader("inbox-slovak-initial.json", bootstrap=True)["review_tasks"],
            0,
        )
        first = self.run_reader("inbox-slovak-new.json")
        self.assertEqual(first["new_messages"], 1)
        self.assertEqual(first["review_tasks"], 1)
        repeated = self.run_reader("inbox-slovak-new.json")
        self.assertEqual(repeated["new_messages"], 0)
        self.assertEqual(repeated["review_tasks"], 0)
        self.assertEqual(len(self.store.tasks()), 1)

    def test_bootstrap_refuses_repeat(self):
        self.run_reader("inbox-initial.json", bootstrap=True)
        with self.assertRaises(RuntimeError):
            self.run_reader("inbox-new.json", bootstrap=True)

    def preview(
        self, channel_id, *, read_state=False, preview_at="2026-11-29T10:00:00Z",
        incoming_unread=False,
    ):
        return ConversationPreview(
            channel_id, True, True, True, preview_at, read_state, "unknown",
            incoming_unread,
        )

    def test_channel_bootstrap_deduplicates_and_ignores_reordering(self):
        first = [self.preview("channel-a"), self.preview("channel-b")]
        self.assertEqual(self.store.observe_channels(first, bootstrap=True), {
            "visible_rows": 2, "newly_observed_channels": 0, "unread_activity_signals": 0
        })
        reordered = [self.preview("channel-b"), self.preview("channel-a")]
        self.assertEqual(self.store.observe_channels(reordered), {
            "visible_rows": 2, "newly_observed_channels": 0, "unread_activity_signals": 0
        })
        self.assertEqual(self.store.observe_channels(reordered), {
            "visible_rows": 2, "newly_observed_channels": 0, "unread_activity_signals": 0
        })

    def test_channel_grouping_and_identical_previews_never_create_message_ids(self):
        # Two rows may have identical visible preview content/time; only Avito's
        # stable channel IDs distinguish conversations. No message identity is inferred.
        rows = [self.preview("channel-a"), self.preview("channel-b")]
        self.store.observe_channels(rows, bootstrap=True)
        self.assertEqual(self.store.observe_channels(rows), {
            "visible_rows": 2, "newly_observed_channels": 0, "unread_activity_signals": 0
        })
        count = self.store.db.execute("SELECT COUNT(*) FROM messages").fetchone()[0]
        self.assertEqual(count, 0)

    def test_channel_list_failure_does_not_advance_state(self):
        initial = [self.preview("channel-a")]
        self.store.observe_channels(initial, bootstrap=True)
        before = self.store.db.execute(
            "SELECT channel_id,last_seen_at FROM observed_channels ORDER BY channel_id"
        ).fetchall()
        with self.assertRaisesRegex(ValueError, "duplicate channel"):
            self.store.observe_channels([self.preview("channel-b"), self.preview("channel-b")])
        after = self.store.db.execute(
            "SELECT channel_id,last_seen_at FROM observed_channels ORDER BY channel_id"
        ).fetchall()
        self.assertEqual(before, after)

    def test_channel_list_restart_and_newly_visible_channel(self):
        self.store.observe_channels([self.preview("channel-a")], bootstrap=True)
        db_path = self.store.path
        self.store.close()
        self.store = Store(db_path)
        self.assertEqual(self.store.observe_channels([
            self.preview("channel-b"), self.preview("channel-a")
        ]), {"visible_rows": 2, "newly_observed_channels": 1, "unread_activity_signals": 0})
        self.assertEqual(self.store.observe_channels([
            self.preview("channel-b"), self.preview("channel-a")
        ]), {"visible_rows": 2, "newly_observed_channels": 0, "unread_activity_signals": 0})

    def test_live_list_rows_require_stable_ids_and_preserve_unknown_sender(self):
        snapshot = {
            "origin": "https://www.avito.ru", "path": "/profile/messenger",
            "account_verified": True, "inbox_loaded": True, "loading": False,
            "filter_known": True, "filtered": False,
            "explicit_empty": False,
            "rows": [{"channel_id": "stable-id", "identity_matches": True, "read_state": False,
                      "preview_present": True, "preview_at": "2026-11-29T10:00:00Z",
                      "last_sender": "unknown", "item_title": "Словацкий язык"}],
        }
        row = normalize_conversation_rows(snapshot)[0]
        self.assertEqual(row.channel_id, "stable-id")
        self.assertEqual(row.item_title, "Словацкий язык")
        self.assertIs(row.read_state, False)
        self.assertEqual(row.last_sender, "unknown")
        self.assertFalse(row.incoming_unread, "data-read alone must not assert incoming")
        unread = normalize_conversation_rows(snapshot | {"rows": [
            snapshot["rows"][0] | {"unread_indicator": True}
        ]})[0]
        self.assertTrue(unread.incoming_unread)
        no_preview = normalize_conversation_rows(snapshot | {"rows": [
            snapshot["rows"][0] | {"unread_indicator": True, "preview_present": False}
        ]})[0]
        self.assertFalse(no_preview.incoming_unread)
        outgoing = normalize_conversation_rows(snapshot | {"rows": [
            snapshot["rows"][0] | {
                "unread_indicator": True, "last_sender": "seller"
            }
        ]})[0]
        self.assertFalse(outgoing.incoming_unread)
        with self.assertRaisesRegex(ReconRequired, "stable channel ID"):
            normalize_conversation_rows(snapshot | {"rows": [{"channel_id": "", "identity_matches": False}]})
        with self.assertRaisesRegex(ReconRequired, "duplicate channel"):
            normalize_conversation_rows(snapshot | {"rows": [
                snapshot["rows"][0], snapshot["rows"][0]
            ]})
        with self.assertRaisesRegex(ReconRequired, "do not agree"):
            normalize_conversation_rows(snapshot | {"rows": [
                snapshot["rows"][0] | {"identity_matches": False}
            ]})
        with self.assertRaisesRegex(ReconRequired, "not explicitly shown"):
            normalize_conversation_rows(snapshot | {"rows": []})
        with self.assertRaisesRegex(ReconRequired, "invalid listing title"):
            normalize_conversation_rows(snapshot | {"rows": [
                snapshot["rows"][0] | {"item_title": "x" * 501}
            ]})

    def test_unread_channel_signals_dedupe_and_timestamp_change_after_restart(self):
        t1 = "2026-11-29T10:00:00Z"
        t2 = "2026-11-29T10:00:01Z"
        self.store.observe_channels([self.preview("channel-a", preview_at=t1)], bootstrap=True)
        unread1 = self.preview("channel-a", read_state=False, preview_at=t1, incoming_unread=True)
        self.assertEqual(self.store.observe_channels([unread1])["unread_activity_signals"], 1)
        self.assertEqual(self.store.observe_channels([unread1])["unread_activity_signals"], 0)
        unread2 = self.preview("channel-a", read_state=False, preview_at=t2, incoming_unread=True)
        self.assertEqual(self.store.observe_channels([unread2])["unread_activity_signals"], 1)
        db_path = self.store.path
        self.store.close()
        self.store = Store(db_path)
        self.assertEqual(self.store.observe_channels([unread2])["unread_activity_signals"], 0)

    def test_new_unread_channel_is_a_signal_without_message_id(self):
        self.store.observe_channels([self.preview("channel-old")], bootstrap=True)
        row = self.preview(
            "channel-new", read_state=False, incoming_unread=True
        )
        result = self.store.observe_channels([row])
        self.assertEqual(result["newly_observed_channels"], 1)
        self.assertEqual(result["unread_activity_signals"], 1)
        self.assertEqual(self.store.db.execute("SELECT COUNT(*) FROM messages").fetchone()[0], 0)

    def test_unread_preview_same_timestamp_is_not_guessed_as_a_second_message(self):
        t1 = "2026-11-29T10:00:00Z"
        self.store.observe_channels([self.preview("channel-a", preview_at=t1)], bootstrap=True)
        row = self.preview("channel-a", read_state=False, preview_at=t1, incoming_unread=True)
        self.assertEqual(self.store.observe_channels([row])["unread_activity_signals"], 1)
        # Repeated text or position cannot manufacture a second message identity.
        self.assertEqual(self.store.observe_channels([row])["unread_activity_signals"], 0)
        self.assertEqual(self.store.db.execute("SELECT COUNT(*) FROM messages").fetchone()[0], 0)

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

    def test_verified_platform_events_are_not_ingested_as_customer_messages(self):
        ready = {
            "origin": "https://www.avito.ru", "path": "/profile/messenger",
            "account_verified": True, "inbox_loaded": True, "loading": False,
            "filter_known": True, "filtered": False, "complete": True,
        }
        message = {"message_id": "m-1", "direction": "in", "text": "hello",
                   "at": "2026-01-01T10:00:00Z"}
        system = {"kind": "platform_system", "source_marker": "platformMessage/text",
                  "text": "synthetic platform reminder"}
        result = normalize_live_snapshot(ready | {"chats": [{"chat_id": "c-1", "messages": [system, message]}]})
        self.assertEqual([m.text for m in result[0].messages], ["hello"])
        with self.assertRaises(ReconRequired):
            normalize_live_snapshot(ready | {"chats": [{"chat_id": "c-1", "messages": [system | {"source_marker": "unknown"}]}]})
        with self.assertRaises(ReconRequired):
            normalize_live_snapshot(ready | {"chats": [{"chat_id": "c-1", "messages": [message | {"source_marker": "platformMessage/text"}]}]})

    def test_live_thread_accepts_only_explicit_platform_events_outside_direction_checks(self):
        thread = {
            "origin": "https://www.avito.ru",
            "path": "/profile/messenger/channel/c-1",
            "login_required": False, "captcha": False, "account_verified": True,
            "loading": False, "history_loaded": True,
            "bounded_window_verified": True,
            "chat_id": "c-1", "listing_title": "Slovak", "listing_id": "slovak-1",
            "peer_name": "Synthetic buyer", "root_count": 4,
            "messages": [
                {"kind": "platform_system", "source_marker": "platformMessage/text"},
                {"kind": "conversation", "source_marker": "", "message_id": "m-1",
                 "direction": "in", "text": "Dobrý deň", "at": "2026-01-01T10:00:00Z"},
                {"kind": "deleted", "source_marker": "", "message_id": "m-deleted",
                 "direction": "out", "text": "", "at": "2026-01-01T10:01:00Z",
                 "deleted": True, "channel_matches": True,
                 "direction_side_matches": True},
                {"kind": "platform_system", "source_marker": "platformMessage/text",
                 "text": "synthetic platform reminder"},
            ],
        }
        chat = normalize_live_thread(thread)
        self.assertEqual(chat.peer_name, "Synthetic buyer")
        self.assertEqual([message.message_id for message in chat.messages], ["m-1"])
        thread["messages"][2]["direction"] = ""
        with self.assertRaisesRegex(ReconRequired, "deleted event"):
            normalize_live_thread(thread)
        thread["messages"][2]["direction"] = "out"
        thread["messages"][0]["source_marker"] = "unknown"
        with self.assertRaisesRegex(ReconRequired, "platform event"):
            normalize_live_thread(thread)

    def test_exact_empty_chat_created_event_is_not_fabricated_into_a_message(self):
        thread = {
            "origin": "https://www.avito.ru",
            "path": "/profile/messenger/channel/chat-created-1",
            "login_required": False, "captcha": False, "account_verified": True,
            "loading": False, "history_loaded": True,
            "bounded_window_verified": True,
            "platform_event": "empty_chat_created",
            "chat_id": "chat-created-1", "listing_title": "Slovak",
            "listing_id": "slovak-1", "root_count": 1,
            "messages": [{
                "kind": "platform_system",
                "source_marker": "platformMessage/text",
                "text": "✏️ Пользователь создал чат, но пока ничего не написал. "
                        "Напишите первыми и ускорьте вашу сделку!",
            }],
        }
        chat = normalize_live_thread(thread)
        self.assertEqual(chat.messages, ())
        self.assertEqual(chat.platform_event, "empty_chat_created")
        thread["messages"][0]["text"] = "A different system event"
        with self.assertRaisesRegex(ReconRequired, "system marker"):
            normalize_live_thread(thread)

    def test_live_thread_preserves_verified_image_as_uninspected_attachment_metadata(self):
        thread = {
            "origin": "https://www.avito.ru",
            "path": "/profile/messenger/channel/c-1",
            "login_required": False, "captcha": False, "account_verified": True,
            "loading": False, "history_loaded": True,
            "bounded_window_verified": True,
            "chat_id": "c-1", "listing_title": "Slovak", "listing_id": "slovak-1",
            "root_count": 2,
            "messages": [
                {"kind": "conversation", "source_marker": "", "message_id": "m-1",
                 "direction": "in", "text": "Dobrý deň", "at": "2026-01-01T10:00:00Z"},
                {"kind": "attachment", "attachment_type": "image", "source_marker": "",
                 "message_id": "m-2", "direction": "in", "text": "",
                 "at": "2026-01-01T10:01:00Z", "deleted": False,
                 "channel_matches": True, "direction_side_matches": True},
            ],
        }
        chat = normalize_live_thread(thread)
        self.assertEqual([message.message_id for message in chat.messages], ["m-1", "m-2"])
        self.assertEqual(chat.messages[-1].direction, "in")
        self.assertIn("image", chat.messages[-1].text)
        self.assertIn("not inspected", chat.messages[-1].text)
        thread["messages"][1]["channel_matches"] = False
        with self.assertRaisesRegex(ReconRequired, "image attachment"):
            normalize_live_thread(thread)
        thread["messages"][1]["channel_matches"] = True
        thread["messages"][1]["attachment_type"] = "video"
        with self.assertRaisesRegex(ReconRequired, "image attachment"):
            normalize_live_thread(thread)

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
            guarded_send(
                target_chat_id="test-chat", allowlisted_chat_id="test-chat", visible_chat_id="test-chat",
                expected_account_name="Synthetic Seller", account_verified=True,
                body="text", reviewed_body="text", confirmation="wrong",
            )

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

    def test_isolated_chrome_launcher_runs_in_a_private_xvfb_display(self):
        command = chrome_command(
            "/usr/bin/google-chrome", "/private/profile", "Default", 9224,
            xvfb_run="/usr/bin/xvfb-run",
        )
        self.assertEqual(command[:4], [
            "/usr/bin/xvfb-run", "-a", "-s",
            "-screen 0 1280x900x24 -nolisten tcp",
        ])
        self.assertIn("--remote-debugging-address=127.0.0.1", command)
        self.assertIn("--user-data-dir=/private/profile", command)

    def test_chrome_no_sandbox_is_explicitly_configurable(self):
        with patch.dict("os.environ", {"AVITO_CHROME_NO_SANDBOX": "true"}):
            command = chrome_command(
                "/usr/bin/chromium", "/private/profile", "Default", 9224
            )
        self.assertEqual(command[1], "--no-sandbox")

    def test_chrome_uses_configured_loopback_socks_proxy(self):
        with patch.dict("os.environ", {"AVITO_CHROME_PROXY_SERVER": "socks5://127.0.0.1:10922"}):
            command = chrome_command(
                "/usr/bin/chromium", "/private/profile", "Default", 9224
            )
        self.assertIn("--proxy-server=socks5://127.0.0.1:10922", command)
        self.assertEqual(command[-1], "https://www.avito.ru/profile/messenger")

    def test_persistent_chrome_launcher_filters_worker_environment(self):
        command, managed = chrome_launch_command(
            "/usr/bin/google-chrome",
            "/private/profile",
            "Default",
            9224,
            systemd_run="/usr/bin/systemd-run",
            env_executable="/usr/bin/env",
            session_env={
                "HOME": "/home/test",
                "DISPLAY": ":1",
                "AVITO_EXPECTED_ACCOUNT_NAME": "private seller",
                "OPENAI_API_KEY": "secret",
            },
            unit_suffix="test",
        )
        self.assertTrue(managed)
        self.assertEqual(command[0], "/usr/bin/systemd-run")
        self.assertIn("--unit=avito-work-chrome-9224-test", command)
        self.assertIn("HOME=/home/test", command)
        self.assertIn("DISPLAY=:1", command)
        self.assertNotIn("AVITO_EXPECTED_ACCOUNT_NAME=private seller", command)
        self.assertNotIn("OPENAI_API_KEY=secret", command)
        self.assertNotIn("https://www.avito.ru/profile/messenger", command)

    def test_isolated_persistent_launcher_drops_wayland_and_marks_private_display(self):
        command, managed = chrome_launch_command(
            "/usr/bin/google-chrome", "/private/profile", "Default", 9224,
            systemd_run="/usr/bin/systemd-run", env_executable="/usr/bin/env",
            xvfb_run="/usr/bin/xvfb-run",
            session_env={
                "HOME": "/home/test", "DISPLAY": ":0",
                "WAYLAND_DISPLAY": "wayland-0", "DBUS_SESSION_BUS_ADDRESS": "private",
            },
            unit_suffix="xvfb-test",
        )
        self.assertTrue(managed)
        self.assertIn("/usr/bin/xvfb-run", command)
        self.assertIn("AVITO_CHROME_ISOLATED_DISPLAY=1", command)
        self.assertNotIn("WAYLAND_DISPLAY=wayland-0", command)
        self.assertNotIn("https://www.avito.ru/profile/messenger", command)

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
    async def test_unrelated_avito_listing_is_not_a_worker_inbox_candidate(self):
        class Page:
            def __init__(self, url):
                self.url = url

        inbox = Page("https://www.avito.ru/profile/messenger")
        listing = Page("https://www.avito.ru/moskva/predlozheniya_uslug/example")
        self.assertTrue(_is_messenger_inbox_page(inbox))
        self.assertFalse(_is_messenger_inbox_page(listing))

    async def test_only_collapses_duplicate_inboxes_for_same_verified_account(self):
        class Page:
            url = "https://www.avito.ru/profile/messenger"

            def __init__(self, visible):
                self.visible = visible
                self.closed = False

            async def evaluate(self, expression, *_args):
                if "document.visibilityState" in expression:
                    return self.visible
                return True

            async def close(self):
                self.closed = True

        active = Page(True)
        duplicate = Page(False)
        result = await _collapse_duplicate_messenger_pages(
            [active, duplicate], "Synthetic Seller"
        )
        self.assertEqual(result, [active])
        self.assertFalse(active.closed)
        self.assertTrue(duplicate.closed)

        first = Page(True)
        second = Page(True)
        result = await _collapse_duplicate_messenger_pages(
            [first, second], "Synthetic Seller"
        )
        self.assertEqual(result, [first])
        self.assertTrue(second.closed)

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

            async def wait_for_timeout(self, *_args, **_kwargs):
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
            process = type(
                "Process",
                (),
                {"pid": 4321, "returncode": None, "wait": AsyncMock(return_value=0)},
            )()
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
        self.assertNotIn(
            "https://www.avito.ru/profile/messenger", launch.await_args.args
        )


if __name__ == "__main__":
    unittest.main()
