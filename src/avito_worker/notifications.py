"""Privacy-minimized Telegram notifications with explicit opt-in subscribers."""

from __future__ import annotations

import json
import logging
import os
from collections.abc import Sequence
from urllib.parse import quote
from urllib.request import Request, urlopen

LOGGER = logging.getLogger("avito_worker.telegram")


def telegram_dry_run(tasks: Sequence[dict[str, object]]) -> dict[str, object]:
    pending = sum(task.get("status") == "needs_review" for task in tasks)
    return {"mode": "dry-run", "pending_review_tasks": pending,
            "telegram_transport": "disabled", "sent": 0}


def _api_call(token: str, method: str, payload: dict[str, object] | None = None,
              *, opener=urlopen) -> dict[str, object]:
    data = json.dumps(payload).encode("utf-8") if payload is not None else None
    request = Request(
        f"https://api.telegram.org/bot{token}/{method}", data=data,
        headers={"Content-Type": "application/json"},
        method="POST" if data is not None else "GET",
    )
    with opener(request, timeout=10) as response:
        result = json.loads(response.read())
    if not isinstance(result, dict) or result.get("ok") is not True:
        raise RuntimeError("Telegram API did not confirm the request")
    return result


def poll_telegram_subscriptions(store, *, token: str | None = None,
                                opener=urlopen) -> dict[str, int]:
    """Subscribe private chats that explicitly send /start; /stop opts out."""
    token = token if token is not None else os.environ.get("AVITO_TELEGRAM_BOT_TOKEN", "")
    if not token:
        return {"started": 0, "stopped": 0, "errors": 0}
    try:
        response = _api_call(token, "getUpdates", {
            "offset": store.telegram_update_offset(), "timeout": 0,
            "allowed_updates": ["message"],
        }, opener=opener)
    except Exception as exc:
        LOGGER.warning("telegram_updates_error error_type=%s", type(exc).__name__)
        return {"started": 0, "stopped": 0, "errors": 1}
    started = stopped = 0
    updates = response.get("result", [])
    if not isinstance(updates, list):
        return {"started": 0, "stopped": 0, "errors": 1}
    for update in updates:
        if not isinstance(update, dict) or type(update.get("update_id")) is not int:
            continue
        message = update.get("message")
        if isinstance(message, dict):
            chat = message.get("chat", {})
            text = message.get("text", "")
            chat_id = chat.get("id") if isinstance(chat, dict) else None
            command = text.split(maxsplit=1)[0].split("@", 1)[0] if isinstance(text, str) and text else ""
            if type(chat_id) in (str, int):
                if command == "/start":
                    ack = "Привет! Подписка на уведомления о новых сообщениях Avito включена. Отключить её можно командой /stop."
                elif command == "/stop":
                    ack = "Хорошо, подписка отключена. Чтобы снова получать уведомления, отправьте /start."
                else:
                    ack = "Спасибо за сообщение! Отправьте /start, чтобы получать уведомления о новых сообщениях Avito, или /stop, чтобы отключить их."
                store.enqueue_telegram_ack(update["update_id"], str(chat_id), ack)
            if isinstance(chat, dict) and chat.get("type") == "private" and type(chat_id) in (str, int):
                if command == "/start":
                    store.set_telegram_subscriber(str(chat_id), active=True)
                    started += 1
                elif command == "/stop":
                    store.set_telegram_subscriber(str(chat_id), active=False)
                    stopped += 1
        store.save_telegram_update_offset(update["update_id"] + 1)
    if started or stopped:
        LOGGER.info("telegram_subscriptions started=%d stopped=%d", started, stopped)
    return {"started": started, "stopped": stopped, "errors": 0}


def send_pending_telegram_acknowledgements(store, *, token: str,
                                           opener=urlopen) -> dict[str, int]:
    sent = unknown = 0
    for item in store.pending_telegram_acks():
        update_id = int(item["update_id"])
        if not store.begin_telegram_ack(update_id):
            continue
        try:
            _api_call(token, "sendMessage", {
                "chat_id": str(item["telegram_chat_id"]),
                "text": str(item["body"]),
                "disable_web_page_preview": True,
            }, opener=opener)
        except Exception as exc:
            store.finish_telegram_ack(update_id, sent=False)
            unknown += 1
            LOGGER.warning("telegram_ack_unknown error_type=%s", type(exc).__name__)
            continue
        store.finish_telegram_ack(update_id, sent=True)
        sent += 1
    if sent or unknown:
        LOGGER.info("telegram_ack sent=%d unknown=%d", sent, unknown)
    return {"sent": sent, "unknown": unknown}


def send_pending_telegram_notifications(store, *, token: str | None = None,
                                        opener=urlopen) -> dict[str, int]:
    """Fan out generic alerts to /start subscribers, with one attempt per recipient."""
    token = token if token is not None else os.environ.get("AVITO_TELEGRAM_BOT_TOKEN", "")
    if not token:
        return {"pending": len(store.pending_telegram_notifications()), "sent": 0, "unknown": 0}

    poll_telegram_subscriptions(store, token=token, opener=opener)
    send_pending_telegram_acknowledgements(store, token=token, opener=opener)
    sent = unknown = 0
    for item in store.pending_telegram_notifications():
        item_id = int(item["id"])
        chat_url = "https://www.avito.ru/profile/messenger/channel/" + quote(
            str(item["chat_id"]), safe="~._-"
        )
        for recipient in store.pending_telegram_deliveries(item_id):
            if not store.begin_telegram_delivery(item_id, recipient):
                continue
            try:
                review_reason = item.get("manual_review_reason")
                if review_reason:
                    message = (
                        "Нужна ручная проверка: вопрос касается личности собеседника. "
                        "Автоматический ответ не отправлялся.\nОткрыть чат: " + chat_url
                    )
                else:
                    message = f"Новое сообщение на Avito.\nОткрыть чат: {chat_url}"
                _api_call(token, "sendMessage", {
                    "chat_id": recipient,
                    "text": message,
                    "disable_web_page_preview": True,
                }, opener=opener)
            except Exception as exc:  # no retry: Telegram may have accepted the send
                store.finish_telegram_delivery(item_id, recipient, sent=False)
                unknown += 1
                LOGGER.warning("telegram_notification_unknown error_type=%s", type(exc).__name__)
                continue
            store.finish_telegram_delivery(item_id, recipient, sent=True)
            sent += 1
    if sent or unknown:
        LOGGER.info("telegram_delivery sent=%d unknown=%d", sent, unknown)
    return {"pending": len(store.pending_telegram_notifications()), "sent": sent, "unknown": unknown}
