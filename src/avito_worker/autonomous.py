"""Deterministic orchestration for explicitly enabled Russian-language routes."""

from __future__ import annotations

import logging
import os
import re
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

from .autonomous_sender import send_autonomous_message
from .guards import OperationBlocked, ReconRequired
from .models import Message
from .sales_engine import SalesEngine

LOGGER = logging.getLogger("avito_worker.autonomous")
_IDENTITY_QUESTION = re.compile(
    r"(?iu)(?:\b(?:вы|ты)\s+(?:ии|ai|искусственный интеллект|бот|робот|нейросеть|"
    r"автоответчик)\b|\b(?:вы|ты)\s+(?:реальный|настоящий|живой)\s+человек\b|"
    r"\bс\s+кем\s+я\s+(?:сейчас\s+)?общаюсь\b)"
)


def normalize_chat_created_welcome(body: str) -> str:
    """Apply the owner's typography preference to empty-chat welcomes."""
    normalized = body.replace("Ё", "Е").replace("ё", "е")
    normalized = re.sub(r"\s*[—–]\s*", ", ", normalized)
    return normalized.rstrip(" ,")


def requires_manual_review(text: str) -> bool:
    """Hold direct questions about whether the seller is human or automated."""
    return bool(_IDENTITY_QUESTION.search(text or ""))


def make_chat_handler(
    *, store, listings: dict, provider, expected_account_name: str,
    process_existing_unanswered: bool = False,
):
    counts = {"chats_seen": 0, "replies_sent": 0, "followups_sent": 0,
              "manual_review": 0, "skipped": 0, "errors": 0}

    async def handle(page, chat, listing):
        retry_job = None
        generation_in_progress = False
        current_kind = "unknown"
        current_stage = "route_check"
        counts["chats_seen"] += 1
        if (
            listing is None or listing.id != chat.listing_id or not listing.enabled
            or listing.language != "ru"
        ):
            counts["skipped"] += 1
            return
        latest = None
        try:
            if chat.platform_event == "empty_chat_created":
                store.ingest([chat])
                if not _fresh_empty_chat_welcome(chat, listing) or not listing.chat_created_welcome:
                    counts["skipped"] += 1
                    return
                existing = store.reserve_chat_welcome(
                    chat_id=chat.chat_id,
                    listing_id=listing.id,
                    body=normalize_chat_created_welcome(listing.chat_created_welcome),
                )
                if existing["status"] != "pending":
                    counts["skipped"] += 1
                    return
                result = await send_autonomous_message(
                    page=page,
                    store=store,
                    chat=chat,
                    source_message_id="",
                    source_direction="system",
                    kind="chat_welcome",
                    body=normalize_chat_created_welcome(listing.chat_created_welcome),
                    expected_account_name=expected_account_name,
                )
                if result.get("status") == "sent":
                    counts["replies_sent"] += 1
                else:
                    counts["skipped"] += 1
                return
            # Repeated snapshots are expected. The stable source timestamp
            # below excludes historical events, while the durable outbox makes
            # retries safe after provider failures and prevents a second send.
            latest = chat.messages[-1] if chat.messages else None
            current_stage = "ingest"
            store.ingest([chat])
            if latest is not None and latest.direction == "out":
                reconciliation = store.reconcile_unknown_followup(chat)
                if reconciliation in {"sent", "rearmed_not_visible"}:
                    LOGGER.info("unknown_followup_reconciled outcome=%s", reconciliation)
            store.plan_observed_followups([chat], listings)
            latest = chat.messages[-1]
            current_kind = "reply" if latest.direction == "in" else "followup"
            if latest.direction == "in":
                store.cancel_stale_autonomous_generation_retries(
                    chat_id=chat.chat_id, latest_message_id=latest.message_id,
                )
                retry_job = store.autonomous_generation_retry(
                    chat_id=chat.chat_id, source_message_id=latest.message_id,
                )
            retry_due = False
            if retry_job:
                retry_due = datetime.fromisoformat(
                    str(retry_job["next_attempt_at_utc"])
                ) <= datetime.now(UTC)
                if not retry_due:
                    counts["skipped"] += 1
                    return
            if latest.direction == "in" and not process_existing_unanswered and not retry_due:
                bootstrap_row = store.db.execute(
                    "SELECT value FROM meta WHERE key='bootstrapped'"
                ).fetchone()
                try:
                    bootstrapped_at = datetime.fromisoformat(bootstrap_row[0])
                    message_at = datetime.fromisoformat(latest.at)
                    if (
                        bootstrapped_at.tzinfo is None
                        or bootstrapped_at.utcoffset() is None
                        or message_at.tzinfo is None
                        or message_at.utcoffset() is None
                        or message_at <= bootstrapped_at
                        or datetime.now(UTC) - message_at.astimezone(UTC) > timedelta(hours=6)
                        or message_at.astimezone(UTC) > datetime.now(UTC) + timedelta(minutes=5)
                    ):
                        counts["skipped"] += 1
                        return
                except (TypeError, ValueError, IndexError):
                    # A first-seen inbound without a trusted post-bootstrap
                    # timestamp is historical/ambiguous, never a send trigger.
                    counts["skipped"] += 1
                    return
            if latest.direction == "in" and requires_manual_review(latest.text):
                store.finish_autonomous_generation_retry(
                    chat_id=chat.chat_id, source_message_id=latest.message_id,
                    status="cancelled",
                )
                store.mark_telegram_manual_review(
                    chat_id=chat.chat_id,
                    source_message_id=latest.message_id,
                    reason="identity_question",
                )
                store.cancel_followups(chat.chat_id, reason="manual_review")
                counts["manual_review"] += 1
                return
            state = store.load_sales_state(chat_id=chat.chat_id, listing_id=listing.id)
            history = [
                ("user" if message.direction == "in" else "assistant", message.text)
                for message in chat.messages
            ]
            engine = SalesEngine()

            if latest.direction == "in":
                kind = "reply"
                current_kind = kind
                source_id = latest.message_id
                existing = store.autonomous_send_item(
                    chat_id=chat.chat_id, source_message_id=source_id, kind=kind,
                )
                if existing and existing["status"] != "pending":
                    store.finish_autonomous_generation_retry(
                        chat_id=chat.chat_id, source_message_id=source_id,
                    )
                    counts["skipped"] += 1
                    return
                plan = engine.plan_reply(
                    listing, state, latest_message=latest.text, conversation=history,
                )
                if not plan.allowed:
                    store.finish_autonomous_generation_retry(
                        chat_id=chat.chat_id, source_message_id=source_id,
                        status="cancelled",
                    )
                    counts["skipped"] += 1
                    LOGGER.info("autonomous_reply_skipped reason=%s", plan.block_reason)
                    return
                if existing:
                    body = str(existing["body"])
                else:
                    from .humanizer import generate_chat_reply

                    current_stage = "reply_generation"
                    generation_in_progress = True
                    body = generate_chat_reply(listing, history, provider, state)
                    generation_in_progress = False
            else:
                kind = "followup"
                current_kind = kind
                source_id = latest.message_id
                due = store.db.execute(
                    "SELECT 1 FROM followup_plans WHERE chat_id=? AND outbound_message_id=? "
                    "AND listing_id=? AND status='pending' AND scheduled_at_utc<=?",
                    (chat.chat_id, source_id, listing.id, datetime.now(UTC).isoformat()),
                ).fetchone()
                if not due:
                    counts["skipped"] += 1
                    return
                existing = store.autonomous_send_item(
                    chat_id=chat.chat_id, source_message_id=source_id, kind=kind,
                )
                if existing and existing["status"] != "pending":
                    store.finish_followup_plan(chat.chat_id, source_id)
                    counts["skipped"] += 1
                    return
                plan = engine.plan_followup(listing, state, history)
                if not plan.allowed:
                    store.finish_followup_plan(chat.chat_id, source_id)
                    counts["skipped"] += 1
                    LOGGER.info("autonomous_followup_skipped reason=%s", plan.block_reason)
                    return
                if existing:
                    body = str(existing["body"])
                else:
                    from .humanizer import generate_followup

                    current_stage = "followup_generation"
                    LOGGER.info("autonomous_followup_generation_started")
                    generation_in_progress = True
                    body = generate_followup(listing, history, provider, state)
                    generation_in_progress = False
                    LOGGER.info("autonomous_followup_generation_completed")

            current_stage = "send"
            if kind == "followup":
                LOGGER.info("autonomous_followup_send_started")
            result = await send_autonomous_message(
                page=page, store=store, chat=chat,
                source_message_id=source_id,
                source_direction=latest.direction,
                kind=kind,
                body=body,
                expected_account_name=expected_account_name,
                allowed_contact_handle=(
                    listing.offer.share_on_request_handle
                    if kind == "reply" and plan.action == "share_teacher_contact"
                    else None
                ),
            )
            if kind == "reply":
                store.finish_autonomous_generation_retry(
                    chat_id=chat.chat_id, source_message_id=source_id,
                )
            if kind == "followup":
                store.finish_followup_plan(chat.chat_id, source_id)
                LOGGER.info("autonomous_followup_send_result status=%s",
                            result.get("status", "unknown"))
            if result.get("status") == "sent":
                counts["replies_sent" if kind == "reply" else "followups_sent"] += 1
                if kind == "reply":
                    try:
                        sent = Message(
                            message_id=result["message_id"], direction="out", text=body,
                            at=result.get("sent_at") or datetime.now(UTC).isoformat(),
                        )
                        sent_chat = replace(
                            chat, messages=tuple((*chat.messages[-49:], sent)),
                        )
                        store.ingest([sent_chat])
                        store.plan_observed_followups([sent_chat], listings)
                    except Exception as followup_exc:
                        LOGGER.warning(
                            "post_send_followup_plan_retry error_type=%s",
                            type(followup_exc).__name__,
                        )
            else:
                counts["skipped"] += 1
        except Exception as exc:
            counts["errors"] += 1
            # Never log message bodies, channel IDs, provider output or exceptions
            # that may include customer text or credentials.
            if isinstance(exc, (ReconRequired, OperationBlocked)):
                LOGGER.error(
                    "autonomous_chat_error kind=%s stage=%s type=%s reason=%s",
                    current_kind, current_stage, type(exc).__name__, str(exc),
                )
            elif getattr(exc, "issues", None):
                issue_codes = [
                    str(getattr(issue, "code", "unknown")) for issue in exc.issues
                ]
                LOGGER.error(
                    "autonomous_chat_error kind=%s stage=%s type=%s issue_codes=%s",
                    current_kind, current_stage, type(exc).__name__, ",".join(issue_codes),
                )
            elif type(exc).__name__ == "ProviderExecutionError":
                snapshot_fn = getattr(provider, "generation_snapshot", None)
                snapshot = snapshot_fn() if callable(snapshot_fn) else {}
                failures = snapshot.get("provider_errors", []) if isinstance(snapshot, dict) else []
                LOGGER.error(
                    "autonomous_chat_error kind=%s stage=%s type=ProviderExecutionError provider_failures=%s",
                    current_kind, current_stage, ",".join(str(item) for item in failures),
                )
            else:
                LOGGER.error("autonomous_chat_error kind=%s stage=%s type=%s",
                             current_kind, current_stage, type(exc).__name__)
            if latest is not None and latest.direction == "in" and generation_in_progress:
                if type(exc).__name__ == "ProviderExecutionError":
                    retry = store.schedule_autonomous_generation_retry(
                        chat_id=chat.chat_id,
                        source_message_id=latest.message_id,
                        listing_id=listing.id,
                        now=datetime.now(UTC),
                        error_type=type(exc).__name__,
                    )
                    LOGGER.warning(
                        "autonomous_reply_generation_retry status=%s attempt=%s next_attempt=%s",
                        retry["status"], retry["attempt_count"],
                        retry["next_attempt_at_utc"],
                    )
                elif retry_job:
                    store.finish_autonomous_generation_retry(
                        chat_id=chat.chat_id, source_message_id=latest.message_id,
                        status="cancelled",
                    )
            if latest is not None and latest.direction == "out":
                attempt = store.autonomous_send_item(
                    chat_id=chat.chat_id,
                    source_message_id=latest.message_id,
                    kind="followup",
                )
                # Provider/formatting failures leave the due plan pending for
                # the next poll. Close it only when the one-click attempt has
                # moved out of pending (sent, cancelled, or unknown).
                if attempt and attempt["status"] != "pending":
                    store.finish_followup_plan(chat.chat_id, latest.message_id)

    return handle, counts


def _fresh_empty_chat_welcome(chat, listing) -> bool:
    """Use the verified row timestamp to avoid greetings on historical chats."""
    # Opening the dialog during our own verification can flip the inbox row to
    # read. The exact platform event and a fresh timestamp remain the guards.
    if chat.preview_read_state is None or not chat.preview_at:
        return False
    try:
        observed = datetime.fromisoformat(chat.preview_at.replace("Z", "+00:00"))
        zone = ZoneInfo(listing.timezone)
        if observed.tzinfo is None:
            observed = observed.replace(tzinfo=zone)
        age = datetime.now(zone) - observed.astimezone(zone)
    except (TypeError, ValueError, KeyError):
        return False
    # Avito's empty-chat system preview can remain actionable across the
    # user's scheduled offline window. Keep this limited to exact, verified
    # empty-chat events; ordinary inbound auto-replies still use a six-hour cap.
    return timedelta(0) <= age <= timedelta(hours=24)


def _load_humanizer_environment() -> None:
    configured_env = os.environ.get("HUMANIZER_ENV_FILE")
    if configured_env:
        path = Path(configured_env)
        if not path.is_file():
            raise RuntimeError("Configured Humanizer environment file is unavailable")
        for line in path.read_text(encoding="utf-8").splitlines():
            stripped = line.strip()
            if not stripped or stripped.startswith("#") or "=" not in line:
                continue
            key, value = line.split("=", 1)
            key, value = key.strip(), value.strip()
            if not key or not key.replace("_", "").isalnum():
                raise RuntimeError("Invalid key in Humanizer environment file")
            if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
                value = value[1:-1]
            os.environ.setdefault(key, value)


def create_provider():
    """Prefer the authenticated OpenCode account, then use configured HTTP fallbacks."""
    _load_humanizer_environment()
    from humanizer_framework.providers.cli import OpenCodeCLIProvider
    from humanizer_framework.providers.default_chain import default_provider
    from humanizer_framework.providers.harness import HarnessProvider

    model = os.environ.get("HUMANIZER_OPENCODE_MODEL", "openai/gpt-6.2-sol").strip()
    if not model.startswith("openai/"):
        raise ValueError("HUMANIZER_OPENCODE_MODEL must use an OpenAI OpenCode model")
    timeout = int(os.environ.get("HUMANIZER_OPENCODE_TIMEOUT", "45"))
    executable = os.environ.get("HUMANIZER_OPENCODE_EXECUTABLE", "opencode")
    openai_account = OpenCodeCLIProvider(
        model=model,
        executable=executable,
        timeout_seconds=timeout,
        strip_proxy_environment=True,
    )
    return HarnessProvider([openai_account, default_provider()])
