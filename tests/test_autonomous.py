from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock, patch

from avito_worker.autonomous import (
    _record_sent_chat_welcome, make_chat_handler, requires_manual_review,
)
from avito_worker.autonomous_sender import validate_generated_body
from avito_worker.guards import OperationBlocked
from avito_worker.listing_config import Listing
from avito_worker.models import Chat, Message
from avito_worker.store import Store


class GeneratedMessageGuardTests(unittest.TestCase):
    def test_confirmed_empty_chat_welcome_is_stored_and_gets_a_followup_plan(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            store = Store(Path(temp_dir) / "worker.sqlite3")
            try:
                listing = Listing(
                    id="listing", name="Synthetic", language="ru",
                    humanizer_profile="default", enabled=True,
                    timezone="Europe/Moscow", follow_up_enabled=True,
                    follow_up_delay_minutes=1440, quiet_hours_enabled=False,
                )
                empty_chat = Chat(
                    chat_id="new-chat", title="Synthetic", listing_id=listing.id,
                    messages=(), platform_event="empty_chat_created",
                )
                store.ingest([empty_chat], bootstrap=True)
                planned = _record_sent_chat_welcome(
                    store, empty_chat, listing,
                    {
                        "status": "sent", "message_id": "visible-stable-id",
                        "sent_at": "2026-11-29T12:00:00+00:00",
                    },
                    "Synthetic welcome",
                )
                self.assertEqual(planned, 1)
                self.assertEqual(
                    store.db.execute(
                        "SELECT last_observed_message_id FROM chats WHERE chat_id='new-chat'"
                    ).fetchone()[0],
                    "visible-stable-id",
                )
                self.assertEqual(store.followup_plans()[0]["status"], "pending")
            finally:
                store.close()

    def test_humanizer_rejects_long_client_echo_but_allows_short_acknowledgement(self):
        from types import SimpleNamespace
        from avito_worker.humanizer import _validate_action_copy, _validate_no_long_echo

        request = SimpleNamespace(conversation=[SimpleNamespace(
            content="Понял, тогда будем готовиться к словацкому для учебы",
        )])
        _validate_no_long_echo("О, классная цель!", request)
        with self.assertRaisesRegex(OperationBlocked, "echoes the client's wording"):
            _validate_no_long_echo(
                "Будем готовиться к словацкому для учебы, это хорошая цель.", request,
            )

        proposal = "завтра, 7 декабря в 16:00 по мск"
        request = SimpleNamespace(
            context={
                "sales_decision": {"action": "offer_trial"},
                "trial_proposal": {"label": proposal},
                "offer": {},
            },
        )
        _validate_action_copy(
            f"О, классная цель! Могу предложить пробное {proposal} — подойдёт?", request,
        )
        with self.assertRaisesRegex(OperationBlocked, "omitted the selected Moscow slot"):
            _validate_action_copy("Завтра в удобное время?", request)

        request.context = {
            "sales_decision": {"action": "request_external_contact"},
            "conversation_state": {"confirmed_trial_slot": None, "price_state": "accepted"},
            "offer": {},
        }
        with self.assertRaisesRegex(OperationBlocked, "premature"):
            _validate_action_copy("Оставьте Telegram?", request)

    def test_identity_questions_require_human_review(self):
        for text in (
            "Вы ИИ?", "Вы бот или реальный человек?", "С кем я сейчас общаюсь?",
            "Ты нейросеть?",
        ):
            with self.subTest(text=text):
                self.assertTrue(requires_manual_review(text))
        self.assertFalse(requires_manual_review("Сколько стоит занятие?"))

    def test_russian_guard_rejects_slovak_and_multiple_ctas(self):
        validate_generated_body("Спасибо, напишите удобное время.", kind="reply")
        validate_generated_body(
            "Пришлите ваш юзернейм в Telegram (можно просто username), и продолжим там)",
            kind="reply",
        )
        with self.assertRaisesRegex(OperationBlocked, "Russian-language"):
            validate_generated_body("Aký je váš cieľ pri učení slovenčiny?", kind="reply")
        with self.assertRaisesRegex(OperationBlocked, "combines scheduling and contact"):
            validate_generated_body(
                "Когда вам удобно? Напишите также свой Telegram.", kind="reply"
            )

    def test_followup_rejects_exact_time_and_semicolons(self):
        with self.assertRaisesRegex(OperationBlocked, "exact time"):
            validate_generated_body(
                "Давайте спишемся в Telegram завтра в 17:00",
                kind="followup",
            )
        with self.assertRaisesRegex(OperationBlocked, "exact time"):
            validate_generated_body(
                "Здравствуйте! Давайте выберем в Telegram, завтра в 17:00",
                kind="reply",
            )
        with self.assertRaisesRegex(OperationBlocked, "exact time"):
            validate_generated_body(
                "Давайте спишемся в Telegram завтра в 17 часов",
                kind="followup",
            )
        with self.assertRaisesRegex(OperationBlocked, "semicolon"):
            validate_generated_body(
                "Завтра удобно; напишите свой Telegram",
                kind="followup",
            )

    def test_russian_output_guard_rejects_non_russian_text(self):
        for body in (
            "Thank you. Please tell me when you are available.",
            "Můžete mi napsat, kdy se vám to hodí?",
        ):
            with self.subTest(body=body), self.assertRaises(OperationBlocked):
                validate_generated_body(body, kind="reply")

    def test_followup_guard_rejects_closing_instead_of_selling(self):
        with self.assertRaises(OperationBlocked):
            validate_generated_body("Здравствуйте, если решите попробовать, больше не буду отвлекать.", kind="followup")
        with self.assertRaisesRegex(OperationBlocked, "not repeat a greeting"):
            validate_generated_body("Здравствуйте, пробное занятие бесплатное.", kind="followup")
        with self.assertRaisesRegex(OperationBlocked, "more than 2 sentences"):
            validate_generated_body("Первое. Второе. Третье.", kind="followup")
        validate_generated_body(
            "Пробное занятие бесплатное. Когда вам удобно продолжить?",
            kind="followup",
        )
        validate_generated_body("Стоимость занятия — 987 ₽.", kind="reply")

    def test_reply_guard_allows_four_sentences_but_followup_stays_at_two(self):
        validate_generated_body(
            "Первое. Второе. Третье. Четвёртое.", kind="reply"
        )
        with self.assertRaisesRegex(OperationBlocked, "more than 4 sentences"):
            validate_generated_body(
                "Первое. Второе. Третье. Четвёртое. Пятое.", kind="reply"
            )
        with self.assertRaisesRegex(OperationBlocked, "more than 2 sentences"):
            validate_generated_body("Первое. Второе. Третье.", kind="followup")


class AutonomousBootstrapGuardTests(unittest.IsolatedAsyncioTestCase):
    async def test_identity_question_is_held_and_marked_for_telegram(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            store = Store(Path(temp_dir) / "worker.sqlite3")
            try:
                store.ingest([], bootstrap=True)
                store.db.execute(
                    "UPDATE meta SET value=? WHERE key='bootstrapped'",
                    ((datetime.now(UTC) - timedelta(minutes=1)).isoformat(),),
                )
                listing = Listing(
                    id="slovak-listing", name="Slovak", language="ru",
                    humanizer_profile="default", enabled=True,
                    timezone="Europe/Bratislava",
                )
                chat = Chat(
                    chat_id="identity-question", title="Slovak", listing_id=listing.id,
                    messages=(Message(
                        "identity-inbound", "in", "Вы ИИ?",
                        (datetime.now(UTC) - timedelta(seconds=1)).isoformat(),
                    ),),
                )
                handler, counts = make_chat_handler(
                    store=store, listings={listing.id: listing}, provider=object(),
                    expected_account_name="Owner",
                )
                with patch("avito_worker.autonomous.send_autonomous_message", new=AsyncMock()) as send:
                    await handler(object(), chat, listing)
                self.assertEqual(send.await_count, 0)
                self.assertEqual(counts["manual_review"], 1)
                pending = store.pending_telegram_notifications()
                self.assertEqual(pending[0]["manual_review_reason"], "identity_question")
            finally:
                store.close()

    async def test_unknown_send_can_only_be_reconciled_once_with_stable_visible_id(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            store = Store(Path(temp_dir) / "worker.sqlite3")
            try:
                chat = Chat(
                    chat_id="reconcile-chat", title="Slovak", listing_id="listing",
                    messages=(Message(
                        "source-inbound", "in", "A customer message",
                        "2026-11-30T10:00:00+01:00",
                    ),),
                )
                store.ingest([chat], bootstrap=True)
                item = store.reserve_autonomous_send(
                    chat_id=chat.chat_id, source_message_id="source-inbound",
                    kind="reply", body="A prepared reply",
                )
                self.assertTrue(store.begin_autonomous_send(int(item["id"])))
                self.assertTrue(store.finish_autonomous_send(int(item["id"]), confirmed=False))
                self.assertTrue(store.reconcile_unknown_autonomous_send(
                    int(item["id"]), sent_message_id="stable-visible-outbound",
                ))
                self.assertFalse(store.reconcile_unknown_autonomous_send(
                    int(item["id"]), sent_message_id="different-id",
                ))
                saved = store.db.execute(
                    "SELECT status,sent_message_id FROM autonomous_outbox WHERE id=?",
                    (item["id"],),
                ).fetchone()
                self.assertEqual(saved, ("sent", "stable-visible-outbound"))
            finally:
                store.close()

    async def test_bootstrapped_inbound_snapshot_is_never_replied_to(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            store = Store(Path(temp_dir) / "worker.sqlite3")
            try:
                listing = Listing(
                    id="slovak-listing", name="Slovak", language="ru",
                    humanizer_profile="default", enabled=True,
                    timezone="Europe/Bratislava",
                )
                chat = Chat(
                    chat_id="stable-channel-id", title="Slovak",
                    listing_id=listing.id,
                    messages=(Message(
                        "stable-inbound-id", "in", "A historical customer message",
                        "2026-11-30T10:00:00+01:00",
                    ),),
                )
                store.ingest([chat], bootstrap=True)
                handler, counts = make_chat_handler(
                    store=store, listings={listing.id: listing}, provider=object(),
                    expected_account_name="Owner",
                )

                class Page:
                    async def evaluate(self, *_args, **_kwargs):
                        raise AssertionError("historical bootstrap must not reach the sender")

                await handler(Page(), chat, listing)
                self.assertEqual(counts["replies_sent"], 0)
                self.assertEqual(counts["errors"], 0)
                self.assertIsNone(store.autonomous_send_item(
                    chat_id=chat.chat_id,
                    source_message_id=chat.messages[-1].message_id,
                    kind="reply",
                ))
            finally:
                store.close()

    async def test_post_bootstrap_inbound_retries_after_any_generation_failure(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            store = Store(Path(temp_dir) / "worker.sqlite3")
            try:
                store.ingest([], bootstrap=True)
                listing = Listing(
                    id="slovak-listing", name="Slovak", language="ru",
                    humanizer_profile="default", enabled=True,
                    timezone="Europe/Bratislava",
                )
                chat = Chat(
                    chat_id="new-channel", title="Slovak", listing_id=listing.id,
                    messages=(Message(
                        "new-inbound", "in", "Dobrý deň, zaujíma ma hodina.",
                        (datetime.now(UTC) + timedelta(seconds=2)).isoformat(),
                    ),),
                )
                handler, counts = make_chat_handler(
                    store=store, listings={listing.id: listing}, provider=object(),
                    expected_account_name="Owner",
                )
                page = object()
                with patch(
                    "avito_worker.humanizer.generate_chat_reply",
                    side_effect=[ValueError("invalid generated response"), "Dobrý deň."],
                ) as generate, patch(
                    "avito_worker.autonomous.send_autonomous_message",
                    new=AsyncMock(return_value={"status": "sent"}),
                ) as send:
                    await handler(page, chat, listing)
                    retry = store.autonomous_generation_retry(
                        chat_id=chat.chat_id, source_message_id=chat.messages[-1].message_id,
                    )
                    self.assertEqual(retry["status"], "pending")
                    store.db.execute(
                        "UPDATE autonomous_generation_retries SET next_attempt_at_utc=? "
                        "WHERE chat_id=? AND source_message_id=?",
                        ((datetime.now(UTC) - timedelta(seconds=1)).isoformat(),
                         chat.chat_id, chat.messages[-1].message_id),
                    )
                    due = store.due_autonomous_generation_retries(
                        now=datetime.now(UTC), listings={listing.id: listing},
                    )
                    self.assertEqual(len(due), 1)
                    await handler(page, chat, listing)
                self.assertEqual(generate.call_count, 2)
                self.assertEqual(send.await_count, 1)
                self.assertEqual(counts["errors"], 1)
                self.assertEqual(counts["replies_sent"], 1)
                retry = store.db.execute(
                    "SELECT status,attempt_count FROM autonomous_generation_retries "
                    "WHERE chat_id=? AND source_message_id=?",
                    (chat.chat_id, chat.messages[-1].message_id),
                ).fetchone()
                self.assertEqual(tuple(retry), ("completed", 1))
            finally:
                store.close()

    async def test_due_generation_retry_can_resume_only_its_expired_reply_window(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            store = Store(Path(temp_dir) / "worker.sqlite3")
            try:
                store.ingest([], bootstrap=True)
                listing = Listing(
                    id="slovak-listing", name="Slovak", language="ru",
                    humanizer_profile="default", enabled=True,
                    timezone="Europe/Bratislava",
                )
                now = datetime.now(UTC)
                chat = Chat(
                    chat_id="retry-only-channel", title="Slovak", listing_id=listing.id,
                    messages=(Message(
                        "old-but-retryable", "in", "Сколько стоит пробное занятие?",
                        (now - timedelta(hours=8)).isoformat(),
                    ),),
                )
                store.ingest([chat])
                store.schedule_autonomous_generation_retry(
                    chat_id=chat.chat_id,
                    source_message_id=chat.messages[-1].message_id,
                    listing_id=listing.id,
                    now=now - timedelta(seconds=3),
                    error_type="ProviderExecutionError",
                    retry_delay_seconds=1,
                )
                due = store.due_autonomous_generation_retries(
                    now=now, listings={listing.id: listing},
                )
                self.assertEqual([item["chat_id"] for item in due], [chat.chat_id])
                handler, counts = make_chat_handler(
                    store=store, listings={listing.id: listing}, provider=object(),
                    expected_account_name="Owner",
                )
                with patch(
                    "avito_worker.humanizer.generate_chat_reply",
                    return_value="Здравствуйте, стоимость уточню по вашему вопросу.",
                ), patch(
                    "avito_worker.autonomous.send_autonomous_message",
                    new=AsyncMock(return_value={"status": "sent"}),
                ) as send:
                    await handler(object(), chat, listing)
                self.assertEqual(send.await_count, 1)
                self.assertEqual(counts["replies_sent"], 1)
                status = store.db.execute(
                    "SELECT status FROM autonomous_generation_retries WHERE chat_id=?",
                    (chat.chat_id,),
                ).fetchone()[0]
                self.assertEqual(status, "completed")
            finally:
                store.close()

    async def test_first_seen_pre_bootstrap_inbound_is_not_a_reply_trigger(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            store = Store(Path(temp_dir) / "worker.sqlite3")
            try:
                store.ingest([], bootstrap=True)
                listing = Listing(
                    id="slovak-listing", name="Slovak", language="ru",
                    humanizer_profile="default", enabled=True,
                    timezone="Europe/Bratislava",
                )
                old_message = datetime.now(UTC) - timedelta(minutes=5)
                chat = Chat(
                    chat_id="not-in-bootstrap-window", title="Slovak",
                    listing_id=listing.id,
                    messages=(Message(
                        "first-seen-old-inbound", "in", "A pre-bootstrap message",
                        old_message.isoformat(),
                    ),),
                )
                handler, counts = make_chat_handler(
                    store=store, listings={listing.id: listing}, provider=object(),
                    expected_account_name="Owner",
                )

                class Page:
                    async def evaluate(self, *_args, **_kwargs):
                        raise AssertionError("pre-bootstrap inbound must not reach the sender")

                await handler(Page(), chat, listing)
                self.assertEqual(counts["replies_sent"], 0)
                self.assertEqual(counts["errors"], 0)
                self.assertIsNone(store.autonomous_send_item(
                    chat_id=chat.chat_id,
                    source_message_id=chat.messages[-1].message_id,
                    kind="reply",
                ))
            finally:
                store.close()

    async def test_explicit_backlog_mode_handles_old_unanswered_inbound_once(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            store = Store(Path(temp_dir) / "worker.sqlite3")
            try:
                store.ingest([], bootstrap=True)
                listing = Listing(
                    id="slovak-listing", name="Slovak", language="ru",
                    humanizer_profile="default", enabled=True,
                    timezone="Europe/Bratislava",
                )
                chat = Chat(
                    chat_id="old-unanswered-channel", title="Slovak", listing_id=listing.id,
                    messages=(Message(
                        "old-inbound", "in", "Ako prebieha hodina?",
                        (datetime.now(UTC) - timedelta(days=2)).isoformat(),
                    ),),
                )
                handler, counts = make_chat_handler(
                    store=store, listings={listing.id: listing}, provider=object(),
                    expected_account_name="Owner", process_existing_unanswered=True,
                )
                with patch(
                    "avito_worker.humanizer.generate_chat_reply", return_value="Dobrý deň."
                ), patch(
                    "avito_worker.autonomous.send_autonomous_message",
                    new=AsyncMock(return_value={"status": "sent"}),
                ) as send:
                    await handler(object(), chat, listing)
                self.assertEqual(send.await_count, 1)
                self.assertEqual(counts["replies_sent"], 1)
            finally:
                store.close()

    async def test_username_is_blocked_before_outbox_or_ui_action(self):
        from avito_worker.autonomous_sender import send_autonomous_message
        from avito_worker.guards import OperationBlocked

        class NeverStore:
            def reserve_autonomous_send(self, **_kwargs):
                raise AssertionError("username must be blocked before outbox reservation")

        chat = Chat(
            chat_id="username-check", title="Slovak", listing_id="listing",
            messages=(Message("source", "in", "Question", "2026-11-30T10:00:00+01:00"),),
        )
        for body in ("Môj kontakt je @ilyaTutor", "https://t.me/ilyaTutor"):
            with self.assertRaises(OperationBlocked):
                await send_autonomous_message(
                    page=object(), store=NeverStore(), chat=chat,
                    source_message_id="source", source_direction="in", kind="reply",
                    body=body, expected_account_name="Owner",
                )

    async def test_stale_source_is_blocked_if_a_newer_message_arrived(self):
        from avito_worker.autonomous_sender import send_autonomous_message
        from avito_worker.guards import ReconRequired

        class NeverStore:
            def reserve_autonomous_send(self, **_kwargs):
                raise AssertionError("a stale source must be blocked before outbox reservation")

        chat = Chat(
            chat_id="stale-source-check", title="Slovak", listing_id="listing",
            messages=(
                Message("our-old-reply", "out", "Môžeme skúsiť hodinu?", "2026-11-30T10:00:00+01:00"),
                Message("new-customer-answer", "in", "Večer mi vyhovuje.", "2026-11-30T10:10:00+01:00"),
            ),
        )
        with self.assertRaisesRegex(ReconRequired, "no longer the latest"):
            await send_autonomous_message(
                page=object(), store=NeverStore(), chat=chat,
                source_message_id="our-old-reply", source_direction="out",
                kind="followup", body="Когда вам удобно провести пробное занятие?",
                expected_account_name="Owner",
            )

    async def test_exact_worker_composer_draft_resumes_single_click_send(self):
        from avito_worker.autonomous_sender import (
            _SOURCE_CHECK_JS, send_autonomous_message,
        )

        class Locator:
            def __init__(self, page, kind):
                self.page, self.kind = page, kind

            async def count(self):
                return 1

            async def evaluate(self, _script):
                return self.page.composer

            async def fill(self, value):
                self.page.fill_calls += 1
                self.page.composer = value

            async def is_enabled(self):
                return True

            async def click(self, **_kwargs):
                self.page.clicks += 1
                self.page.composer = ""

        class Page:
            def __init__(self, body):
                self.composer = body
                self.clicks = self.fill_calls = 0

            async def evaluate(self, script, _argument=None):
                if script == _SOURCE_CHECK_JS:
                    if self.clicks:
                        return {
                            "targetMatches": True, "accountVerified": True,
                            "latestSourceMatches": True, "outgoingMatches": 1,
                            "newMessageId": "confirmed-id",
                            "newMessageAt": "2026-12-12T06:00:00+00:00",
                        }
                    return {
                        "targetMatches": True, "accountVerified": True,
                        "latestSourceMatches": True, "outgoingMatches": 0,
                    }
                return {}

            def locator(self, selector):
                return Locator(self, selector)

            async def wait_for_timeout(self, _ms):
                return None

        with tempfile.TemporaryDirectory() as d:
            store = Store(Path(d) / "worker.sqlite3")
            now = datetime.now(UTC).isoformat()
            chat = Chat(
                "resume-draft-chat", "Synthetic", (
                    Message("source", "in", "Подскажите, пожалуйста", now),
                ), listing_id="listing",
            )
            store.ingest([chat], bootstrap=True)
            body = "Здравствуйте, спасибо за ваш вопрос"
            page = Page(body)
            try:
                with patch(
                    "avito_worker.autonomous_sender.normalize_send_ui_snapshot",
                    return_value={
                        "account_verified": True,
                        "composer_candidates": [{}],
                        "send_button_candidates": [{}],
                    },
                ):
                    result = await send_autonomous_message(
                        page=page, store=store, chat=chat,
                        source_message_id="source", source_direction="in",
                        kind="reply", body=body,
                        expected_account_name="Synthetic Seller",
                    )
                self.assertEqual(result["status"], "sent")
                self.assertEqual(page.fill_calls, 0)
                self.assertEqual(page.clicks, 1)
                self.assertEqual(store.autonomous_send_item(
                    chat_id=chat.chat_id, source_message_id="source", kind="reply",
                )["status"], "sent")
            finally:
                store.close()


if __name__ == "__main__":
    unittest.main()
