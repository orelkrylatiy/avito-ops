import unittest
from pathlib import Path

from avito_worker.humanizer import (
    build_chat_reply_request,
    build_followup_request,
    build_humanizer_request,
    run_chat_synthetic,
)
from avito_worker.listing_config import Listing, Offer
from avito_worker.sales_engine import SalesEngine, SalesRuntimeContext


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
            "playbook": "Утверждённый плейбук: первое пробное бесплатное.",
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

    def test_sales_engine_builds_decision_and_dynamic_packet(self):
        listing = self.listing()
        state = SalesRuntimeContext(
            price_rub=1800,
            availability_status="available",
            available_slots=("вторник 18:00 по Москве", "четверг 19:00 по Москве"),
            client_timezone="Europe/Moscow",
            platform="Google Meet",
            client_goal="поступление в Словакию",
            current_level="A1",
            stage="scheduling",
        )
        plan = SalesEngine().plan_reply(listing, state)
        self.assertTrue(plan.allowed)
        self.assertEqual(plan.action, "coordinate_time")
        self.assertEqual(plan.message_type, "scheduling")
        self.assertEqual(plan.context["offer"]["price_rub"], 1800)
        self.assertEqual(
            plan.context["conversation_state"]["available_slots"],
            ["вторник 18:00 по Москве", "четверг 19:00 по Москве"],
        )
        self.assertEqual(plan.context["client_timezone"], "Europe/Moscow")
        self.assertEqual(plan.context["listing_timezone"], "Europe/Moscow")
        self.assertEqual(plan.context["conversation_state"]["client_goal"], "поступление в Словакию")
        rules = "\n".join(plan.business_rules)
        self.assertIn("1800 ₽", rules)
        self.assertIn("единица измерения не подтверждена", rules)
        self.assertIn("Длительность пробного не подтверждена", rules)
        self.assertIn("только эти окна", rules)
        self.assertIn("Google Meet", rules)
        self.assertIn("Sales Engine приложения", rules)

    def test_humanizer_adapter_only_maps_the_sales_plan(self):
        from humanizer_framework import CommunicationFramework

        listing = self.listing()
        conversation = [("user", "Во вторник вечером можно?")]
        plan = SalesEngine().plan_reply(
            listing,
            SalesRuntimeContext(
                availability_status="available",
                available_slots=("вторник 18:00 по Москве",),
                stage="scheduling",
            ),
        )
        request = build_humanizer_request(listing, conversation, plan)
        self.assertEqual(request.context, plan.context)
        self.assertEqual(request.business_rules, list(plan.business_rules))
        self.assertEqual(request.message_type, plan.message_type)
        self.assertEqual(request.voice.description, "Коротко и естественно")
        self.assertEqual(request.voice.prefer[0], "Прямой ответ")
        self.assertEqual(request.voice.avoid[0], "Канцелярит")
        prepared = CommunicationFramework().prepare(request)
        rendered = "\n".join(item["content"] for item in prepared.messages)
        self.assertIn("Утверждённый Sales Playbook", rendered)
        self.assertIn("coordinate_time", rendered)
        self.assertIn("только эти окна", rendered)

    def test_price_acceptance_is_decided_by_sales_engine(self):
        plan = SalesEngine().plan_reply(
            self.listing(),
            SalesRuntimeContext(
                quoted_price_rub=2200,
                price_state="accepted",
                stage="price_accepted",
            ),
        )
        rules = "\n".join(plan.business_rules)
        self.assertEqual(plan.action, "move_to_scheduling")
        self.assertIn("уже принял цену 2200 ₽", rules)
        self.assertNotIn("Называй эту цену только при прямом вопросе", rules)

    def test_price_objection_uses_one_configured_counteroffer(self):
        listing = self.listing(offer=Offer(
            price_rub=2200,
            counteroffer_price_rub=1800,
            price_policy="on_request",
        ))
        plan = SalesEngine().plan_reply(
            listing,
            SalesRuntimeContext(
                quoted_price_rub=2200,
                price_state="declined",
                stage="price_quoted",
            ),
        )
        self.assertIn("один встречный вариант 1800 ₽", "\n".join(plan.business_rules))
        used = SalesEngine().plan_reply(
            listing,
            SalesRuntimeContext(
                quoted_price_rub=2200,
                price_state="declined",
                counteroffer_offered=True,
                stage="price_quoted",
            ),
        )
        self.assertIn("повторно её не предлагай", "\n".join(used.business_rules))

    def test_unknown_schedule_never_becomes_a_free_slot(self):
        plan = SalesEngine().plan_reply(
            self.listing(),
            SalesRuntimeContext(stage="scheduling"),
        )
        self.assertEqual(plan.context["conversation_state"]["available_slots"], [])
        self.assertIn("Расписание не проверено", "\n".join(plan.business_rules))

    def test_checked_empty_schedule_does_not_offer_a_slot(self):
        plan = SalesEngine().plan_reply(
            self.listing(),
            SalesRuntimeContext(availability_status="none", stage="scheduling"),
        )
        self.assertEqual(plan.context["conversation_state"]["available_slots"], [])
        self.assertIn("свободных окон нет", "\n".join(plan.business_rules))

    def test_invalid_runtime_state_is_rejected(self):
        for kwargs, error in (
            ({"available_slots": ("завтра 18:00",)}, "availability status and slots"),
            ({"quoted_price_rub": 2200}, "quoted price and price state"),
            ({"client_timezone": "Mars/Olympus"}, "client timezone"),
            ({"free_slot_guess": "tomorrow"}, "unsupported fields"),
        ):
            with self.subTest(kwargs=kwargs), self.assertRaisesRegex(ValueError, error):
                SalesRuntimeContext.from_mapping(kwargs)

    def test_opt_out_and_manual_review_block_in_sales_engine(self):
        listing = self.listing()
        for state in (
            SalesRuntimeContext(do_not_contact=True),
            SalesRuntimeContext(manual_review_required=True),
        ):
            plan = SalesEngine().plan_reply(listing, state)
            self.assertFalse(plan.allowed)
            with self.assertRaisesRegex(ValueError, "sales engine blocked generation"):
                build_humanizer_request(listing, [("user", "Здравствуйте")], plan)

    def test_explicit_refusal_can_be_acknowledged_without_continuing_sales(self):
        plan = SalesEngine().plan_reply(
            self.listing(),
            SalesRuntimeContext(client_refused=True),
        )
        self.assertTrue(plan.allowed)
        self.assertEqual(plan.action, "respect_refusal")
        self.assertIn("не продолжай продажу", "\n".join(plan.business_rules))

    def test_followup_eligibility_is_owned_by_sales_engine(self):
        listing = self.listing(follow_up_enabled=True)
        conversation = [("user", "Хочу учить словацкий"), ("assistant", "Давайте обсудим цель")]
        for state in (
            SalesRuntimeContext(do_not_contact=True),
            SalesRuntimeContext(client_refused=True),
            SalesRuntimeContext(manual_review_required=True),
            SalesRuntimeContext(followup_attempted=True),
            SalesRuntimeContext(stage="closed"),
            SalesRuntimeContext(stage="booked", confirmed_trial_slot="завтра 18:00"),
        ):
            plan = SalesEngine().plan_followup(listing, state, conversation)
            self.assertFalse(plan.allowed)
        with self.assertRaises(ValueError):
            SalesEngine().plan_followup(
                listing, SalesRuntimeContext(), [("user", "Нужны занятия")]
            )

    def test_followup_uses_same_sales_packet(self):
        listing = self.listing(follow_up_enabled=True)
        conversation = [
            ("user", "Хочу переехать в Словакию"),
            ("assistant", "Можем начать с цели переезда"),
        ]
        plan = SalesEngine().plan_followup(
            listing,
            SalesRuntimeContext(
                availability_status="available",
                available_slots=("суббота 11:00 по Москве",),
                stage="discovery",
            ),
            conversation,
        )
        self.assertTrue(plan.allowed)
        self.assertEqual(plan.action, "one_soft_followup")
        self.assertEqual(plan.message_type, "follow_up")
        self.assertEqual(plan.context["conversation_state"]["available_slots"], ["суббота 11:00 по Москве"])
        self.assertIn("единственный мягкий", "\n".join(plan.business_rules))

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
