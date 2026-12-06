"""Privacy-minimized Telegram notifications with explicit opt-in subscribers."""

from __future__ import annotations

from html import escape
import json
import logging
import os
import time
from collections.abc import Sequence
from urllib.parse import quote
from urllib.request import Request, urlopen

LOGGER = logging.getLogger("avito_worker.telegram")
WORKER_STARTED_MONOTONIC = time.monotonic()


def _command_reply(command: str, store, status: dict[str, object] | None) -> str:
    status = status or {}
    if command in {"/help", "/start"}:
        return (
            "Команды Avito Ops:\n/status — состояние воркера и браузера\n"
            "/auth — результат последней проверки входа Avito\n"
            "/stats — счётчики работы\n/stop — отключить уведомления"
        )
    if command == "/status":
        started = status.get("started_monotonic")
        uptime = int(time.monotonic() - started) if isinstance(started, (float, int)) else int(time.monotonic() - WORKER_STARTED_MONOTONIC)
        last_pass = str(status.get("last_pass") or "пока не было")
        browser = "подключён" if status.get("browser_ok") else "нет подтверждения"
        return f"Воркер работает {uptime // 3600} ч {(uptime % 3600) // 60} мин. Браузер: {browser}. Последний проход: {last_pass}."
    if command == "/auth":
        if status.get("browser_ok"):
            return f"Avito: авторизация и профиль подтверждены последним проходом ({status.get('last_pass', 'время неизвестно')})."
        return "Пока нет успешной проверки авторизации. Воркер проверит Avito в ближайшем цикле; если нужна авторизация, откройте браузер на VPS."
    if command == "/stats":
        counts = store.db.execute(
            "SELECT (SELECT COUNT(*) FROM messages), "
            "(SELECT COUNT(*) FROM autonomous_outbox WHERE status='sent'), "
            "(SELECT COUNT(*) FROM followup_outbox WHERE status='sent'), "
            "(SELECT COUNT(*) FROM telegram_subscribers WHERE active=1)"
        ).fetchone()
        return f"Сохранено сообщений: {counts[0]}; ответов отправлено: {counts[1]}; follow-up: {counts[2]}; подписчиков Telegram: {counts[3]}."
    return "Не понял команду. Отправьте /help для списка команд."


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
                                opener=urlopen,
                                status: dict[str, object] | None = None) -> dict[str, int]:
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
                    ack = "Привет! Подписка на уведомления о новых сообщениях Avito включена. Команды: /status, /auth, /stats, /help. Отключить: /stop."
                elif command == "/stop":
                    ack = "Хорошо, подписка отключена. Чтобы снова получать уведомления, отправьте /start."
                elif not command:
                    ack = "Спасибо за сообщение! Отправьте /start, чтобы получать уведомления о новых сообщениях Avito, или /help для команд."
                else:
                    ack = _command_reply(command, store, status)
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


def _display_line(value: object, *, limit: int = 180) -> str:
    return " ".join(str(value or "").split())[:limit]


def _dialog_context(item: dict[str, object], chat_url: str) -> list[str]:
    peer_name = _display_line(item.get("peer_name"))
    listing_title = _display_line(item.get("listing_title"))
    lines = []
    if peer_name:
        lines.append(f"<b>Диалог:</b> {escape(peer_name)}")
    else:
        lines.append(f"<b>Диалог ID:</b> {escape(str(item['chat_id']))}")
    if listing_title:
        lines.append(f"<b>Объявление:</b> {escape(listing_title)}")
    number = item.get("notification_number")
    if isinstance(number, int) and number > 1:
        lines.append(f"🔁 Повторное входящее сообщение в этом диалоге (уведомление №{number}).")
    elif isinstance(number, int):
        lines.append("📨 Первое входящее сообщение в этом диалоге.")
    lines.append(f'<a href="{escape(chat_url, quote=True)}">Открыть чат</a>')
    return lines


def send_pending_telegram_notifications(store, *, token: str | None = None,
                                        opener=urlopen,
                                        status: dict[str, object] | None = None) -> dict[str, int]:
    """Fan out generic alerts to /start subscribers, with one attempt per recipient."""
    token = token if token is not None else os.environ.get("AVITO_TELEGRAM_BOT_TOKEN", "")
    if not token:
        return {"pending": len(store.pending_telegram_notifications()), "sent": 0, "unknown": 0}

    poll_telegram_subscriptions(store, token=token, opener=opener, status=status)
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
                heading = (
                    "<b>⚠️ Нужна ручная проверка.</b> Вопрос касается личности собеседника. "
                    "Автоматический ответ не отправлялся."
                    if review_reason else "<b>📩 Новое сообщение на Avito.</b>"
                )
                message = "\n".join([heading, *_dialog_context(item, chat_url)])
                _api_call(token, "sendMessage", {
                    "chat_id": recipient,
                    "text": message,
                    "parse_mode": "HTML",
                    "disable_web_page_preview": True,
                }, opener=opener)
            except Exception as exc:  # no retry: Telegram may have accepted the send
                store.finish_telegram_delivery(item_id, recipient, sent=False)
                unknown += 1
                LOGGER.warning("telegram_notification_unknown error_type=%s", type(exc).__name__)
                continue
            store.finish_telegram_delivery(item_id, recipient, sent=True)
            sent += 1
    for item in store.pending_telegram_reply_notifications():
        reply_id = int(item["id"])
        chat_url = "https://www.avito.ru/profile/messenger/channel/" + quote(
            str(item["chat_id"]), safe="~._-"
        )
        for recipient in store.pending_telegram_reply_deliveries(reply_id):
            if not store.begin_telegram_reply_delivery(reply_id, recipient):
                continue
            try:
                is_followup = item["kind"] != "reply"
                kind_label = "Follow-up" if is_followup else "Ответ"
                heading = (
                    f"<b>⏰ В Avito отправлен автоответ ({kind_label})</b>"
                    if is_followup
                    else f"<b>✅ В Avito отправлен автоответ ({kind_label})</b>"
                )
                context = [
                    f"{heading} ({kind_label}).",
                    *_dialog_context(item, chat_url)[:-1],
                    "<b>Текст отправленного сообщения:</b>",
                    escape(str(item["body"])),
                    f'<a href="{escape(chat_url, quote=True)}">Открыть чат</a>',
                ]
                _api_call(token, "sendMessage", {
                    "chat_id": recipient,
                    "text": "\n".join(context),
                    "parse_mode": "HTML",
                    "disable_web_page_preview": True,
                }, opener=opener)
            except Exception as exc:
                store.finish_telegram_reply_delivery(reply_id, recipient, sent=False)
                unknown += 1
                LOGGER.warning("telegram_reply_unknown error_type=%s", type(exc).__name__)
                continue
            store.finish_telegram_reply_delivery(reply_id, recipient, sent=True)
            sent += 1
    for item in store.pending_telegram_contact_notifications():
        contact_id = int(item["id"])
        chat_url = "https://www.avito.ru/profile/messenger/channel/" + quote(
            str(item["chat_id"]), safe="~._-"
        )
        for recipient in store.pending_telegram_contact_deliveries(contact_id):
            if not store.begin_telegram_contact_delivery(contact_id, recipient):
                continue
            try:
                contact_label = (
                    "Telegram username" if item["contact_type"] == "username"
                    else "Номер телефона"
                )
                context = [
                    f"<b>🔗 Отдельно прислали контакт в Avito ({escape(contact_label)}).</b>",
                    f"<b>Контакт:</b> {escape(str(item['contact_value']))}",
                    *_dialog_context(item, chat_url),
                ]
                _api_call(token, "sendMessage", {
                    "chat_id": recipient,
                    "text": "\n".join(context),
                    "parse_mode": "HTML",
                    "disable_web_page_preview": True,
                }, opener=opener)
            except Exception as exc:
                store.finish_telegram_contact_delivery(contact_id, recipient, sent=False)
                unknown += 1
                LOGGER.warning("telegram_contact_unknown error_type=%s", type(exc).__name__)
                continue
            store.finish_telegram_contact_delivery(contact_id, recipient, sent=True)
            sent += 1
    if sent or unknown:
        LOGGER.info("telegram_delivery sent=%d unknown=%d", sent, unknown)
    return {"pending": len(store.pending_telegram_notifications()), "sent": sent, "unknown": unknown}
