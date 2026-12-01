"""Thin adapter from Avito Ops sales plans to Humanizer Framework.

Business decisions and conversation state live in sales_engine.py. This module
only validates the message envelope, maps project objects to framework models,
and invokes the configured text generator.
"""
from __future__ import annotations

import json
import os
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


def _safe_slovak_fallback(request, *, kind: str) -> str | None:
    """Produce a narrow, fact-bound fallback after Slovak generation is rejected twice."""
    context = request.context if isinstance(request.context, dict) else {}
    decision = context.get("sales_decision", {})
    state = context.get("conversation_state", {})
    offer = context.get("offer", {})
    if not all(isinstance(item, dict) for item in (decision, state, offer)):
        return None
    action = decision.get("action")
    if kind == "reply" and action == "clarify_uninspected_image":
        return "Môžete mi, prosím, opísať, čo je na obrázku?"
    if kind == "reply" and action in {"answer_and_discover_goal", "clarify_need"}:
        text = "Aký je váš cieľ pri učení slovenčiny?"
        if not state.get("contact_requested") and not state.get("client_contact_received"):
            text += " Ak chcete pokračovať cez Telegram, pošlite mi, prosím, svoj username."
        return text
    if kind == "reply" and action == "answer_price_question":
        if state.get("price_question_answered"):
            price = offer.get("price_rub")
            if type(price) is int and price > 0:
                unit = offer.get("price_unit")
                unit_text = f" za {unit}" if isinstance(unit, str) and unit else ""
                return f"Cena za slovenčinu je {price} ₽{unit_text}."
            return "Cena za slovenčinu závisí od zvoleného rozsahu lekcií."
        text = "Cena závisí od vášho cieľa a počtu lekcií slovenčiny."
        if not state.get("client_goal"):
            text = "Aký je váš cieľ pri učení slovenčiny? " + text
        if not state.get("contact_requested") and not state.get("client_contact_received"):
            text += " Ak chcete pokračovať cez Telegram, pošlite mi, prosím, svoj username."
        return text
    if kind == "followup" and action == "one_soft_followup":
        return "Máte ešte záujem o hodiny slovenčiny?"
    return None


def _validate_slovak_or_fallback(request, body: str, *, kind: str) -> str:
    from .autonomous_sender import validate_generated_body
    from .guards import OperationBlocked

    try:
        validate_generated_body(body, kind=kind)
    except OperationBlocked as exc:
        if "Cyrillic text" not in str(exc):
            raise
        fallback = _safe_slovak_fallback(request, kind=kind)
        if fallback is None:
            raise
        validate_generated_body(fallback, kind=kind)
        return fallback
    return body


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
    return CommunicationRequest(
        channel="avito",
        domain=listing.domain,
        message_type=MessageType(sales_plan.message_type),
        language=listing.language,
        profile=listing.humanizer_profile,
        conversation=messages,
        context=dict(sales_plan.context),
        business_rules=list(sales_plan.business_rules),
        voice=voice,
        ask_question_override=sales_plan.action in {
            "answer_and_discover_goal", "clarify_need", "coordinate_time",
            "move_to_scheduling", "offer_trial", "handle_price_objection",
            "answer_price_question", "continue_after_quote", "one_soft_followup",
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
    from .autonomous_sender import validate_generated_body
    from .guards import OperationBlocked

    # Avito replies need recent conversational context, not only the framework's
    # generic default of eight messages. The framework caps these values at 50
    # messages and 50,000 characters.
    os.environ["HUMANIZER_MAX_HISTORY_MESSAGES"] = "50"
    os.environ["HUMANIZER_MAX_HISTORY_CHARS"] = "24000"
    request = build_chat_reply_request(listing, conversation, runtime_context)
    framework = CommunicationFramework(
        provider=provider, provider_attempts=1, retry_delay_seconds=0
    )
    result = framework.generate(request)
    if not result.valid or not str(result).strip():
        raise ValueError("Humanizer returned an invalid chat reply")
    body = str(result).strip()
    if listing.language != "sk":
        return body
    try:
        validate_generated_body(body, kind="reply")
    except OperationBlocked as exc:
        if "Cyrillic text" not in str(exc):
            raise
        request.business_rules.append(
            "Предыдущий вариант был отклонён: он содержал кириллицу. Перепиши ответ "
            "исключительно на словацком языке латиницей. Не переводи клиентское сообщение "
            "на русский, не цитируй его и не используй кириллицу."
        )
        result = framework.generate(request)
        if not result.valid or not str(result).strip():
            raise ValueError("Humanizer returned an invalid Slovak retry")
        body = _validate_slovak_or_fallback(
            request, str(result).strip(), kind="reply",
        )
    return body


def generate_followup(listing, conversation, provider, runtime_context=None):
    """Generate a review-only follow-up draft; never sends it to Avito."""
    from humanizer_framework import CommunicationFramework
    from .autonomous_sender import validate_generated_body
    from .guards import OperationBlocked

    os.environ["HUMANIZER_MAX_HISTORY_MESSAGES"] = "50"
    os.environ["HUMANIZER_MAX_HISTORY_CHARS"] = "24000"
    request = build_followup_request(listing, conversation, runtime_context)
    framework = CommunicationFramework(
        provider=provider, provider_attempts=1, retry_delay_seconds=0
    )
    result = framework.generate(request)
    if not result.valid or not str(result).strip():
        raise ValueError("Humanizer returned an invalid follow-up")
    body = str(result).strip()
    if listing.language != "sk":
        return body
    try:
        validate_generated_body(body, kind="followup")
    except OperationBlocked as exc:
        if "Cyrillic text" not in str(exc):
            raise
        request.business_rules.append(
            "Предыдущий вариант был отклонён: он содержал кириллицу. Перепиши ответ "
            "исключительно на словацком языке латиницей. Не переводи клиентское сообщение "
            "на русский, не цитируй его и не используй кириллицу."
        )
        result = framework.generate(request)
        if not result.valid or not str(result).strip():
            raise ValueError("Humanizer returned an invalid Slovak follow-up retry")
        body = _validate_slovak_or_fallback(
            request, str(result).strip(), kind="followup",
        )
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
