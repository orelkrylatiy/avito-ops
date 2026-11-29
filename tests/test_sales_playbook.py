import unittest
from pathlib import Path

from avito_worker.humanizer import (
    SalesRuntimeContext,
    build_chat_reply_request,
    build_followup_request,
    run_chat_synthetic,
)
from avito_worker.listing_config import Listing, Offer


class SalesPlaybookRequestTests(unittest.TestCase):
    def listing(self, **kwargs):
        values = {
            "id": "slovak",
            "name": "Словацкий язык",
            "language": "ru",
            "humanizer_profile": "ilya",
            "enabled": True,
            "timezone": "Europe/Moscow",
            "domain": "tutoring",
            "facts": {"teacher": "Илья", "years_in_slovakia": 10},
            "playbook_id": "slovak-conversations",
            "playbook": "Утвержденный плейбук: первое пробное бесплатное.",
            "offer": Offer(
                price_rub=2200,
                price_policy="on_request",
                trial_available=True,
                trial_free=True,
                contact_policy="ask_client",
                contact_channel="Telegram",
            ),
            "voice_description": "Коротко и естественно",
            "voice_prefer": ("Прямой ответ", "Один вопрос максимум"),
            "voice_avoid": ("Канцелярит",),
            "voice_examples": ("Здравствуйте, чем могу помочь со словацким?",),
        }
        values.update(kwargs)
        return Listing(**values)

    def test_dynamic_price_slots_platform_and_voice_are_assembled(self):
        from humanizer_framework import CommunicationFramework

        listing = self.listing()
        runtime = SalesRuntimeContext(
            price_rub=1800,
            availability_status="available",
            available_slots=("вторник 18:00 по Москве", "четверг 19:00 по Москве"),
            client_timezone="Europe/Moscow",
            platform="Google Meet",
            stage="scheduling",
        )
        request = build_chat_reply_request(
            listing,
            [("user", "Во вторник вечером можно?")],
            runtime,
        )
        self.assertEqual(request.context["price_rub"], 1800)
        self.assertEqual(
            request.context["availability"],
            ["вторник 18:00 по Москве", "четверг 19:00 по Москве"],
        )
        self.assertEqual(request.context["platform"], "Google Meet")
        self.assertEqual(request.context["client_timezone"], "Europe/Moscow")
        self.assertEqual(request.context["listing_timezone"], "Europe/Moscow")
        self.assertIn("1800 ₽", "\n".join(request.business_rules))
        self.assertIn("единица измерения не подтверждена", "\n".join(request.business_rules))
        self.assertIn("Длительность пробного не подтверждена", "\n".join(request.business_rules))
        self.assertIn("только один из этих слотов", "\n".join(request.business_rules))
        self.assertIn("Google Meet", "\n".join(request.business_rules))
        self.assertEqual(request.voice.description, "Коротко и естественно")
        self.assertEqual(request.voice.prefer[0], "Прямой ответ")
        self.assertEqual(request.voice.avoid[0], "Канцелярит")
        prepared = CommunicationFramework().prepare(request)
        rendered = "\n".join(item["content"] for item in prepared.messages)
        self.assertIn("Утверждённый Sales Playbook", rendered)
        self.assertIn("1800 ₽", rendered)
        self.assertIn("Google Meet", rendered)

    def test_price_acceptance_is_explicit_runtime_state(self):
        request = build_chat_reply_request(
            self.listing(),
            [("assistant", "Стоимость 2200 ₽ подходит?"), ("user", "Да, подходит")],
            SalesRuntimeContext(
                quoted_price_rub=2200,
                price_state="accepted",
                stage="price_accepted",
            ),
        )
        rules = "\n".join(request.business_rules)
        self.assertIn("уже явно согласился с ценой 2200 ₽", rules)
        self.assertNotIn("Называй эту цену только при прямом вопросе", rules)

    def test_unknown_schedule_never_becomes_a_free_slot(self):
        request = build_chat_reply_request(
            self.listing(),
            [("user", "Когда можно начать?")],
        )
        self.assertEqual(request.context["availability"], [])
        self.assertIn("Расписание ещё не проверено", "\n".join(request.business_rules))
        self.assertNotIn("availability", request.context["runtime"])

    def test_checked_empty_schedule_does_not_offer_a_slot(self):
        request = build_chat_reply_request(
            self.listing(),
            [("user", "Есть время на этой неделе?")],
            SalesRuntimeContext(availability_status="none"),
        )
        self.assertEqual(request.context["availability"], [])
        self.assertIn("свободных окон нет", "\n".join(request.business_rules))

    def test_unverified_slots_and_inconsistent_price_state_are_rejected(self):
        with self.assertRaisesRegex(ValueError, "availability status and slots"):
            SalesRuntimeContext(available_slots=("завтра 18:00",))
        with self.assertRaisesRegex(ValueError, "quoted price and price state"):
            SalesRuntimeContext(quoted_price_rub=2200)
        with self.assertRaisesRegex(ValueError, "client timezone"):
            SalesRuntimeContext(client_timezone="Mars/Olympus")

    def test_runtime_mapping_rejects_unknown_fields(self):
        with self.assertRaisesRegex(ValueError, "unsupported fields"):
            SalesRuntimeContext.from_mapping({"price_rub": 2200, "free_slot_guess": "tomorrow"})

    def test_opt_out_and_manual_review_block_reply_drafts(self):
        listing = self.listing()
        for runtime in (
            SalesRuntimeContext(do_not_contact=True),
            SalesRuntimeContext(manual_review_required=True),
        ):
            with self.assertRaisesRegex(ValueError, "blocked by conversation state"):
                build_chat_reply_request(listing, [("user", "Здравствуйте")], runtime)

    def test_explicit_refusal_can_be_acknowledged_without_continuing_sales(self):
        request = build_chat_reply_request(
            self.listing(),
            [("user", "Спасибо, пока не буду заниматься")],
            SalesRuntimeContext(client_refused=True),
        )
        rules = "\n".join(request.business_rules)
        self.assertIn("уважай решение", rules)
        self.assertIn("не продолжай продажу", rules)

    def test_followup_respects_opt_out_and_single_attempt(self):
        listing = self.listing(follow_up_enabled=True)
        conversation = [("user", "Хочу учить словацкий"), ("assistant", "Давайте обсудим цель")]
        for runtime in (
            SalesRuntimeContext(do_not_contact=True),
            SalesRuntimeContext(client_refused=True),
            SalesRuntimeContext(manual_review_required=True),
            SalesRuntimeContext(followup_attempted=True),
            SalesRuntimeContext(stage="closed"),
        ):
            with self.assertRaises(ValueError):
                build_followup_request(listing, conversation, runtime)

    def test_followup_request_uses_same_runtime_packet(self):
        listing = self.listing(follow_up_enabled=True)
        request = build_followup_request(
            listing,
            [("user", "Хочу переехать в Словакию"), ("assistant", "Можем начать с цели переезда")],
            SalesRuntimeContext(
                price_rub=2200,
                availability_status="available",
                available_slots=("суббота 11:00 по Москве",),
                stage="discovery",
            ),
        )
        self.assertEqual(request.context["availability"], ["суббота 11:00 по Москве"])
        self.assertIn("единственный источник доступности", "\n".join(request.business_rules))
        self.assertIn("единственный мягкий follow-up", "\n".join(request.business_rules))

    def test_synthetic_chat_pipeline_uses_mock_provider_and_never_sends(self):
        fixture = Path(__file__).parent / "fixtures" / "chat-reply-synthetic.json"
        result = run_chat_synthetic(fixture)
        self.assertEqual(result["status"], "ok")
        self.assertEqual(result["mode"], "synthetic")
        self.assertEqual(result["provider"], "mock")
        self.assertEqual(result["text"], "Стоимость 2200 ₽. Первое пробное занятие бесплатное.")
        self.assertFalse(result["sent"])


if __name__ == "__main__":
    unittest.main()
