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
            "name": "Пример языка",
            "language": "ru",
            "humanizer_profile": "example-tutor",
            "enabled": True,
            "timezone": "Europe/Moscow",
            "domain": "tutoring",
            "facts": {"teacher": "Тестовый преподаватель", "years_in_example_country": 1},
            "playbook": "Общая стратегия продаж из приватного файла.",
            "persona_instructions": "Позиционирование выбранной персоны: преподаватель примерного языка.",
            "offer": Offer(
                price_rub=1234,
                price_policy="on_request",
                trial_available=True,
                trial_free=True,
                contact_policy="ask_client",
                contact_channel="Telegram",
            ),
            "voice_description": "Коротко и естественно",
            "voice_prefer": ("Прямой ответ", "Один вопрос максимум"),
            "voice_avoid": ("Канцелярит",),
            "voice_examples": ("Здравствуйте, чем могу помочь с примерным языком?",),
        }
        values.update(kwargs)
        return Listing(**values)

    def test_sales_engine_builds_decision_and_dynamic_packet(self):
        listing = self.listing()
        state = SalesRuntimeContext(
            price_rub=987,
            availability_status="available",
            available_slots=("вторник 18:00 по Москве", "четверг 19:00 по Москве"),
            client_timezone="Europe/Moscow",
            platform="Google Meet",
            client_goal="поступление в примерную страну",
            current_level="A1",
            stage="scheduling",
        )
        plan = SalesEngine().plan_reply(listing, state)
        self.assertTrue(plan.allowed)
        self.assertEqual(plan.action, "coordinate_time")
        self.assertEqual(plan.objective, "coordinate_time")
        self.assertEqual(plan.message_type, "scheduling")
        self.assertEqual(plan.context["offer"]["price_rub"], 987)
        self.assertEqual(
            plan.context["conversation_state"]["available_slots"],
            ["вторник 18:00 по Москве", "четверг 19:00 по Москве"],
        )
        self.assertEqual(plan.context["client_timezone"], "Europe/Moscow")
        self.assertEqual(plan.context["listing_timezone"], "Europe/Moscow")
        self.assertEqual(plan.context["conversation_state"]["client_goal"], "поступление в примерную страну")
        rules = "\n".join(plan.business_rules)
        self.assertIn("987 ₽", rules)
        self.assertIn("единица измерения не подтверждена", rules)
        self.assertIn("Длительность пробного не подтверждена", rules)
        self.assertIn("только эти окна", rules)
        self.assertIn("Google Meet", rules)
        self.assertIn("Sales Engine приложения", rules)

    def test_uninspected_image_gets_safe_clarification_action(self):
        listing = self.listing(language="sk")
        request = build_chat_reply_request(
            listing,
            [("user", "[Avito attachment metadata: image; content not inspected]")],
            SalesRuntimeContext(stage="scheduling", client_goal="štúdium"),
        )
        self.assertEqual(request.context["sales_decision"]["action"], "clarify_uninspected_image")
        self.assertTrue(request.ask_question_override)
        rules = "\n".join(request.business_rules)
        self.assertIn("содержимое не просматривали", rules)
        self.assertIn("одной короткой просьбой описать", rules)
        self.assertNotIn("Попроси клиента прислать свой username", rules)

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
        self.assertIs(request.ask_question_override, True)
        self.assertEqual(request.context, plan.context)
        self.assertEqual(request.business_rules, list(plan.business_rules))
        self.assertIn("Всегда отвечай клиенту на русском языке", "\n".join(request.business_rules))
        self.assertEqual(request.message_type.value, plan.message_type)
        self.assertEqual(request.voice.description, "Коротко и естественно")
        self.assertEqual(request.voice.prefer[0], "Прямой ответ")
        self.assertEqual(request.voice.avoid[0], "Канцелярит")
        prepared = CommunicationFramework().prepare(request)
        rendered = "\n".join(item["content"] for item in prepared.messages)
        self.assertIn("Общая стратегия продаж из приватной конфигурации", rendered)
        self.assertIn("Позиционирование выбранной персоны", rendered)
        self.assertIn("преподаватель примерного языка", rendered)
        self.assertIn("coordinate_time", rendered)
        self.assertIn("только эти окна", rendered)

    def test_scheduling_reply_has_one_next_step_without_telegram_request(self):
        listing = self.listing(language="sk")
        plan = SalesEngine().plan_reply(
            listing, SalesRuntimeContext(stage="scheduling"),
            latest_message="Ktoré dni a časy vám vyhovujú?",
        )
        rules = "\n".join(plan.business_rules)
        self.assertIn("только один следующий шаг", rules)
        self.assertIn("Не проси Telegram", rules)
        self.assertNotIn("попроси контакт клиента", rules)

    def test_unknown_goal_reply_asks_goal_and_telegram_without_multiple_questions(self):
        request = build_chat_reply_request(
            self.listing(language="sk"),
            [("user", "Dobrý deň, zaujíma ma slovenčina.")],
            SalesRuntimeContext(stage="new"),
        )
        rules = "\n".join(request.business_rules)
        self.assertIn("один короткий вопрос о цели", rules)
        self.assertIn("Попроси клиента прислать свой username", rules)
        self.assertIs(request.ask_question_override, True)

    def test_latest_message_intent_overrides_default_stage_action(self):
        engine = SalesEngine()
        listing = self.listing()
        state = SalesRuntimeContext(stage="new")
        cases = (
            ("Сколько стоит занятие?", "answer_price_question", "chat_reply"),
            ("А есть бесплатное пробное занятие?", "answer_trial_question", "chat_reply"),
            ("Когда можно начать?", "coordinate_time", "scheduling"),
        )
        for message, action, message_type in cases:
            with self.subTest(message=message):
                plan = engine.plan_reply(listing, state, latest_message=message)
                self.assertEqual(plan.action, action)
                self.assertEqual(plan.message_type, message_type)

        request = build_chat_reply_request(
            listing,
            [("user", "Сколько стоит занятие?")],
            state,
        )
        self.assertEqual(request.context["sales_decision"]["action"], "answer_price_question")
        self.assertIs(request.ask_question_override, True)
        rules = "\n".join(request.business_rules)
        self.assertIn("стоимость зависит от цели и объёма", rules)
        self.assertIn("Не называй числовую цену в этом ответе в Avito", rules)

        objection = engine.plan_reply(
            listing,
            SalesRuntimeContext(
                quoted_price_rub=1234,
                price_state="quoted",
                stage="price_quoted",
            ),
            latest_message="Для меня это дороговато",
        )
        self.assertEqual(objection.action, "handle_price_objection")
        self.assertEqual(objection.message_type, "objection")

    def test_verified_history_prevents_repeating_goal_or_telegram_request(self):
        listing = self.listing(language="sk")
        conversation = [
            ("user", "Chcem sa učiť po slovensky kvôli práci."),
            ("assistant", "Pošlite mi, prosím, svoj Telegram username."),
            ("user", "Koľko to stojí?"),
        ]
        request = build_chat_reply_request(
            listing, conversation, SalesRuntimeContext(stage="unknown"),
        )
        state = request.context["conversation_state"]
        self.assertEqual(state["client_goal"], "stated in verified conversation history")
        self.assertTrue(state["contact_requested"])
        rules = "\n".join(request.business_rules)
        self.assertNotIn("один короткий вопрос о цели", rules)
        self.assertIn("Контакт уже запрашивали; не повторяй просьбу", rules)

    def test_second_price_question_gets_configured_quote(self):
        listing = self.listing(language="sk", offer=Offer(
            price_rub=987,
            price_unit="lekciu",
            price_policy="on_request",
            contact_policy="ask_client",
            contact_channel="Telegram",
        ))
        request = build_chat_reply_request(
            listing,
            [
                ("user", "Koľko stojí lekcia?"),
                ("assistant", "Cena závisí od vášho cieľa, môžeme to prebrať cez Telegram."),
                ("user", "Koľko stojí lekcia?"),
            ],
        )
        self.assertTrue(request.context["conversation_state"]["price_question_answered"])
        rules = "\n".join(request.business_rules)
        self.assertIn("987 ₽ за lekciu", rules)
        self.assertIn("Не откладывай цену до Telegram", rules)

    def test_latest_message_opt_out_blocks_and_refusal_closes_respectfully(self):
        engine = SalesEngine()
        listing = self.listing()
        blocked = engine.plan_reply(
            listing,
            SalesRuntimeContext(stage="discovery"),
            latest_message="Пожалуйста, больше не пишите",
        )
        self.assertFalse(blocked.allowed)
        self.assertEqual(blocked.block_reason, "client_opted_out")

        refusal = engine.plan_reply(
            listing,
            SalesRuntimeContext(stage="discovery"),
            latest_message="Спасибо, пока не интересно",
        )
        self.assertTrue(refusal.allowed)
        self.assertEqual(refusal.action, "respect_refusal")

    def test_slovak_buyer_intents_cover_accented_and_unaccented_text(self):
        engine = SalesEngine()
        listing = self.listing(language="sk")
        cases = (
            ("Prosím, nepíšte mi.", SalesRuntimeContext(), "blocked", "client_opted_out"),
            ("Už nemám záujem", SalesRuntimeContext(), "respect_refusal", None),
            ("Koľko stojí hodina?", SalesRuntimeContext(), "answer_price_question", None),
            ("Pre mňa je to príliš drahé", SalesRuntimeContext(
                quoted_price_rub=1234, price_state="quoted", stage="price_quoted"
            ), "handle_price_objection", None),
            ("Nemôžem si to dovoliť", SalesRuntimeContext(
                quoted_price_rub=1234, price_state="quoted", stage="price_quoted"
            ), "handle_price_objection", None),
            ("Je skúšobná hodina bezplatná?", SalesRuntimeContext(), "answer_trial_question", None),
            ("Kedy môžete začať?", SalesRuntimeContext(), "coordinate_time", None),
            ("Nemam zaujem", SalesRuntimeContext(), "respect_refusal", None),
            ("Kolko stoji lekcia?", SalesRuntimeContext(), "answer_price_question", None),
        )
        for message, state, expected, reason in cases:
            with self.subTest(message=message):
                plan = engine.plan_reply(listing, state, latest_message=message)
                if expected == "blocked":
                    self.assertFalse(plan.allowed)
                    self.assertEqual(plan.block_reason, reason)
                else:
                    self.assertTrue(plan.allowed)
                    self.assertEqual(plan.action, expected)

    def test_price_acceptance_is_decided_by_sales_engine(self):
        plan = SalesEngine().plan_reply(
            self.listing(),
            SalesRuntimeContext(
                quoted_price_rub=1234,
                price_state="accepted",
                stage="price_accepted",
            ),
        )
        rules = "\n".join(plan.business_rules)
        self.assertEqual(plan.action, "move_to_scheduling")
        self.assertIn("уже принял цену 1234 ₽", rules)
        self.assertNotIn("Называй эту цену только при прямом вопросе", rules)

    def test_price_objection_uses_one_configured_counteroffer(self):
        listing = self.listing(offer=Offer(
            price_rub=1234,
            counteroffer_price_rub=987,
            price_policy="on_request",
        ))
        plan = SalesEngine().plan_reply(
            listing,
            SalesRuntimeContext(
                quoted_price_rub=1234,
                price_state="declined",
                stage="price_quoted",
            ),
        )
        self.assertIn("один встречный вариант 987 ₽", "\n".join(plan.business_rules))
        used = SalesEngine().plan_reply(
            listing,
            SalesRuntimeContext(
                quoted_price_rub=1234,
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
            ({"quoted_price_rub": 1234}, "quoted price and price state"),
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
        conversation = [("user", "Хочу учить примерный язык"), ("assistant", "Давайте обсудим цель")]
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
        invalid_history = SalesEngine().plan_followup(
            listing, SalesRuntimeContext(), [("user", "Нужны занятия")]
        )
        self.assertFalse(invalid_history.allowed)
        self.assertEqual(
            invalid_history.block_reason,
            "followup_requires_unanswered_outbound",
        )

    def test_followup_uses_same_sales_packet(self):
        listing = self.listing(follow_up_enabled=True)
        conversation = [
            ("user", "Хочу переехать в примерную страну"),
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
        self.assertEqual(plan.objective, "one_soft_followup")
        self.assertIn("Общая стратегия продаж из приватной конфигурации", "\n".join(plan.business_rules))

    def test_synthetic_chat_pipeline_uses_mock_provider_and_never_sends(self):
        fixture = Path(__file__).parent / "fixtures" / "chat-reply-synthetic.json"
        result = run_chat_synthetic(fixture)
        self.assertEqual(result["status"], "ok")
        self.assertEqual(result["mode"], "synthetic")
        self.assertEqual(result["provider"], "mock")
        self.assertEqual(
            result["text"],
            "Да, пробное занятие бесплатное.",
        )
        self.assertFalse(result["sent"])
        import json
        fixture_data = json.loads(fixture.read_text(encoding="utf-8"))
        request = build_chat_reply_request(
            self.listing(language="sk"),
            [(item["role"], item["content"]) for item in fixture_data["conversation"]],
        )
        self.assertEqual(request.language, "sk")
        self.assertEqual(request.context["sales_decision"]["action"], "answer_trial_question")


if __name__ == "__main__":
    unittest.main()
