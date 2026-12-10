"""Thin adapter from Avito Ops sales plans to Humanizer Framework.

Business decisions and conversation state live in sales_engine.py. This module
only validates the message envelope, maps project objects to framework models,
and invokes the configured text generator.
"""
from __future__ import annotations

import json
import os
import re
import tempfile
from pathlib import Path
from typing import Any


def run_fixture_dry_run(path: str | Path) -> dict[str, Any]:
    """Generate from a generic synthetic fixture using a local MockProvider only."""
    os.environ["HUMANIZER_TELEMETRY"] = "0"
    from humanizer_framework import (
        CommunicationFramework,
        CommunicationRequest,
        Message,
        MockProvider,
    )

    payload = json.loads(Path(path).read_text(encoding="utf-8"))
    if not isinstance(payload, dict) or set(payload) != {"conversation", "mock_output"}:
        raise ValueError("Humanizer fixture must contain only conversation and mock_output")
    conversation = payload["conversation"]
    mock_output = payload["mock_output"]
    if (
        not isinstance(conversation, list)
        or not conversation
        or not isinstance(mock_output, str)
        or not mock_output.strip()
    ):
        raise ValueError("Humanizer fixture has invalid synthetic conversation data")
    messages = []
    for item in conversation:
        if (
            not isinstance(item, dict)
            or set(item) != {"role", "content"}
            or item["role"] not in {"user", "assistant"}
            or not isinstance(item["content"], str)
            or not item["content"].strip()
        ):
            raise ValueError("Humanizer fixture contains an invalid message")
        messages.append(Message(role=item["role"], content=item["content"]))

    request = CommunicationRequest(
        channel="avito",
        domain="marketplace",
        message_type="chat_reply",
        language="ru",
        profile="synthetic-dry-run",
        conversation=messages,
        business_rules=[
            "Это синтетический dry-run. Не утверждай факты о реальных услугах.",
            "Не добавляй контакты, цены, расписание или обещания.",
        ],
    )
    provider = MockProvider(mock_output)
    result = CommunicationFramework(
        provider=provider,
        provider_attempts=1,
        retry_delay_seconds=0,
    ).generate(request)
    return {
        "status": "ok" if result.valid else "rejected",
        "mode": "dry-run",
        "provider": provider.name,
        "provider_calls": len(provider.calls),
        "text_chars": len(result),
        "rewritten": result.rewritten,
        "issue_codes": [issue.code for issue in result.issues],
        "sent": False,
    }


def _verified_conversation(conversation):
    """Convert verified application messages; system events never reach the model."""
    if not isinstance(conversation, (list, tuple)) or not conversation:
        raise ValueError("verified conversation history required")
    result = []
    for item in conversation:
        if not isinstance(item, (list, tuple)) or len(item) != 2:
            raise ValueError("invalid conversation event")
        role, text = item
        if (
            role not in {"user", "assistant", "system"}
            or not isinstance(text, str)
            or not text.strip()
        ):
            raise ValueError("unverified conversation event")
        if role != "system":
            result.append((role, text))
    if not result:
        raise ValueError("verified customer conversation required")
    return result


_RUSSIAN_GREETING = re.compile(
    r"^\s*(?:здравствуйте|добрый\s+день|доброе\s+утро|добрый\s+вечер|привет(?:ствую)?)"
    r"(?:\b|[!,.…:;—-])",
    re.IGNORECASE,
)
_FOLLOWUP_GREETING = re.compile(
    r"^\s*(?:здравствуйте|добрый\s+день|доброе\s+утро|добрый\s+вечер|привет(?:ствую)?)"
    r"(?:\b|[!,.…:;—-])",
    re.IGNORECASE,
)


def _validate_no_long_echo(body: str, request) -> None:
    """Reject copied five-word phrases from the latest client turn."""
    conversation = getattr(request, "conversation", ())
    if not conversation:
        return
    last_message = conversation[-1]
    source = getattr(last_message, "content", "")
    if not isinstance(source, str):
        return
    def words(text: str) -> list[str]:
        return re.findall(r"[a-zа-яё0-9]+", text.casefold())

    source_words, output_words = words(source), words(body)
    if len(source_words) < 5:
        return
    output_grams = {
        tuple(output_words[index:index + 5])
        for index in range(max(0, len(output_words) - 4))
    }
    if any(tuple(source_words[index:index + 5]) in output_grams
           for index in range(len(source_words) - 4)):
        from .guards import OperationBlocked
        raise OperationBlocked("Generated reply echoes the client's wording")


def _validate_action_copy(body: str, request) -> None:
    from .autonomous_sender import _USERNAME_OR_TELEGRAM_LINK
    from .guards import OperationBlocked

    context = getattr(request, "context", {}) or {}
    decision = context.get("sales_decision", {})
    action = decision.get("action")
    if action == "offer_trial":
        proposal = context.get("trial_proposal")
        if proposal:
            if proposal.get("label", "").casefold() not in body.casefold():
                raise OperationBlocked("Generated trial reply omitted the selected Moscow slot")
            if not re.search(r"пробн\w*", body, re.I) or body.count("?") != 1:
                raise OperationBlocked("Generated trial reply must mention the trial and ask for confirmation")
            if request.context.get("offer", {}).get("trial_free") is True and not re.search(
                r"бесплатн\w*", body, re.I
            ):
                raise OperationBlocked("Generated trial reply omitted that the trial is free")
    elif action == "confirm_trial_price":
        offer = context.get("offer", {})
        amount = offer.get("price_rub")
        numbers = {
            re.sub(r"\D", "", token)
            for token in re.findall(r"\d(?:[\d\s.,\u00a0\u202f]*\d)?", body)
        }
        if (
            amount is None or str(amount) not in numbers
            or not re.search(r"бесплатн\w*", body, re.I)
            or body.count("?") != 1
        ):
            raise OperationBlocked("Generated reply must state the free trial, approved price, and ask for approval")
        unit = str(offer.get("price_unit") or "").casefold()
        if unit in {"час", "за час", "hour", "per hour"} and not re.search(
            r"(?:в|за)\s+час|/\s*час", body, re.I
        ):
            raise OperationBlocked("Generated reply omitted the approved hourly price unit")
    elif action == "request_external_contact":
        state = context.get("conversation_state", {})
        approved_handle = context.get("offer", {}).get("share_on_request_handle")
        if not state.get("confirmed_trial_slot") or state.get("price_state") != "accepted":
            raise OperationBlocked("Contact request is premature before trial and price confirmation")
        if (
            not re.search(r"(?:telegram|телеграм|тг|username|юзернейм|телефон|номер)", body, re.I)
            or body.count("?") != 1
        ):
            raise OperationBlocked("Generated reply must directly ask for Telegram or a phone number")
        if approved_handle and approved_handle.casefold() not in body.casefold():
            raise OperationBlocked("Generated reply must offer the configured teacher contact")
    handles = _USERNAME_OR_TELEGRAM_LINK.findall(body)
    allowed = (
        context.get("offer", {}).get("share_on_request_handle")
        if action in {"share_teacher_contact", "request_external_contact"}
        else None
    )
    if handles and (not allowed or any(handle.casefold() != allowed.casefold() for handle in handles)):
        raise OperationBlocked("Generated reply copied or disclosed an unapproved username/link")


def _trial_invitation_fallback(request) -> str | None:
    """Render the persona-approved invite when generation cannot pass validation."""
    from .autonomous_sender import validate_generated_body
    from .guards import OperationBlocked

    context = getattr(request, "context", {}) or {}
    if context.get("sales_decision", {}).get("action") != "offer_trial":
        return None
    offer = context.get("offer", {})
    if offer.get("trial_available") is True:
        trial_format = "индивидуальное " if offer.get("trial_format") == "individual" else ""
        trial_free = "бесплатное " if offer.get("trial_free") is True else ""
        body = (
            "Здравствуйте! Вам удобно провести "
            f"{trial_free}{trial_format}пробное занятие завтра? Если да, пришлите свой Telegram "
            "username, и там выберем время"
        )
        body = _polish_message_end(body)
        validate_generated_body(body, kind="reply", language="ru")
        _validate_no_long_echo(body, request)
        _validate_action_copy(body, request)
        return body
    proposal = context.get("trial_proposal")
    template = context.get("trial_invitation_template")
    if not isinstance(proposal, dict) or not isinstance(template, str) or not template:
        return None
    template_offer = context.get("offer", {})
    wording = "бесплатное " if template_offer.get("trial_free") is True else ""
    if template_offer.get("trial_format") == "individual":
        wording += "индивидуальное "
    wording += "пробное занятие"
    body = template.format(
        trial_slot=proposal["label"],
        trial_wording=wording,
    )
    body = _polish_message_end(body)
    validate_generated_body(body, kind="reply", language="ru")
    _validate_no_long_echo(body, request)
    _validate_action_copy(body, request)
    if not _RUSSIAN_GREETING.match(body):
        raise OperationBlocked("Configured trial invitation must begin with a Russian greeting")
    return body


def _approved_sales_fallback(request) -> str | None:
    """Use short owner-approved copy for common FAQs after generation fails."""
    from .autonomous_sender import validate_generated_body
    from .guards import OperationBlocked

    context = getattr(request, "context", {}) or {}
    decision = context.get("sales_decision", {})
    action = decision.get("action")
    history = getattr(request, "conversation", ())
    latest = getattr(history[-1], "content", "") if history else ""
    facts = context.get("approved_facts", {})
    offer = context.get("offer", {})
    body = None
    if (
        action == "continue_after_quote"
        and decision.get("buyer_intent") == "deferred"
    ):
        body = (
            "Здравствуйте! Конечно, подумайте спокойно. Когда будете готовы, "
            "согласуем удобное время в Telegram"
        )
    elif action == "coordinate_time":
        body = "Здравствуйте! Давайте спишемся в Telegram и там выберем удобное время"
    messages = [
        (getattr(item, "role", None), getattr(item, "content", ""))
        for item in history
    ]
    last_assistant = max(
        (index for index, (role, _) in enumerate(messages) if role == "assistant"),
        default=-1,
    )
    pending_user_text = [
        text for role, text in messages[last_assistant + 1:] if role == "user"
    ]
    pending_price_question = any(
        re.search(r"цен\w*|сто\w*|сколько\s+будет\s+стоят", text, re.I)
        for text in pending_user_text
    )

    if action == "request_external_contact":
        handle = offer.get("share_on_request_handle")
        if isinstance(handle, str) and handle.strip():
            body = (
                "Можете оставить свой Telegram username или номер телефона, и я вам напишу. "
                f"Или напишите мне в Telegram: {handle.strip()} — какой вариант выберете?"
            )

    if action in {"answer_and_discover_goal", "clarify_need"} and re.search(
        r"(?:как|где)\s+(?:проход\w*|занима\w*)|формат\s+(?:заняти|урок)",
        latest, re.I,
    ):
        answer = facts.get("lesson_format_answer") if isinstance(facts, dict) else None
        if isinstance(answer, str) and answer.strip():
            answer = answer.strip().rstrip(".!?… ")
            answer = answer[0].lower() + answer[1:]
            body = (
                f"Здравствуйте, {answer}. "
                "Для чего вы хотите изучать словацкий?"
            )

    location_question = bool(re.search(
        r"город|часов\w*\s+пояс|временн\w*\s+пояс|часов\w*\s+зон", latest, re.I,
    ))
    if (
        action in {
            "answer_and_discover_goal", "clarify_need", "answer_price_question",
        }
        and location_question
        and isinstance(facts, dict)
    ):
        location_answer = facts.get("location_timezone_answer")
        price = offer.get("price_rub")
        price_unit = str(offer.get("price_unit") or "").strip()
        group_was_requested = any(
            re.search(r"групп|пар\w*|вдво|вместе|нескольк", text, re.I)
            for text in pending_user_text
        )
        pair_price = offer.get("pair_price_rub")
        pair_unit = str(offer.get("pair_price_unit") or "").strip()
        if isinstance(location_answer, str) and location_answer.strip():
            if not pending_price_question or type(price) is not int or price <= 0:
                body = (
                    f"Здравствуйте, {location_answer.strip().rstrip('.!?… ')}. "
                    "Подойдёт ориентир по московскому времени?"
                )
            else:
                def label(amount: int, unit: str) -> str:
                    formatted = f"{amount:,}".replace(",", " ")
                    suffix = unit if unit.startswith("за ") else f"за {unit}" if unit else ""
                    unit_text = f" {suffix}" if suffix else ""
                    return f"{formatted} ₽{unit_text}"

                rate = f"индивидуально — {label(price, price_unit)}"
                if group_was_requested and type(pair_price) is int and pair_price > 0:
                    rate += f", вдвоём — {label(pair_price, pair_unit)}"
                body = (
                    f"Здравствуйте, {rate}, для группы больше двух человек цену "
                    "уточню. "
                    f"{location_answer.strip().rstrip('.!?… ')}, сколько человек "
                    "планирует заниматься?"
                )

    if action == "answer_price_question" and re.search(
        r"групп|пар\w*|вдво|вместе|нескольк", latest, re.I,
    ):
        price = offer.get("price_rub")
        pair_price = offer.get("pair_price_rub")
        price_unit = str(offer.get("price_unit") or "").strip()
        pair_unit = str(offer.get("pair_price_unit") or "").strip()
        if type(price) is int and price > 0 and type(pair_price) is int and pair_price > 0:
            def label(amount: int, unit: str) -> str:
                formatted = f"{amount:,}".replace(",", " ")
                suffix = unit if unit.startswith("за ") else f"за {unit}" if unit else ""
                unit_text = f" {suffix}" if suffix else ""
                return f"{formatted} ₽{unit_text}"

            trial = (
                "Пробное бесплатное. "
                if offer.get("trial_free") is True else ""
            )
            body = (
                f"Здравствуйте, индивидуально — {label(price, price_unit)}, вдвоём — "
                f"{label(pair_price, pair_unit)}, тариф для группы больше двух "
                f"человек нужно уточнить. {trial}Сколько человек планирует заниматься?"
            )

    if body is None:
        return None
    body = _polish_message_end(body)
    validate_generated_body(body, kind="reply", language="ru")
    _validate_no_long_echo(body, request)
    _validate_action_copy(body, request)
    if action != "request_external_contact" and not _RUSSIAN_GREETING.match(body):
        raise OperationBlocked("Configured sales fallback must begin with a Russian greeting")
    return body


def _validate_russian_or_retry(
    framework, request, body: str, *, kind: str, require_greeting: bool = False,
) -> str:
    """Retry one invalid draft in Russian; invalid second drafts fail closed."""
    from .autonomous_sender import validate_generated_body
    from .guards import OperationBlocked

    body = _polish_message_end(body)
    try:
        validate_generated_body(body, kind=kind, language="ru")
        _validate_no_long_echo(body, request)
        _validate_action_copy(body, request)
        if require_greeting and not _RUSSIAN_GREETING.match(body):
            raise OperationBlocked("First reply must begin with a Russian greeting")
        return body
    except OperationBlocked:
        if require_greeting:
            request.business_rules.append(
                "Предыдущий вариант не прошёл проверку языка или приветствия. "
                "Перепиши его только на русском и начни с короткого приветствия. "
                "Словацкий — предмет занятий, а не язык общения. Сначала спроси цель; "
                "внешний контакт попроси только после ответа о цели."
            )
        else:
            request.business_rules.append(
                "Предыдущий вариант не прошёл проверку языка. Перепиши его только на "
                "русском языке. Словацкий — предмет занятий, а не язык общения. "
                "Не используй словацкие или чешские фразы и не отвечай на языке клиента."
            )
        request.business_rules.append(
            "Предыдущий вариант повторил слова клиента или нарушил текущий этап продажи. "
            "Перепиши кратко и естественно, не цитируй и не пересказывай клиента. "
            "Соблюдай строгую последовательность согласования слота, цены и контакта."
        )
        sentence_limit = 2 if kind == "followup" else 4
        request.business_rules.append(
            f"Предыдущий вариант нарушил формат. Новый ответ должен содержать не больше "
            f"{sentence_limit} коротких предложений и максимум один вопрос. Не ставь "
            "точку после сокращений как отдельное предложение и не превышай этот предел."
        )
    try:
        result = framework.generate(request)
    except Exception:
        fallback = _trial_invitation_fallback(request)
        if fallback is not None:
            return fallback
        raise
    if not result.valid or not str(result).strip():
        fallback = _trial_invitation_fallback(request)
        if fallback is not None:
            return fallback
        raise ValueError(f"Humanizer returned an invalid {kind} retry")
    body = _polish_message_end(str(result))
    validate_generated_body(body, kind=kind, language="ru")
    _validate_no_long_echo(body, request)
    _validate_action_copy(body, request)
    if require_greeting and not _RUSSIAN_GREETING.match(body):
        raise ValueError("Humanizer first reply did not begin with a Russian greeting")
    return body


def _polish_message_end(body: str) -> str:
    """Avoid a full stop at the end of short Avito messages."""
    return re.sub(r"[.\s]+$", "", body.strip())


def build_humanizer_request(listing, conversation, sales_plan):
    """Map a project-owned SalesPlan to a Humanizer CommunicationRequest."""
    from humanizer_framework import CommunicationRequest, Message, MessageType, VoiceProfile

    if not sales_plan.allowed:
        raise ValueError(f"sales engine blocked generation: {sales_plan.block_reason}")
    messages = [
        Message(role=role, content=text)
        for role, text in _verified_conversation(conversation)
    ]
    voice = VoiceProfile(
        id=listing.humanizer_profile,
        description=listing.voice_description,
        prefer=list(listing.voice_prefer),
        avoid=list(listing.voice_avoid),
        examples=list(listing.voice_examples),
    )
    context = dict(sales_plan.context)
    if sales_plan.action in {
        "offer_trial", "coordinate_time", "move_to_scheduling", "answer_trial_question",
    }:
        # Exact availability is kept in the sales plan for internal state
        # transitions, but Avito copy only redirects scheduling to Telegram.
        context["trial_proposal"] = None
        context["availability"] = None
        conversation_state = dict(context.get("conversation_state", {}))
        conversation_state["available_slots"] = []
        conversation_state["confirmed_trial_slot"] = None
        conversation_state["preferred_time"] = None
        context["conversation_state"] = conversation_state
        context["confirmed_trial_slot"] = None
    return CommunicationRequest(
        channel="avito",
        domain=listing.domain,
        message_type=MessageType(sales_plan.message_type),
        language=listing.language,
        profile=listing.humanizer_profile,
        conversation=messages,
        context=context,
        business_rules=list(sales_plan.business_rules),
        voice=voice,
        ask_question_override=sales_plan.action in {
            "answer_and_discover_goal", "clarify_need", "coordinate_time",
            "move_to_scheduling", "offer_trial", "handle_price_objection",
            "continue_after_quote", "one_soft_followup",
            "clarify_uninspected_image",
        },
    )


def build_chat_reply_request(listing, conversation, runtime_context=None):
    """Extract the latest verified inbound text, delegate the decision, then map its plan."""
    from .sales_engine import SalesEngine

    history = _verified_conversation(conversation)
    if history[-1][0] != "user":
        raise ValueError("reply requires a latest incoming message")
    plan = SalesEngine().plan_reply(
        listing,
        runtime_context,
        latest_message=history[-1][1],
        conversation=history,
    )
    return build_humanizer_request(listing, history, plan)


def build_followup_request(listing, conversation, runtime_context=None):
    """Convenience adapter for a single Sales Engine-approved follow-up task."""
    from .sales_engine import SalesEngine

    plan = SalesEngine().plan_followup(listing, runtime_context, conversation)
    return build_humanizer_request(listing, conversation, plan)


def generate_chat_reply(listing, conversation, provider, runtime_context=None):
    """Generate a review-only text draft; never sends it to Avito."""
    from humanizer_framework import CommunicationFramework

    # Avito replies need recent conversational context, not only the framework's
    # generic default of eight messages. The framework caps these values at 50
    # messages and 50,000 characters.
    os.environ["HUMANIZER_MAX_HISTORY_MESSAGES"] = "50"
    os.environ["HUMANIZER_MAX_HISTORY_CHARS"] = "24000"
    request = build_chat_reply_request(listing, conversation, runtime_context)
    if listing.language != "ru":
        raise ValueError("Outgoing customer messages require Russian (language=ru)")
    fallback = _approved_sales_fallback(request)
    if fallback is not None:
        return fallback
    framework = CommunicationFramework(
        provider=provider, provider_attempts=2, retry_delay_seconds=1
    )
    try:
        result = framework.generate(request)
    except Exception:
        fallback = _trial_invitation_fallback(request)
        if fallback is not None:
            return fallback
        fallback = _approved_sales_fallback(request)
        if fallback is not None:
            return fallback
        raise
    if not result.valid or not str(result).strip():
        fallback = _trial_invitation_fallback(request)
        if fallback is not None:
            return fallback
        fallback = _approved_sales_fallback(request)
        if fallback is not None:
            return fallback
        raise ValueError("Humanizer returned an invalid chat reply")
    require_greeting = any(
        "Начни ответ с короткого приветствия на русском языке." in rule
        for rule in request.business_rules
    )
    try:
        return _validate_russian_or_retry(
            framework, request, str(result).strip(), kind="reply",
            require_greeting=require_greeting,
        )
    except Exception:
        fallback = _trial_invitation_fallback(request)
        if fallback is not None:
            return fallback
        fallback = _approved_sales_fallback(request)
        if fallback is not None:
            return fallback
        raise


def generate_followup(listing, conversation, provider, runtime_context=None):
    """Generate a review-only follow-up draft; never sends it to Avito."""
    from humanizer_framework import CommunicationFramework
    from .autonomous_sender import validate_generated_body
    os.environ["HUMANIZER_MAX_HISTORY_MESSAGES"] = "50"
    os.environ["HUMANIZER_MAX_HISTORY_CHARS"] = "24000"
    request = build_followup_request(listing, conversation, runtime_context)
    if listing.language != "ru":
        raise ValueError("Outgoing customer messages require Russian (language=ru)")
    framework = CommunicationFramework(
        provider=provider, provider_attempts=2, retry_delay_seconds=1
    )
    try:
        result = framework.generate(request)
    except Exception:
        return _approved_followup_fallback(request)
    if not result.valid or not str(result).strip():
        return _approved_followup_fallback(request)
    try:
        return _validate_russian_or_retry(
            framework, request, _polish_message_end(str(result)), kind="followup",
            require_greeting=True,
        )
    except Exception:
        return _approved_followup_fallback(request)


def _approved_followup_fallback(request) -> str:
    """Use concise, policy-safe copy when generated follow-up text fails validation."""
    from .autonomous_sender import validate_generated_body

    context = getattr(request, "context", {}) or {}
    intent = context.get("sales_decision", {}).get("buyer_intent")
    offer = context.get("offer", {})
    if intent == "scheduling_question" or intent == "trial_question":
        body = "Здравствуйте! Давайте спишемся в Telegram и там выберем удобное время"
    elif offer.get("trial_available") is True:
        trial_format = "индивидуальное " if offer.get("trial_format") == "individual" else ""
        trial_free = "бесплатное " if offer.get("trial_free") is True else ""
        body = (
            "Здравствуйте! Вам удобно провести "
            f"{trial_free}{trial_format}пробное занятие завтра? Если да, пришлите свой Telegram "
            "username, и там выберем время"
        )
    else:
        body = "Здравствуйте! Вам ещё актуально продолжить занятия?"
    body = _polish_message_end(body)
    validate_generated_body(body, kind="followup", language="ru")
    return body


def _load_synthetic_listing(raw_listing):
    from .listing_config import load_listings

    with tempfile.TemporaryDirectory() as directory:
        config_path = Path(directory) / "listings.json"
        config_path.write_text(
            json.dumps({"schema_version": 1, "listings": [raw_listing]}, ensure_ascii=False),
            encoding="utf-8",
        )
        listings = load_listings(config_path)
    return next(iter(listings.values()))


def _synthetic_conversation(raw_conversation):
    if not isinstance(raw_conversation, list):
        raise ValueError("invalid synthetic conversation")
    conversation = []
    for item in raw_conversation:
        if (
            not isinstance(item, dict)
            or set(item) != {"role", "content"}
            or item["role"] not in {"user", "assistant", "system"}
            or not isinstance(item["content"], str)
            or not item["content"].strip()
        ):
            raise ValueError("invalid synthetic conversation message")
        conversation.append((item["role"], item["content"]))
    return conversation


def _synthetic_payload(path, *, task):
    payload = json.loads(Path(path).read_text(encoding="utf-8"))
    required = {"listing", "conversation", "mock_output"}
    if (
        not isinstance(payload, dict)
        or not required.issubset(payload)
        or set(payload) - (required | {"runtime_context"})
    ):
        raise ValueError(f"invalid synthetic {task} fixture")
    if not isinstance(payload["listing"], dict):
        raise ValueError("invalid synthetic listing")
    if not isinstance(payload["mock_output"], str) or not payload["mock_output"].strip():
        raise ValueError("synthetic mock_output must be non-empty text")
    return payload


def run_chat_synthetic(path):
    """Exercise Sales Engine -> adapter -> MockProvider with synthetic data only."""
    from humanizer_framework import MockProvider
    from .sales_engine import SalesRuntimeContext

    os.environ["HUMANIZER_TELEMETRY"] = "0"
    payload = _synthetic_payload(path, task="chat")
    listing = _load_synthetic_listing(payload["listing"])
    conversation = _synthetic_conversation(payload["conversation"])
    state = SalesRuntimeContext.from_mapping(payload.get("runtime_context"))
    provider = MockProvider(payload["mock_output"])
    text = generate_chat_reply(listing, conversation, provider, state)
    return {
        "status": "ok",
        "mode": "synthetic",
        "provider": provider.name,
        "text": text,
        "sent": False,
    }


def run_followup_synthetic(path, *, model=None, use_existing_proxy=False):
    """Exercise a follow-up Sales Plan with synthetic data only."""
    from humanizer_framework import MockProvider, OpenCodeCLIProvider
    from .sales_engine import SalesRuntimeContext

    if use_existing_proxy and not model:
        raise ValueError("Existing proxy option requires an explicit OpenCode model")
    os.environ["HUMANIZER_TELEMETRY"] = "0"
    payload = _synthetic_payload(path, task="follow-up")
    listing = _load_synthetic_listing(payload["listing"])
    conversation = _synthetic_conversation(payload["conversation"])
    state = SalesRuntimeContext.from_mapping(payload.get("runtime_context"))
    provider = (
        OpenCodeCLIProvider(
            model=model,
            timeout_seconds=90,
            strip_proxy_environment=not use_existing_proxy,
        )
        if model
        else MockProvider(payload["mock_output"])
    )
    text = generate_followup(listing, conversation, provider, state)
    return {"status": "ok", "provider": provider.name, "text": text, "sent": False}
