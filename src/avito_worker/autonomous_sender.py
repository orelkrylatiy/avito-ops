"""One-click, durable sender for explicitly enabled Russian-language routes."""

from __future__ import annotations

import asyncio
import logging
import re
from datetime import UTC, datetime

from .guards import HumanRequired, OperationBlocked, ReconRequired
from .sender import _SEND_UI_SNAPSHOT_JS, normalize_send_ui_snapshot
from .store import Store

LOGGER = logging.getLogger("avito_worker.autonomous_sender")

_SOURCE_CHECK_JS = r"""(arg) => {
  const norm = value => String(value || '').replace(/\s+/g, ' ').trim().toLocaleLowerCase();
  const route = location.pathname.match(/^\/profile\/messenger\/channel\/([^/?#]+)\/?$/);
  const profile = [...document.querySelectorAll('[data-marker]')]
    .find(el => el.getAttribute('data-marker') === 'osp-sidebar/tools/profile/name');
  const profileName = profile?.innerText || [...document.querySelectorAll('[data-marker]')]
    .find(el => el.getAttribute('data-marker') === 'profile-sidebar-head/avatar')?.getAttribute('title') || '';
  // Explicit Avito platform/system rows may be rendered after the last user
  // message. The reader already validates and discards these by marker, so use
  // the same definition of the latest conversational message during send checks.
  const allRoots = [...document.querySelectorAll('[data-marker="message"]')];
  const messageFor = el => {
    const key = Object.keys(el).find(name => name.startsWith('__reactFiber'));
    let fiber = key ? el[key] : null;
    for (let depth = 0; fiber && depth < 16; depth++, fiber = fiber.return) {
      const props = fiber.pendingProps || fiber.memoizedProps;
      if (props && props.message && typeof props.message === 'object') return props.message;
    }
    return null;
  };
  const roots = allRoots.filter(el => {
    if (el.querySelector('[data-marker="platformMessage/text"]')) return false;
    const message = messageFor(el);
    return !(message && message.isDeleted === true);
  });
  let channel = null;
  if (roots.length) {
    const key = Object.keys(roots[0]).find(name => name.startsWith('__reactFiber'));
    let fiber = key ? roots[0][key] : null;
    for (let depth = 0; fiber && depth < 40; depth++, fiber = fiber.return) {
      const props = fiber.pendingProps || fiber.memoizedProps;
      if (props && props.channel && typeof props.channel === 'object') { channel = props.channel; break; }
    }
  }
  const users = channel && Array.isArray(channel.users) ? channel.users : [];
  const owners = users.filter(user => norm(user && user.name) === norm(arg.expectedAccountName));
  const ownerId = owners.length === 1 ? String(owners[0].id) : '';
  const messages = roots.map(el => {
    const message = messageFor(el);
    const text = el.querySelector('[data-marker="messageText"]');
    return message ? {
      id: String(message.id || ''),
      direction: String(message.fromUid || '') === ownerId ? 'out'
        : users.some(user => String(user && user.id) === String(message.fromUid || '')) ? 'in' : '',
      text: text ? (text.innerText || text.textContent || '').trim() : '',
      at: el.querySelector('time[datetime]')?.getAttribute('datetime') || '',
    } : null;
  });
  const composer = document.querySelector('[data-avito-worker-target="composer"]');
  const send = document.querySelector('[data-avito-worker-target="send"]');
  const composerValue = composer
    ? ('value' in composer ? composer.value : (composer.innerText || composer.textContent || '')) : null;
  const matches = messages.filter(message => message && message.direction === 'out'
    && norm(message.text) === norm(arg.body) && !arg.beforeIds.includes(message.id));
  const platformEvents = allRoots.map(el => {
    const marker = el.querySelector('[data-marker="platformMessage/text"]');
    return marker ? norm(marker.innerText || marker.textContent || el.innerText || el.textContent || '') : '';
  }).filter(Boolean);
  const emptyChatCreated = platformEvents.length > 0 && platformEvents.every(text =>
    /^✏️?\s*пользователь создал чат, но пока ничего не написал\.\s*напишите первыми и ускорьте вашу сделку!?$/iu.test(text)
  );
  return {
    targetMatches: location.origin === 'https://www.avito.ru' && route
      && decodeURIComponent(route[1]) === arg.chatId,
    accountVerified: !!profileName && norm(profileName) === norm(arg.expectedAccountName),
    latestSourceMatches: arg.kind === 'chat_welcome'
      ? arg.sourceDirection === 'system' && emptyChatCreated && messages.length === 0
      : messages.length > 0 && messages[messages.length - 1]?.id === arg.sourceMessageId
        && messages[messages.length - 1]?.direction === arg.sourceDirection,
    outgoingMatches: matches.length,
    newMessageId: matches.length === 1 ? matches[0].id : '',
    newMessageAt: matches.length === 1 ? matches[0].at : '',
    composerClear: !!composer && !norm(composerValue),
    sendVisible: !!send && send.getClientRects().length > 0,
  };
}"""

_USERNAME_OR_TELEGRAM_LINK = re.compile(
    r"(?:@[A-Za-z0-9_]{5,}|(?:https?://)?(?:t\.me|telegram\.me)/[A-Za-z0-9_]+)",
    re.IGNORECASE,
)
_SLOVAK_MARKER = re.compile(
    r"(?:[ľĺŕäô]|ďakujem|dobrý\s+(?:deň|večer)|slovenčin\w*|"
    r"skúšobn\w*|môž\w*|lekciu|vášho)",
    re.IGNORECASE,
)
_CZECH_MARKER = re.compile(r"[ěřů]", re.IGNORECASE)

_SCHEDULE_CTA = re.compile(
    r"(?:время|времени|удобн\w*|интервал\w*|расписан\w*|слот\w*|"
    r"kedy|termin\w*|cas\w*|hodin\w*|vyhov\w*)",
    re.IGNORECASE,
)
_CONTACT_CTA = re.compile(
    r"(?:telegram|телеграм|t\.me|ваш\w*\s+(?:ник|username)|"
    r"свой\s+(?:телеграм|ник)|(?:номер\s+)?телефон|pošlite\s+(?:mi\s+)?(?:svoj\s+)?(?:telegram|nick)|"
    r"váš\s+telegram)",
    re.IGNORECASE,
)
_FOLLOWUP_GREETING = re.compile(
    r"^\s*(?:здравствуйте|добрый\s+день|доброе\s+утро|добрый\s+вечер|привет(?:ствую)?)"
    r"(?:\b|[!,.…:;—-])",
    re.IGNORECASE,
)
_INFORMAL_ADDRESS = re.compile(
    r"\b(?:ты|тебе|тебя|тобой|твой|твоя|твоё|твоё|твое|твои|твоих|твоему|твоём|твоем)\b",
    re.IGNORECASE,
)
_FOLLOWUP_CLOSURE = re.compile(
    r"(?:не\s+буду\s+(?:больше\s+)?отвлекать|удачи\s+с\s+учениками|"
    r"не\s+буду\s+больше\s+беспокоить|если\s+решите\s+попробовать|"
    r"prajem\s+(?:veľa\s+)?úspech\w*|nebudem\s+(?:vás\s+)?(?:viac\s+)?rušiť|"
    r"ak\s+sa\s+rozhodnete\s+skúsiť|veľa\s+úspechov)",
    re.IGNORECASE,
)


def validate_generated_body(body: str, *, kind: str, language: str = "ru") -> None:
    """Fail closed on wrong-language, multi-CTA, or non-sales follow-up copy."""
    if not isinstance(body, str) or not body.strip() or len(body) > 2000:
        raise OperationBlocked("Generated message must contain 1..2000 characters.")
    letters = [char for char in body if char.isalpha()]
    cyrillic = [char for char in letters if "\u0400" <= char <= "\u052f"]
    if language != "ru":
        raise OperationBlocked("Autonomous messages require Russian (language=ru).")
    if len(cyrillic) < 3 or len(cyrillic) / max(len(letters), 1) < 0.6:
        raise OperationBlocked("Generated text does not pass the Russian-language check.")
    if _SLOVAK_MARKER.search(body) or _CZECH_MARKER.search(body):
        raise OperationBlocked("Generated text contains a Slovak or Czech language marker.")
    if _INFORMAL_ADDRESS.search(body):
        raise OperationBlocked("Customer messages must use formal Russian address.")
    if kind == "followup" and _FOLLOWUP_CLOSURE.search(body):
        raise OperationBlocked("A follow-up must continue the sales conversation, not close it.")
    if kind == "followup" and _FOLLOWUP_GREETING.match(body):
        raise OperationBlocked("A follow-up must not repeat a greeting.")
    if body.count("?") > 1:
        raise OperationBlocked("Generated message contains more than one question.")
    if ";" in body:
        raise OperationBlocked("Generated message contains a semicolon.")
    exact_time = re.search(
        r"\b(?:в|к)\s*(?:[01]?\d|2[0-3])"
        r"(?::[0-5]\d|\s*(?:час(?:а|ов)?|ч\b))\b|"
        r"\b(?:[01]?\d|2[0-3]):[0-5]\d\b|"
        r"\bс\s*(?:[01]?\d|2[0-3])\s*(?:до|[-—])\s*(?:[01]?\d|2[0-3])\b",
        body,
        re.IGNORECASE,
    )
    if exact_time:
        raise OperationBlocked("Generated message must not propose an exact time.")
    sentence_limit = 2 if kind == "followup" else 4
    if len(re.findall(r"[.!?](?=\s|$|[)\]])", body)) > sentence_limit:
        raise OperationBlocked(
            f"Generated {kind} contains more than {sentence_limit} sentences."
        )
    is_telegram_handoff = re.search(
        r"(?:в|через)\s+(?:телеграм(?:е|у)?|telegram)(?:\s|[,.;!?]|$)|"
        r"(?:telegram|телеграм\w*).{0,30}username|"
        r"(?:username|юзернейм).{0,30}(?:telegram|телеграм\w*)",
        body,
        re.IGNORECASE,
    )
    if _SCHEDULE_CTA.search(body) and _CONTACT_CTA.search(body) and not is_telegram_handoff:
        raise OperationBlocked("Generated message combines scheduling and contact requests.")


async def send_autonomous_message(
    *, page, store: Store, chat, source_message_id: str,
    source_direction: str, kind: str, body: str,
    expected_account_name: str, language: str = "ru",
    allowed_contact_handle: str | None = None,
) -> dict[str, str]:
    """Send one authorized message; every clicked attempt is single-use."""
    expected_direction = "in" if kind == "reply" else "out" if kind == "followup" else "system" if kind == "chat_welcome" else ""
    if not expected_direction or source_direction != expected_direction:
        raise OperationBlocked("The send candidate does not match its verified source direction.")
    if kind not in {"reply", "followup", "chat_welcome"}:
        raise OperationBlocked("Unsupported autonomous message kind.")
    if kind == "chat_welcome" and (source_message_id or chat.platform_event != "empty_chat_created" or chat.messages or chat.preview_read_state is None):
        raise OperationBlocked("The chat-created welcome lacks a verified empty-chat trigger.")
    if kind != "chat_welcome" and (not chat.messages or chat.messages[-1].message_id != source_message_id):
        raise ReconRequired("The source message is no longer the latest verified conversation event.")
    validate_generated_body(body, kind=kind, language=language)
    handles = _USERNAME_OR_TELEGRAM_LINK.findall(body)
    if handles and (
        not allowed_contact_handle
        or any(handle.casefold() != allowed_contact_handle.casefold() for handle in handles)
    ):
        raise OperationBlocked("Outgoing text may not disclose an unrequested username or Telegram link.")
    if allowed_contact_handle and (
        kind != "reply"
        or not any(handle.casefold() == allowed_contact_handle.casefold() for handle in handles)
    ):
        raise OperationBlocked("The configured contact may be shared only in a requested-contact reply.")
    item = (store.reserve_chat_welcome(chat_id=chat.chat_id, listing_id=chat.listing_id, body=body)
            if kind == "chat_welcome" else store.reserve_autonomous_send(
                chat_id=chat.chat_id, source_message_id=source_message_id, kind=kind, body=body))
    if item["status"] != "pending":
        return {"status": str(item["status"]), "chat_id": chat.chat_id}

    # The thread reader waits for message history, but Avito mounts the footer
    # composer separately. Do not treat that short render gap as a permanent
    # ambiguous send target; wait for the visible composer to settle first.
    try:
        await page.wait_for_function(
            r"""() => {
              const visible = el => {
                const rect = el.getBoundingClientRect();
                const style = getComputedStyle(el);
                return rect.width > 0 && rect.height > 0 &&
                  style.display !== 'none' && style.visibility !== 'hidden';
              };
              const inputs = [...document.querySelectorAll(
                'textarea,input:not([type="hidden"]):not([type="submit"]):not([type="button"]),[contenteditable="true"],[role="textbox"]'
              )].filter(visible);
              const matches = inputs.filter(el => /message|сообщ|написать|ответить/i.test([
                el.getAttribute('data-marker') || '', el.getAttribute('aria-label') || '',
                el.getAttribute('placeholder') || '', el.getAttribute('role') || '',
              ].join(' ')));
              return matches.length === 1;
            }""",
            timeout=8000,
        )
    except Exception:
        LOGGER.warning("send_ui_composer_not_ready")
        raise ReconRequired("The visible message composer did not resolve uniquely after thread load.") from None
    ui = await page.evaluate(_SEND_UI_SNAPSHOT_JS, expected_account_name)
    normalized = normalize_send_ui_snapshot(ui, chat.chat_id)
    if normalized["account_verified"] is not True:
        raise HumanRequired("The visible seller account is not verified for this send.")
    if len(normalized["composer_candidates"]) != 1 or len(normalized["send_button_candidates"]) > 1:
        LOGGER.warning(
            "send_ui_ambiguous composer_count=%d send_button_count=%d input_count=%d button_count=%d",
            len(normalized["composer_candidates"]),
            len(normalized["send_button_candidates"]),
            len(normalized["input_candidates"]),
            len(normalized["button_candidates"]),
        )
        raise ReconRequired("The message composer or send button is ambiguous.")
    before_ids = [message.message_id for message in chat.messages]
    args = {
        "chatId": chat.chat_id,
        "sourceMessageId": source_message_id,
        "sourceDirection": source_direction,
        "expectedAccountName": expected_account_name,
        "body": body,
        "beforeIds": before_ids,
        "kind": kind,
    }
    check = await page.evaluate(_SOURCE_CHECK_JS, args)
    if not check.get("targetMatches") or not check.get("accountVerified"):
        raise HumanRequired("The visible account or target chat changed before the click.")
    if not check.get("latestSourceMatches"):
        raise ReconRequired("The buyer or seller message changed during generation.")
    if check.get("outgoingMatches"):
        raise OperationBlocked("The exact outgoing message already appears in the thread; no retry was attempted.")

    composer = page.locator('[data-avito-worker-target="composer"]')
    if await composer.count() != 1:
        raise ReconRequired("The visible composer changed before use.")
    current = await composer.evaluate(
        "el => ('value' in el ? el.value : (el.innerText || el.textContent || '')).trim()"
    )
    if current and current != body.strip():
        clear_stale_draft = getattr(
            store, "cancel_stale_autonomous_composer_draft", None,
        )
        if not callable(clear_stale_draft) or not clear_stale_draft(
            chat_id=chat.chat_id,
            latest_source_message_id=source_message_id,
            body=current,
        ):
            raise OperationBlocked("The composer contains an unrelated draft; it was left untouched.")
        await composer.fill("")
        current = ""
    if not current:
        try:
            await composer.fill(body)
        except Exception:
            try:
                await composer.fill("")
            except Exception:
                pass
            raise ReconRequired("The visible message composer changed while preparing the exact draft.") from None
    filled = await composer.evaluate(
        "el => ('value' in el ? el.value : (el.innerText || el.textContent || '')).trim()"
    )
    if filled != body.strip():
        try:
            await composer.fill("")
        except Exception:
            pass
        raise ReconRequired("The composer did not preserve the exact generated message.")

    # Avito only mounts/enables its visible send control after the composer has
    # text. Resolve it from the fresh rendered UI after filling, never by a
    # guessed button selector or keyboard shortcut.
    ui_after_fill = await page.evaluate(_SEND_UI_SNAPSHOT_JS, expected_account_name)
    normalized_after_fill = normalize_send_ui_snapshot(ui_after_fill, chat.chat_id)
    if (
        normalized_after_fill["account_verified"] is not True
        or len(normalized_after_fill["composer_candidates"]) != 1
        or len(normalized_after_fill["send_button_candidates"]) != 1
    ):
        try:
            await composer.fill("")
        except Exception:
            pass
        raise ReconRequired("The visible send control did not resolve uniquely after filling.")
    source_after_fill = await page.evaluate(_SOURCE_CHECK_JS, args)
    if (
        not source_after_fill.get("targetMatches")
        or not source_after_fill.get("accountVerified")
    ):
        await composer.fill("")
        raise HumanRequired("The visible account or target chat changed before the click.")
    if not source_after_fill.get("latestSourceMatches"):
        await composer.fill("")
        raise ReconRequired("The buyer or seller message changed during generation.")
    if source_after_fill.get("outgoingMatches"):
        await composer.fill("")
        raise OperationBlocked("The exact outgoing message already appears in the thread; no retry was attempted.")
    send_button = page.locator('[data-avito-worker-target="send"]')
    if await send_button.count() != 1 or not await send_button.is_enabled():
        try:
            await composer.fill("")
        except Exception:
            pass
        raise ReconRequired("The visible send control changed before use.")
    began = (store.begin_chat_welcome(int(item["id"])) if kind == "chat_welcome"
             else store.begin_autonomous_send(int(item["id"])))
    if not began:
        try:
            await composer.fill("")
        except Exception:
            pass
        raise OperationBlocked("The single-use outbox item is no longer pending.")

    phase = "click"
    try:
        # Sending updates this SPA thread without a document navigation. Do not
        # let Playwright wait for a navigation after the one permitted click;
        # the stable outgoing ID check below is the confirmation boundary.
        await send_button.click(timeout=5000, no_wait_after=True)  # one click, never retried
        phase = "visible_confirmation"
        verified = {}
        for _ in range(60):
            verified = await page.evaluate(
                _SOURCE_CHECK_JS,
                {**args, "sourceMessageId": "", "sourceDirection": ""},
            )
            if (
                verified.get("targetMatches") is True
                and verified.get("accountVerified") is True
                and verified.get("outgoingMatches") == 1
                and verified.get("newMessageId")
            ):
                break
            await page.wait_for_timeout(500)
        if verified.get("outgoingMatches") != 1 or not verified.get("newMessageId"):
            raise RuntimeError("The sent message is not uniquely visible with a stable new ID.")
    except asyncio.CancelledError:
        (store.finish_chat_welcome if kind == "chat_welcome" else store.finish_autonomous_send)(int(item["id"]), confirmed=False)
        raise
    except Exception:
        (store.finish_chat_welcome if kind == "chat_welcome" else store.finish_autonomous_send)(int(item["id"]), confirmed=False)
        LOGGER.error("send_confirmation_unknown phase=%s", phase)
        raise OperationBlocked("The send outcome is UNKNOWN. This source message will not be retried.") from None

    sent_message_id = str(verified.get("newMessageId", ""))
    finalized = (store.finish_chat_welcome if kind == "chat_welcome" else store.finish_autonomous_send)(
        int(item["id"]), confirmed=True, sent_message_id=sent_message_id,
    )
    if not finalized:
        raise OperationBlocked("The message is visible but the outbox could not be finalized; do not retry.")
    message_at = str(verified.get("newMessageAt") or "")
    try:
        parsed_at = datetime.fromisoformat(message_at.replace("Z", "+00:00"))
        if parsed_at.tzinfo is None or parsed_at.utcoffset() is None:
            raise ValueError("timezone missing")
        message_at = parsed_at.astimezone(UTC).isoformat()
    except (TypeError, ValueError):
        # The visible stable outgoing ID is the primary send evidence. If Avito
        # omits its timestamp, use the just-confirmed observation time.
        message_at = datetime.now(UTC).isoformat()
    return {"status": "sent", "chat_id": chat.chat_id, "message_id": sent_message_id, "sent_at": message_at}
