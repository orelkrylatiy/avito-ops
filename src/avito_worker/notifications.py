"""Privacy-minimized, single-attempt Telegram notifications for new Avito leads."""

from __future__ import annotations

import json
import logging
import os
from collections.abc import Sequence
from urllib.error import URLError
from urllib.parse import quote
from urllib.request import Request, urlopen

LOGGER = logging.getLogger("avito_worker.telegram")


def telegram_dry_run(tasks: Sequence[dict[str, object]]) -> dict[str, object]:
    """Summarize pending review tasks without exposing IDs or message content."""
    pending = sum(task.get("status") == "needs_review" for task in tasks)
    return {
        "mode": "dry-run",
        "pending_review_tasks": pending,
        "telegram_transport": "disabled",
        "sent": 0,
    }


def send_pending_telegram_notifications(store, *, token: str | None = None,
                                        recipient: str | None = None,
                                        opener=urlopen) -> dict[str, int]:
    """Send each durable notification at most once; ambiguous attempts stay unknown.

    Notification text contains no buyer name, message body, or message ID. The
    Avito chat URL is the only conversation-specific value sent to Telegram.
    """
    token = token if token is not None else os.environ.get("AVITO_TELEGRAM_BOT_TOKEN", "")
    recipient = recipient if recipient is not None else os.environ.get("AVITO_TELEGRAM_CHAT_ID", "")
    if not token or not recipient:
        return {"pending": len(store.pending_telegram_notifications()), "sent": 0, "unknown": 0}

    sent = unknown = 0
    for item in store.pending_telegram_notifications():
        item_id = int(item["id"])
        if not store.begin_telegram_notification(item_id):
            continue
        chat_id = str(item["chat_id"])
        chat_url = "https://www.avito.ru/profile/messenger/channel/" + quote(chat_id, safe="~._-")
        body = json.dumps({
            "chat_id": recipient,
            "text": f"Новое сообщение на Avito.\nОткрыть чат: {chat_url}",
            "disable_web_page_preview": True,
        }).encode("utf-8")
        request = Request(
            f"https://api.telegram.org/bot{token}/sendMessage",
            data=body,
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        try:
            with opener(request, timeout=10) as response:
                result = json.loads(response.read())
            confirmed = isinstance(result, dict) and result.get("ok") is True
        except Exception as exc:  # no retry: Telegram may have accepted the request
            store.finish_telegram_notification(item_id, sent=False)
            unknown += 1
            LOGGER.warning("telegram_notification_unknown error_type=%s", type(exc).__name__)
            continue
        store.finish_telegram_notification(item_id, sent=confirmed)
        if confirmed:
            sent += 1
        else:
            unknown += 1
            LOGGER.warning("telegram_notification_unknown response=not_confirmed")
    return {"pending": len(store.pending_telegram_notifications()), "sent": sent, "unknown": unknown}
