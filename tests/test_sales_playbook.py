import unittest
from dataclasses import replace
from datetime import datetime, time
from pathlib import Path
from unittest.mock import patch
from zoneinfo import ZoneInfo

from avito_worker.humanizer import (
    _polish_message_end,
    build_chat_reply_request,
    build_followup_request,
    build_humanizer_request,
    generate_chat_reply,
    generate_followup,
    run_chat_synthetic,
)
from avito_worker.listing_config import Listing, Offer, TrialSchedule
from avito_worker.sales_engine import SalesEngine, SalesRuntimeContext
from avito_worker.guards import OperationBlocked


class SalesPlaybookRequestTests(unittest.TestCase):
    def test_corrects_known_generated_price_word_transposition(self):
        self.assertEqual(
            _polish_message_end("Занятие в паре сотит 1 500 ₽ в час."),
            "Занятие в паре стоит 1 500 ₽ в час",
        )

    def test_blocks_unrequested_defer_copy_for_a_non_deferred_lead(self):
        from types import SimpleNamespace
        from avito_worker.humanizer import _validate_action_copy
        from avito_worker.guards import OperationBlocked

        request = SimpleNamespace(context={"sales_decision": {
            "action": "answer_and_discover_goal", "buyer_intent": "unknown",
        }})
        with self.assertRaises(OperationBlocked):
            _validate_action_copy(
                "Здравствуйте, подумайте спокойно и напишите завтра", request,
            )

    def test_plain_expensive_objection_gets_objection_action(self):
        plan = SalesEngine().plan_reply(
            self.listing(),
            SalesRuntimeContext(),
            latest_message="Дорого",
        )
        self.assertEqual(plan.action, "handle_price_objection")

    @staticmethod
    def trial_schedule():
        return TrialSchedule(
            timezone="Europe/Moscow",
            weekdays_start=time(14), weekdays_end=time(19),
            weekends_start=time(12), weekends_end=time(20),
            weekdays_proposals=(time(16), time(17), time(18)),
            weekends_proposals=(time(14), time(16), time(18)),
        )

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
                trial_format="individual",
                contact_policy="ask_client",
                contact_channel="номер телефона или Telegram username",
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
            available_slots=("вторник 18:00 по мск", "четверг 19:00 по мск"),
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
            ["вторник 18:00 по мск", "четверг 19:00 по мск"],
        )
        self.assertEqual(plan.context["client_timezone"], "Europe/Moscow")
        self.assertEqual(plan.context["listing_timezone"], "Europe/Moscow")
        self.assertEqual(plan.context["conversation_state"]["client_goal"], "поступление в примерную страну")
        rules = "\n".join(plan.business_rules)
        self.assertIn("987 ₽", rules)
        self.assertIn("единица измерения не подтверждена", rules)
        self.assertIn("Длительность пробного не подтверждена", rules)
        self.assertIn("не перечисляй конкретные слоты", rules)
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
                available_slots=("вторник 18:00 по мск",),
                stage="scheduling",
            ),
        )
        request = build_humanizer_request(listing, conversation, plan)
        self.assertIs(request.ask_question_override, True)
        self.assertEqual(request.context["sales_decision"], plan.context["sales_decision"])
        self.assertIsNone(request.context["availability"])
        self.assertEqual(request.context["conversation_state"]["available_slots"], [])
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
        self.assertIn("не перечисляй конкретные слоты", rendered)

    def test_invalid_format_generation_fails_closed_without_a_static_reply(self):
        listing = replace(
            self.listing(),
            facts={
                "lesson_format_answer": (
                    "Занятия проходят онлайн: работаем по учебникам и презентациям, "
                    "много практикуем разговор"
                ),
            },
        )

        class InvalidResult:
            valid = False

            def __str__(self):
                return ""

        class InvalidFramework:
            def __init__(self, **kwargs):
                pass

            def generate(self, _request):
                return InvalidResult()

        with patch("humanizer_framework.CommunicationFramework", InvalidFramework):
            with self.assertRaisesRegex(ValueError, "invalid chat reply"):
                generate_chat_reply(
                    listing, [("user", "Как проходят занятия?")], provider=object(),
                )

    def test_invalid_group_price_generation_does_not_send_a_static_rate_template(self):
        listing = replace(
            self.listing(),
            offer=replace(
                self.listing().offer,
                price_rub=2000,
                price_unit="час",
                pair_price_rub=1500,
                pair_price_unit="час",
                trial_free=True,
            ),
        )

        class InvalidResult:
            valid = False

            def __str__(self):
                return ""

        class InvalidFramework:
            def __init__(self, **kwargs):
                pass

            def generate(self, _request):
                return InvalidResult()

        with patch("humanizer_framework.CommunicationFramework", InvalidFramework):
            with self.assertRaisesRegex(ValueError, "invalid chat reply"):
                generate_chat_reply(
                    listing,
                    [("user", "Сколько стоит курс в группе, одиночный с нуля до B1?")],
                    provider=object(),
                )

    def test_invalid_timezone_and_group_price_generation_fails_closed(self):
        listing = replace(
            self.listing(),
            facts={
                "location_timezone_answer": (
                    "Я живу в Словакии, пробные предлагаю по московскому времени, "
                    "а точный город уточню отдельно"
                ),
            },
            offer=replace(
                self.listing().offer,
                price_rub=2000,
                price_unit="час",
                pair_price_rub=1500,
                pair_price_unit="час",
            ),
        )

        class InvalidResult:
            valid = False

            def __str__(self):
                return ""

        class InvalidFramework:
            def __init__(self, **kwargs):
                pass

            def generate(self, _request):
                return InvalidResult()

        history = [
            ("user", "Сколько будет стоить курс в группе, одиночный с нуля до B1?"),
            ("user", "И вы из какого города, какой часовой пояс?"),
        ]
        with patch("humanizer_framework.CommunicationFramework", InvalidFramework):
            with self.assertRaisesRegex(ValueError, "invalid chat reply"):
                generate_chat_reply(listing, history, provider=object())

    def test_timezone_question_uses_only_configured_location_facts(self):
        listing = replace(
            self.listing(),
            facts={
                "location_timezone_answer": (
                    "Я живу в Словакии, пробные предлагаю по московскому времени, "
                    "а точный город уточню отдельно"
                ),
            },
        )
        class Result(str):
            valid = True

        class FakeFramework:
            def __init__(self, **_kwargs):
                pass

            def generate(self, _request):
                return Result(
                    "Здравствуйте! Я живу в Словакии, пробные предлагаю по московскому "
                    "времени, точный город уточню отдельно. Подойдёт?"
                )

        with patch("humanizer_framework.CommunicationFramework", FakeFramework):
            result = generate_chat_reply(
                listing, [("user", "И вы из какого города, какой часовой пояс?")],
                provider=object(),
            )
        self.assertIn("живу в Словакии", result)
        self.assertIn("московскому времени", result)
        self.assertIn("точный город уточню отдельно", result)
        self.assertNotIn("2 000", result)
        self.assertEqual(result.count("?"), 1)

    def test_scheduling_reply_has_one_next_step_without_telegram_request(self):
        listing = self.listing(language="sk")
        plan = SalesEngine().plan_reply(
            listing, SalesRuntimeContext(stage="scheduling"),
            latest_message="Ktoré dni a časy vám vyhovujú?",
        )
        rules = "\n".join(plan.business_rules)
        self.assertIn("только один следующий шаг", rules)
        self.assertIn("Не проси контакт", rules)
        self.assertNotIn("попроси контакт клиента", rules)

    def test_unknown_goal_reply_asks_only_goal_before_telegram(self):
        request = build_chat_reply_request(
            self.listing(language="sk"),
            [("user", "Dobrý deň, zaujíma ma slovenčina.")],
            SalesRuntimeContext(stage="new"),
        )
        rules = "\n".join(request.business_rules)
        self.assertIn("один короткий вопрос о цели", rules)
        self.assertIn("контакт пока не проси", rules)
        self.assertNotIn("Попроси клиента прислать свой username", rules)
        self.assertIn("не запрашивай внешний контакт до ответа клиента", rules)
        self.assertIs(request.ask_question_override, True)

    def test_goal_response_proposes_trial_before_asking_for_contact(self):
        plan = SalesEngine().plan_reply(
            self.listing(), SalesRuntimeContext(),
            latest_message="Хочу учить словацкий для работы.",
            conversation=[("user", "Здравствуйте"),
                          ("assistant", "Для чего хотите изучать язык?"),
                          ("user", "Хочу учить словацкий для работы.")],
        )
        rules = "\n".join(plan.business_rules)
        self.assertEqual(plan.action, "offer_trial")
        self.assertIn("Не проси внешний контакт", rules)
        self.assertNotIn("Задай вопрос о цели", rules)

    def test_goal_acknowledgement_does_not_echo_and_offers_next_day_trial(self):
        now = datetime(2026, 12, 6, 10, 0, tzinfo=ZoneInfo("Europe/Moscow"))
        plan = SalesEngine().plan_reply(
            self.listing(trial_schedule=self.trial_schedule()),
            SalesRuntimeContext(),
            latest_message="Понял, тогда будем готовиться к словацкому для учебы",
            conversation=[("user", "Понял, тогда будем готовиться к словацкому для учебы")],
            now=now,
        )
        self.assertEqual(plan.action, "offer_trial")
        self.assertEqual(
            plan.context["trial_proposal"]["label"],
            "завтра, 7 декабря в 16:00 по мск",
        )
        self.assertEqual(
            plan.context["availability"]["proposed_slots"],
            ["завтра, 7 декабря в 16:00 по мск"],
        )
        request = build_humanizer_request(
            self.listing(trial_schedule=self.trial_schedule()),
            [("user", "Понял, тогда будем готовиться к словацкому для учебы")],
            plan,
        )
        response = (
            "Здравствуйте! Вам удобно провести бесплатное индивидуальное пробное "
            "завтра? Если да, давайте выберем время в Telegram"
        )
        from humanizer_framework.grounding import validate_grounding
        from avito_worker.humanizer import _validate_action_copy
        issues = validate_grounding(response, request)
        self.assertNotIn("unverified_availability", [issue.code for issue in issues])
        _validate_action_copy(response, request)
        rules = "\n".join(plan.business_rules)
        self.assertIn("Не копируй, не цитируй и не пересказывай формулировку", rules)
        self.assertIn("коротко и доброжелательно", rules)
        self.assertIn("бесплатное индивидуальное пробное завтра", rules)
        self.assertNotIn("7 декабря в 16:00", rules)
        self.assertIn("предложи списаться в Telegram", rules)

    def test_deferred_client_is_not_asked_to_choose_time_or_wait_for_availability_check(self):
        listing = self.listing(trial_schedule=self.trial_schedule())
        conversation = [
            ("user", "Хочу заниматься словацким для поступления."),
            ("assistant", "Пробное бесплатное, обычное занятие 1234 ₽ за час."),
            ("user", "Можно я до завтра подумаю и напишу по поводу пробного?"),
        ]
        plan = SalesEngine().plan_reply(
            listing, SalesRuntimeContext(), latest_message=conversation[-1][1],
            conversation=conversation,
        )
        rules = "\n".join(plan.business_rules)
        self.assertEqual(plan.action, "continue_after_quote")
        self.assertEqual(plan.context["sales_decision"]["buyer_intent"], "deferred")
        self.assertIn("Не спрашивай сейчас удобное время", rules)
        self.assertIn("выбрать удобное время в Telegram", rules)

        class Result(str):
            valid = True

        class FakeFramework:
            def __init__(self, **_kwargs):
                pass

            def generate(self, _request):
                return Result(
                    "Здравствуйте! Когда будете готовы, выберем удобное время "
                    "в Telegram"
                )

        with patch("humanizer_framework.CommunicationFramework", FakeFramework):
            reply = generate_chat_reply(listing, conversation, provider=None)
        self.assertIn("Когда будете готовы", reply)
        self.assertIn("удобное время в Телеграм", reply)
        self.assertNotIn("проверю", reply.casefold())
        self.assertNotIn("какое время", reply.casefold())

    def test_short_price_followup_asks_about_tomorrow_and_moves_scheduling_to_telegram(self):
        offer = replace(
            self.listing().offer,
            price_rub=1234,
            price_unit="час",
            pair_price_rub=987,
            pair_price_unit="час",
            trial_available=True,
            trial_free=True,
        )
        listing = self.listing(
            follow_up_enabled=True,
            trial_schedule=self.trial_schedule(),
            offer=offer,
            pair_price_followup_template=(
                "Здравствуйте, в паре занятие стоит {pair_price_rub} ₽ за "
                "{pair_price_unit}; пробное бесплатное, можем поставить его "
                "{trial_slot}. Вам удобно?"
            ),
        )
        class Result(str):
            valid = True

        class FakeFramework:
            def __init__(self, **_kwargs):
                pass

            def generate(self, request):
                rules = "\n".join(request.business_rules)
                self.rules = rules
                return Result(
                    "Вам удобно провести бесплатное индивидуальное "
                    "пробное завтра? Если да, пришлите свой Telegram username, "
                    "и там выберем время."
                )

        with patch("humanizer_framework.CommunicationFramework", FakeFramework):
            body = generate_followup(
                listing,
                [("user", "Сколько стоит занятие?"),
                 ("assistant", "Индивидуально 1234 ₽ за час.")],
                provider=None,
            )
        self.assertFalse(body.startswith("Здравствуйте"))
        self.assertIn("индивидуальное пробное завтра", body)
        self.assertIn("Телеграм", body)
        self.assertNotRegex(body, r"\b\d{1,2}:\d{2}\b")
        self.assertNotIn(";", body)
        self.assertFalse(body.endswith("."))

    def test_time_question_routes_exact_scheduling_to_telegram(self):
        listing = self.listing(trial_schedule=self.trial_schedule())
        plan = SalesEngine().plan_reply(
            listing, SalesRuntimeContext(preferred_time="17:00"),
            latest_message="Когда можно провести пробное?",
            conversation=[("user", "Когда можно провести пробное?")],
        )
        rules = "\n".join(plan.business_rules)
        self.assertNotIn("trial_proposal", rules)
        self.assertIn("предложи перейти в Telegram", rules)
        self.assertNotIn(":00", rules)
        request = build_humanizer_request(
            listing, [("user", "Когда можно провести пробное?")], plan,
        )
        self.assertIsNone(request.context["conversation_state"]["preferred_time"])

    def test_scheduling_followup_routes_to_telegram_without_slot(self):
        listing = self.listing(follow_up_enabled=True, trial_schedule=self.trial_schedule())
        plan = SalesEngine().plan_followup(
            listing, SalesRuntimeContext(),
            [("user", "Можно завтра в 17:00?"),
             ("assistant", "Давайте уточним расписание")],
        )
        rules = "\n".join(plan.business_rules)
        self.assertTrue(plan.allowed)
        self.assertEqual(plan.context["sales_decision"]["buyer_intent"], "scheduling_question")
        self.assertIsNone(plan.context["trial_proposal"])
        self.assertIn("выбрать время в Telegram", rules)
        self.assertNotIn("17:00", rules)

    def test_invalid_trial_invitation_fails_closed_without_static_copy(self):
        now = datetime(2026, 12, 6, 10, 0, tzinfo=ZoneInfo("Europe/Moscow"))
        template = (
            "Здравствуйте, давайте попробуем поставить {trial_wording} "
            "{trial_slot}. Вам удобно?"
        )
        listing = self.listing(
            trial_schedule=self.trial_schedule(),
            trial_invitation_template=template,
        )
        conversation = [("user", "Хочу учить словацкий для учёбы")]
        plan = SalesEngine().plan_reply(
            listing, SalesRuntimeContext(), latest_message=conversation[-1][1],
            conversation=conversation, now=now,
        )
        request = build_humanizer_request(listing, conversation, plan)

        class InvalidResult:
            valid = True

            def __str__(self):
                return "Здравствуйте! Давайте начнем; это второе предложение. И это третье."

        class InvalidFramework:
            calls = 0

            def __init__(self, **kwargs):
                pass

            def generate(self, _request):
                self.calls += 1
                return InvalidResult()

        framework = InvalidFramework()
        with (
            patch("avito_worker.humanizer.build_chat_reply_request", return_value=request),
            patch("humanizer_framework.CommunicationFramework", return_value=framework),
        ):
            with self.assertRaises(OperationBlocked):
                generate_chat_reply(listing, conversation, provider=object())
        self.assertEqual(framework.calls, 2)

    def test_trial_confirmation_price_approval_then_contact_is_required(self):
        listing = self.listing(
            trial_schedule=self.trial_schedule(),
            offer=replace(
                self.listing().offer,
                share_on_request_channel="Telegram",
                share_on_request_handle="@tripplt",
            ),
        )
        now = datetime.now(ZoneInfo("Europe/Moscow"))
        history = [("user", "Хочу учить словацкий для учёбы")]
        offer = SalesEngine().plan_reply(
            listing, SalesRuntimeContext(), latest_message=history[-1][1],
            conversation=history, now=now,
        )
        self.assertEqual(offer.action, "offer_trial")
        trial_slot = offer.context["trial_proposal"]["label"]

        proposed = f"Могу предложить бесплатное пробное {trial_slot}. Подойдёт?"
        after_slot_confirmation = [
            *history, ("assistant", proposed), ("user", "Да, подходит"),
        ]
        price_request = SalesEngine().plan_reply(
            listing, SalesRuntimeContext(), latest_message="Да, подходит",
            conversation=after_slot_confirmation, now=now,
        )
        self.assertEqual(price_request.action, "confirm_trial_price")
        rules = "\n".join(price_request.business_rules)
        self.assertIn("пробное бесплатное", rules)
        self.assertIn("попроси явно подтвердить, подходит ли цена", rules)
        self.assertIn("Не проси телефон или Telegram до согласия клиента с ценой", rules)
        self.assertIn("Сейчас не запрашивай внешний контакт", rules)

        price_quote = "Пробное бесплатное, дальше 1 234 ₽. Такая цена подходит?"
        after_price_confirmation = [
            *after_slot_confirmation, ("assistant", price_quote), ("user", "Да, подходит"),
        ]
        contact_request = SalesEngine().plan_reply(
            listing, SalesRuntimeContext(), latest_message="Да, подходит",
            conversation=after_price_confirmation, now=now,
        )
        self.assertEqual(contact_request.action, "request_external_contact")
        contact_rules = "\n".join(contact_request.business_rules)
        self.assertIn("номер телефона или Telegram username", contact_rules)
        self.assertIn("@tripplt", contact_rules)
        class Result(str):
            valid = True

        class FakeFramework:
            def __init__(self, **_kwargs):
                pass

            def generate(self, _request):
                return Result(
                    "Здравствуйте! Напишите свой Telegram username или телефон, "
                    "либо найдите меня в Telegram: @tripplt. Как удобнее?"
                )

        with patch("humanizer_framework.CommunicationFramework", FakeFramework):
            contact_message = generate_chat_reply(
                listing, after_price_confirmation, provider=None,
            )
        self.assertIn("@tripplt", contact_message)

    def test_trial_proposal_respects_client_preferred_start_time(self):
        listing = self.listing(trial_schedule=self.trial_schedule())
        now = datetime(2026, 12, 7, 10, 0, tzinfo=ZoneInfo("Europe/Moscow"))
        plan = SalesEngine().plan_reply(
            listing,
            SalesRuntimeContext(),
            latest_message="Удобно в 17:30 по мск",
            conversation=[
                ("user", "Для поступления в университет нужен словацкий."),
                ("assistant", "Могу предложить пробное завтра."),
                ("user", "Удобно в 17:30 по мск"),
            ],
            now=now,
        )
        self.assertEqual(plan.context["conversation_state"]["preferred_time"], "17:30")
        self.assertEqual(
            plan.context["trial_proposal"]["label"],
            "завтра, 8 декабря в 18:00 по мск",
        )

        after_plan = SalesEngine().plan_reply(
            listing,
            SalesRuntimeContext(),
            latest_message="Дочь очно учится до 17ч.",
            conversation=[
                ("user", "Для поступления в университет нужен словацкий."),
                ("assistant", "Могу предложить пробное завтра."),
                ("user", "Дочь очно учится до 17ч."),
            ],
            now=now,
        )
        self.assertEqual(after_plan.context["conversation_state"]["preferred_time"], "17:01")
        self.assertEqual(
            after_plan.context["trial_proposal"]["label"],
            "завтра, 8 декабря в 18:00 по мск",
        )
    def test_trial_proposal_uses_weekend_window_and_only_tomorrow(self):
        listing = self.listing(trial_schedule=self.trial_schedule())
        now = datetime(2026, 12, 4, 10, 0, tzinfo=ZoneInfo("Europe/Moscow"))
        plan = SalesEngine().plan_reply(
            listing, SalesRuntimeContext(), latest_message="Хочу учить словацкий для работы",
            conversation=[("user", "Хочу учить словацкий для работы")], now=now,
        )
        self.assertEqual(
            plan.context["trial_proposal"]["label"],
            "завтра, 5 декабря в 14:00 по мск",
        )
        rules = "\n".join(plan.business_rules)
        self.assertNotIn("5 декабря в 14:00", rules)
        request = build_humanizer_request(
            listing, [("user", "Хочу учить словацкий для работы")], plan,
        )
        self.assertIsNone(request.context["trial_proposal"])
        self.assertIn("бесплатное индивидуальное пробное завтра", "\n".join(request.business_rules))

    def test_teacher_telegram_is_shared_only_when_client_asks(self):
        listing = self.listing(offer=replace(
            self.listing().offer,
            share_on_request_channel="Telegram",
            share_on_request_handle="@tripplt",
        ))
        plan = SalesEngine().plan_reply(
            listing, SalesRuntimeContext(), latest_message="Какой у вас Telegram?",
            conversation=[("user", "Какой у вас Telegram?")],
        )
        self.assertEqual(plan.action, "share_teacher_contact")
        rules = "\n".join(plan.business_rules)
        self.assertIn("@tripplt", rules)
        self.assertEqual(plan.context["offer"]["share_on_request_handle"], "@tripplt")

    def test_first_seller_reply_starts_with_a_short_greeting(self):
        listing = self.listing()
        engine = SalesEngine()
        first = engine.plan_reply(
            listing, SalesRuntimeContext(), latest_message="Сколько стоит?",
            conversation=[("user", "Сколько стоит?")],
        )
        self.assertIn("Начни ответ с короткого приветствия на русском языке.",
                      "\n".join(first.business_rules))
        later = engine.plan_reply(
            listing, SalesRuntimeContext(), latest_message="Сколько стоит?",
            conversation=[("user", "Здравствуйте"), ("assistant", "Здравствуйте!"),
                          ("user", "Сколько стоит?")],
        )
        self.assertNotIn("Начни ответ с короткого приветствия на русском языке.",
                         "\n".join(later.business_rules))

    def test_first_reply_without_greeting_gets_one_retry_then_fails_closed(self):
        from types import SimpleNamespace
        from avito_worker.humanizer import _validate_russian_or_retry

        class Result:
            valid = True

            def __init__(self, value):
                self.value = value

            def __str__(self):
                return self.value

        class Framework:
            def __init__(self, reply):
                self.reply = reply
                self.calls = 0

            def generate(self, _request):
                self.calls += 1
                return Result(self.reply)

        request = SimpleNamespace(business_rules=[])
        framework = Framework("Здравствуйте! Конечно, подскажу.")
        repaired = _validate_russian_or_retry(
            framework, request, "Конечно, подскажу.",
            kind="reply", require_greeting=True,
        )
        self.assertTrue(repaired.startswith("Здравствуйте!"))
        self.assertEqual(framework.calls, 1)

        framework = Framework("Конечно, подскажу.")
        with self.assertRaisesRegex(ValueError, "Russian greeting"):
            _validate_russian_or_retry(
                framework, request, "Конечно, подскажу.", kind="reply",
                require_greeting=True,
            )
        self.assertEqual(framework.calls, 1)

    def test_receiving_telegram_contact_gets_a_thank_you_and_move_to_telegram(self):
        plan = SalesEngine().plan_reply(
            self.listing(), SalesRuntimeContext(), latest_message="Мой Telegram @client_name",
            conversation=[("user", "Мой Telegram @client_name")],
        )
        rules = "\n".join(plan.business_rules)
        self.assertEqual(plan.action, "acknowledge_received_contact")
        self.assertIn("подтверди, что получил его", rules)
        self.assertIn("не утверждай", rules)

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
        self.assertIs(request.ask_question_override, False)
        rules = "\n".join(request.business_rules)
        self.assertIn("На прямой вопрос сразу назови индивидуальную цену", rules)
        self.assertIn("1234 ₽", rules)
        self.assertIn("вопрос, удобно ли клиенту провести его завтра", rules)
        self.assertNotIn("проверить, можно ли провести его завтра", rules)
        self.assertIn("Сейчас не запрашивай внешний контакт", rules)
        self.assertNotIn("Не называй числовую цену в этом ответе в Avito", rules)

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

    def test_planned_admission_in_russian_history_prevents_reasking_goal(self):
        conversation = [
            ("user", "Дочь планирует поступать в Словакии на медицинский факультет. "
                     "В 2028 году решили начать изучать язык чуть раньше."),
            ("assistant", "Цель понятна, помогу с языком под эту задачу."),
            ("user", "@example_user"),
            ("user", "Зовут Юля"),
            ("user", "Я живу в Петропавловске. Разница с Москвой +8 часов."),
        ]
        request = build_chat_reply_request(
            self.listing(), conversation, SalesRuntimeContext(stage="unknown"),
        )
        state = request.context["conversation_state"]
        self.assertEqual(
            state["client_goal"], "stated in verified conversation history",
        )
        self.assertEqual(request.context["sales_decision"]["action"], "offer_trial")
        rules = "\n".join(request.business_rules)
        self.assertNotIn("один короткий вопрос о цели", rules)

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
        self.assertIn("Не откладывай ответ до передачи контакта", rules)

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

    def test_russian_price_not_suitable_is_handled_with_pair_and_short_format_options(self):
        listing = self.listing(
            offer=Offer(
                price_rub=2000,
                price_unit="час",
                pair_price_rub=1500,
                pair_price_unit="час",
            ),
        )
        plan = SalesEngine().plan_reply(
            listing,
            SalesRuntimeContext(),
            latest_message="Спасибо, но стоимость занятий, к сожалению, не подходит",
            conversation=[
                ("user", "Сколько стоит индивидуальное занятие?"),
                ("assistant", "Индивидуальное занятие стоит 2 000 ₽ за час."),
                ("assistant", "Вам удобно провести пробное завтра?"),
                ("assistant", "Давайте проведем пробное?"),
                ("user", "Спасибо, но стоимость занятий, к сожалению, не подходит"),
            ],
        )
        self.assertTrue(plan.allowed)
        self.assertEqual(plan.action, "handle_price_objection")
        self.assertEqual(plan.context["offer"]["pair_price_rub"], 1500)
        rules = "\n".join(plan.business_rules)
        self.assertIn("1500 ₽ за час", rules)
        self.assertIn("короткие занятия по 30 минут", rules)
        self.assertIn("Не называй цену за 30 минут", rules)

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
        self.assertIn("не содержит свободных окон", "\n".join(plan.business_rules))

    def test_configured_next_day_window_is_offered_when_client_asks_to_book(self):
        plan = SalesEngine().plan_reply(
            self.listing(next_day_availability="14:00-19:00 Europe/Moscow"),
            SalesRuntimeContext(stage="scheduling"),
        )
        rules = "\n".join(plan.business_rules)
        self.assertIn("Для записи на завтра доступность подтверждена", rules)
        self.assertIn("Не называй клиенту точное время или диапазон", rules)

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

    def test_followup_is_suppressed_after_client_shares_contact(self):
        listing = self.listing(follow_up_enabled=True)
        for contact in ("Мой Telegram: @client_name", "Мой номер: +7 999 123-45-67"):
            plan = SalesEngine().plan_followup(
                listing,
                SalesRuntimeContext(),
                [("user", "Хочу заниматься"), ("assistant", "Напишите, пожалуйста."),
                 ("user", contact), ("assistant", "Спасибо, напишу вам там.")],
            )
            self.assertFalse(plan.allowed)
            self.assertEqual(plan.block_reason, "client_contact_received")

        plan = SalesEngine().plan_followup(
            listing,
            SalesRuntimeContext(client_contact_received=True),
            [("user", "Хочу заниматься"), ("assistant", "Продолжим?")],
        )
        self.assertFalse(plan.allowed)
        self.assertEqual(plan.block_reason, "client_contact_received")

    def test_followup_is_suppressed_when_history_contains_prior_seller_double_send(self):
        plan = SalesEngine().plan_followup(
            self.listing(follow_up_enabled=True),
            SalesRuntimeContext(),
            [("user", "Сколько стоит?"),
             ("assistant", "Занятие стоит 1234 ₽."),
             ("assistant", "Напоминаю о нашем разговоре."),
             ("user", "Спасибо, подумаю."),
             ("assistant", "Хорошо, буду ждать."),
             ("assistant", "Продолжим, когда будет удобно.")],
        )
        self.assertFalse(plan.allowed)
        self.assertEqual(plan.block_reason, "followup_already_attempted")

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
                available_slots=("суббота 11:00 по мск",),
                stage="discovery",
            ),
            conversation,
        )
        self.assertTrue(plan.allowed)
        self.assertEqual(plan.action, "one_soft_followup")
        self.assertEqual(plan.message_type, "follow_up")
        self.assertEqual(plan.context["conversation_state"]["available_slots"], ["суббота 11:00 по мск"])
        self.assertEqual(plan.objective, "one_soft_followup")
        rules = "\n".join(plan.business_rules)
        self.assertIn("Общая стратегия продаж из приватной конфигурации", rules)
        self.assertIn("Не проси выбирать точное время в Авито", rules)
        self.assertNotIn("Проверенные свободные окна", rules)

    def test_price_reply_includes_pair_price_but_followup_stays_sales_focused(self):
        listing = self.listing(
            follow_up_enabled=True,
            offer=Offer(
                price_rub=2000,
                price_unit="час",
                price_policy="on_request",
                pair_price_rub=1500,
                pair_price_unit="час",
            ),
            pair_price_followup_template=(
                "Могу предложить занятия в паре по {pair_price_rub} ₽ за "
                "{pair_price_unit} — так выгоднее. Рассмотреть такой вариант?"
            ),
        )
        engine = SalesEngine()
        question = "Сколько стоит индивидуальное занятие?"
        direct_request = build_chat_reply_request(
            listing, [("user", question)], SalesRuntimeContext(),
        )
        self.assertEqual(direct_request.context["offer"]["price_rub"], 2000)
        self.assertEqual(direct_request.context["offer"]["pair_price_rub"], 1500)
        self.assertIn("2000 ₽ за час", "\n".join(direct_request.business_rules))

        price_followup = engine.plan_followup(
            listing, SalesRuntimeContext(),
            [
                ("user", question),
                ("assistant", "Индивидуальные занятия стоят 2 000 ₽ за час."),
            ],
        )
        self.assertIn("pair_price_rub", price_followup.context["offer"])
        self.assertNotIn("не ответил на индивидуальную цену", "\n".join(price_followup.business_rules))
        self.assertIn("не напоминай об игнорировании", "\n".join(price_followup.business_rules))
        self.assertIn("вариант обычных занятий в паре", "\n".join(price_followup.business_rules))

        unrelated_followup = engine.plan_followup(
            listing, SalesRuntimeContext(),
            [("user", "Хотим заниматься вечером."), ("assistant", "Хорошо, уточню время.")],
        )
        self.assertNotIn("pair_price_rub", unrelated_followup.context["offer"])

        unanswered_without_quote = engine.plan_followup(
            listing, SalesRuntimeContext(),
            [("user", question), ("assistant", "Уточню и вернусь с ответом.")],
        )
        self.assertEqual(unanswered_without_quote.context["offer"]["pair_price_rub"], 1500)

    def test_short_price_delay_requires_exact_configured_amount(self):
        listing = self.listing(offer=Offer(price_rub=500, price_unit="занятие"))
        engine = SalesEngine()
        self.assertTrue(engine.is_price_answer_waiting_for_reply(
            listing, SalesRuntimeContext(),
            [("user", "Сколько стоит?"), ("assistant", "Стоимость — 500 ₽ за занятие.")],
        ))
        self.assertFalse(engine.is_price_answer_waiting_for_reply(
            listing, SalesRuntimeContext(),
            [("user", "Сколько стоит?"), ("assistant", "Другой тариф — 1 500 ₽.")],
        ))
        self.assertFalse(engine.is_price_answer_waiting_for_reply(
            listing, SalesRuntimeContext(),
            [("user", "Хочу заниматься вечером."), ("assistant", "500 ₽ за занятие.")],
        ))

    def test_synthetic_chat_pipeline_uses_mock_provider_and_never_sends(self):
        fixture = Path(__file__).parent / "fixtures" / "chat-reply-synthetic.json"
        result = run_chat_synthetic(fixture)
        self.assertEqual(result["status"], "ok")
        self.assertEqual(result["mode"], "synthetic")
        self.assertEqual(result["provider"], "mock")
        self.assertEqual(
            result["text"],
            "Здравствуйте! Да, пробное занятие бесплатное",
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
