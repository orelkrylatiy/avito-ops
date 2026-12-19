"""Browser transport boundary; no Dev API, undocumented request replay or stealth."""

import asyncio
import json
import hashlib
import re
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, Protocol
from urllib.parse import quote, urlparse

from .browser_session import local_cdp_playwright
from .guards import HumanRequired, ReconRequired, cdp_endpoint
from .models import Chat, Message

_CHANNEL_PATH = re.compile(r"^/profile/messenger/channel/[^/?#]+/?$")
_EMPTY_CHAT_CREATED_TEXT = re.compile(
    r"^\s*✏️?\s*пользователь создал чат, но пока ничего не написал\.\s*"
    r"напишите первыми и ускорьте вашу сделку!?\s*$",
    re.IGNORECASE,
)
_RECENT_INBOUND_LOOKBACK = timedelta(hours=6)


def _recent_read_inbound_preview(
    *, date: str, read_state: str | None, sender: str, now: datetime | None = None,
) -> bool:
    """Recover a recently read inbound row after a worker restart."""
    if read_state != "true" or sender != "unknown" or not date:
        return False
    try:
        sent_at = datetime.fromisoformat(date.replace("Z", "+00:00"))
    except ValueError:
        return False
    # Avito's list datetime is timezone-naive but matches the UTC timestamp
    # exposed by the verified thread snapshot on the live account.
    if sent_at.tzinfo is None:
        sent_at = sent_at.replace(tzinfo=UTC)
    age = (now or datetime.now(UTC)) - sent_at.astimezone(UTC)
    return timedelta(0) <= age <= _RECENT_INBOUND_LOOKBACK

_INSTALL_INBOX_OBSERVER_JS = r"""({topRows}) => {
  const root = document.querySelector('[data-marker="channels/list"]');
  if (!root) return {ok: false};
  const snapshot = () => JSON.stringify(
    [...root.querySelectorAll('[data-marker="channels/channelLink"]')]
      .filter((link, index) => index < topRows)
      .map(link => {
        const row = link.querySelector('[data-marker="channels/channel"]') || link;
        const preview = link.querySelector('[data-marker="channels/last-message"]');
        const date = link.querySelector('[data-marker="channels/channel-datetime"]');
        const status = [...link.querySelectorAll('[data-marker]')]
          .map(el => el.getAttribute('data-marker'))
          .filter(name => name === 'icon/messenger-statusRead' || name === 'icon/messenger-statusDelivered');
        return [row.getAttribute('data-id'), row.getAttribute('data-read'),
          date?.getAttribute('datetime') || '', status.join(','), preview?.innerText || ''];
      })
  );
  let state = window.__avitoWorkerInboxObserver;
  if (!state || state.root !== root || state.apiVersion !== 2) {
    state?.observer?.disconnect();
    state = {root, apiVersion: 2, snapshot: '', version: 0, nextWaiterId: 0,
      waiters: new Map(), pending: new Map(), observer: null};
    state.observer = new MutationObserver(() => {
      const current = snapshot();
      if (current === state.snapshot) return;
      state.snapshot = current;
      state.version += 1;
      for (const [id, resolve] of state.waiters.entries()) {
        state.waiters.delete(id);
        state.pending.delete(id);
        resolve('mutation');
      }
    });
    state.observer.observe(root, {
      subtree: true, childList: true, characterData: true, attributes: true,
      attributeFilter: ['data-read', 'datetime', 'class', 'data-marker', 'aria-label']
    });
    window.__avitoWorkerInboxObserver = state;
  }
  // Establish a fresh baseline after the worker's own inspection/navigation.
  state.snapshot = snapshot();
  return {ok: true, version: state.version};
}"""

_START_INBOX_OBSERVER_WAIT_JS = r"""({version}) => {
  const state = window.__avitoWorkerInboxObserver;
  if (!state || state.version > version) return {reason: 'mutation'};
  const id = ++state.nextWaiterId;
  let resolve;
  const promise = new Promise(done => { resolve = done; });
  state.waiters.set(id, resolve);
  state.pending.set(id, promise);
  return {id};
}"""

_AWAIT_INBOX_OBSERVER_WAIT_JS = r"""(id) => {
  const state = window.__avitoWorkerInboxObserver;
  return state?.pending.get(id) || Promise.resolve('cancelled');
}"""

_CANCEL_INBOX_OBSERVER_WAIT_JS = r"""(id) => {
  const state = window.__avitoWorkerInboxObserver;
  const resolve = state?.waiters.get(id);
  if (resolve) {
    state.waiters.delete(id);
    state.pending.delete(id);
    resolve('cancelled');
  }
}"""


def _row_needs_read(
    *, signature: str, previous_signature: str | None, read_state: str | None,
    forced: bool = False, scan_all: bool = False, establishing_baseline: bool = False,
) -> bool:
    if scan_all or forced:
        return True
    if previous_signature is None and establishing_baseline:
        return read_state == "false"
    return previous_signature is None or signature != previous_signature


def _row_signature(row: dict[str, Any]) -> str:
    return hashlib.sha256("\0".join((
        str(row.get("read")), str(row.get("date", "")),
        str(row.get("sender", "unknown")), str(row.get("preview", "")),
    )).encode("utf-8")).hexdigest()


def _is_chat_created_preview(text: object) -> bool:
    if not isinstance(text, str):
        return False
    return bool(_EMPTY_CHAT_CREATED_TEXT.fullmatch(" ".join(text.split())))


def _apply_verified_chat_created_preview(snapshot: dict[str, Any], preview_text: object) -> dict[str, Any]:
    """Use the exact channel preview when Avito renders a blank system text node."""
    if not _is_chat_created_preview(preview_text):
        return snapshot
    messages = snapshot.get("messages")
    if not isinstance(messages, list) or not messages:
        return snapshot
    if not all(
        isinstance(message, dict)
        and message.get("kind") == "platform_system"
        and message.get("source_marker") == "platformMessage/text"
        and not str(message.get("text") or "").strip()
        for message in messages
    ):
        return snapshot
    result = dict(snapshot)
    result["platform_event"] = "empty_chat_created"
    normalized_text = " ".join(str(preview_text).split())
    result["messages"] = [dict(message, text=normalized_text) for message in messages]
    return result


def _valid_timestamp(value: str) -> bool:
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        return False
    return parsed.tzinfo is not None and parsed.utcoffset() is not None


class ChatReader(Protocol):
    async def read_chats(self) -> list[Chat]: ...


class FixtureReader:
    """Offline-only adapter to develop the pipeline without a real Avito account."""

    def __init__(self, path: str | Path):
        self.path = Path(path)

    async def read_chats(self) -> list[Chat]:
        payload = json.loads(self.path.read_text(encoding="utf-8"))
        if set(payload) != {"chats"} or not isinstance(payload["chats"], list):
            raise ValueError("Fixture expects only a chats array")
        result = []
        for raw in payload["chats"]:
            items = tuple(
                Message(
                    message_id=str(m["id"]),
                    direction=m["direction"],
                    text=m["text"],
                    at=str(m.get("at", "")),
                )
                for m in raw["messages"]
            )
            result.append(
                Chat(
                    chat_id=str(raw["id"]),
                    title=str(raw.get("title", "")),
                    listing_id=str(raw.get("listing_id", "")),
                    messages=items,
                )
            )
        return result


def normalize_live_snapshot(snapshot: dict[str, Any]) -> list[Chat]:
    """Convert a complete, explicitly identified empty or fixture-like snapshot."""
    if not isinstance(snapshot, dict):
        raise ReconRequired("Avito returned an unrecognized inbox state.")
    if snapshot.get("origin") != "https://www.avito.ru":
        raise ReconRequired("The active page is not the verified Avito origin.")
    path = snapshot.get("path")
    if not isinstance(path, str) or not (
        path == "/profile/messenger" or _CHANNEL_PATH.fullmatch(path)
    ):
        raise ReconRequired("The active page is not a supported Avito messenger view.")
    if snapshot.get("login_required") or snapshot.get("captcha"):
        raise HumanRequired("Avito requires manual login or security verification.")
    if snapshot.get("account_verified") is not True:
        raise HumanRequired(
            "The visible Avito profile does not match a configured expected account name."
        )
    if snapshot.get("loading") or snapshot.get("inbox_loaded") is not True:
        raise ReconRequired("The Avito inbox has not reached a verified loaded state.")
    if snapshot.get("filter_known") is not True:
        raise ReconRequired("The selected conversation filter could not be verified.")
    if snapshot.get("filtered"):
        raise ReconRequired("A filtered inbox cannot be treated as the complete inbox.")
    if snapshot.get("complete") is not True:
        raise ReconRequired(
            "The visible Avito page does not prove complete conversation coverage. "
            "Opening other chats may mark them read; no partial snapshot was ingested."
        )

    chats = snapshot.get("chats")
    if not isinstance(chats, list):
        raise ReconRequired("The inbox snapshot has no verified conversation list.")
    if not chats and snapshot.get("explicit_empty") is True:
        return []
    if not chats:
        raise ReconRequired("An empty inbox was not explicitly shown by Avito.")

    result: list[Chat] = []
    for raw_chat in chats:
        if not isinstance(raw_chat, dict):
            raise ReconRequired("A conversation row has an unsupported structure.")
        chat_id = raw_chat.get("chat_id")
        messages = raw_chat.get("messages")
        if (
            not isinstance(chat_id, str)
            or not chat_id
            or len(chat_id) > 200
            or any(ord(ch) < 32 for ch in chat_id)
            or not isinstance(messages, list)
        ):
            raise ReconRequired(
                "A conversation is missing its stable identity or messages."
            )
        converted: list[Message] = []
        for raw_message in messages:
            if not isinstance(raw_message, dict):
                raise ReconRequired("A message has an unsupported structure.")
            kind = raw_message.get("kind", "conversation")
            if kind == "platform_system":
                # Only an explicit reader classification backed by the observed
                # platform marker may be discarded. Missing/unknown evidence
                # must not silently turn a customer message into a system event.
                if raw_message.get("source_marker") != "platformMessage/text":
                    raise ReconRequired("A platform event has unverified origin.")
                continue
            if kind != "conversation" or raw_message.get("source_marker") == "platformMessage/text":
                raise ReconRequired("A message has an ambiguous event type.")
            if not all(
                isinstance(raw_message.get(k), str) and raw_message[k]
                for k in ("message_id", "direction", "text", "at")
            ):
                raise ReconRequired(
                    "A message lacks a stable ID, verified direction, timestamp, or text."
                )
            if (
                len(raw_message["message_id"]) > 200
                or len(raw_message["text"]) > 20000
                or any(ord(ch) < 32 for ch in raw_message["message_id"])
                or not _valid_timestamp(raw_message["at"])
            ):
                raise ReconRequired(
                    "A message identity, text, or timestamp is malformed."
                )
            try:
                converted.append(
                    Message(
                        message_id=raw_message["message_id"],
                        direction=raw_message["direction"],
                        text=raw_message["text"],
                        at=raw_message["at"],
                    )
                )
            except ValueError as exc:
                raise ReconRequired(
                    "A message direction or identity is ambiguous."
                ) from exc
        try:
            result.append(
                Chat(
                    chat_id=chat_id,
                    title=str(raw_chat.get("title", "")),
                    listing_id=str(raw_chat.get("listing_id", "")),
                    messages=tuple(converted),
                )
            )
        except ValueError as exc:
            raise ReconRequired(
                "A conversation contains ambiguous message identities."
            ) from exc
    if len({chat.chat_id for chat in result}) != len(result):
        raise ReconRequired("The visible inbox contains duplicate conversation IDs.")
    return result


def normalize_live_thread(snapshot: dict[str, Any]) -> Chat:
    """Normalize one verified, bounded thread snapshot from Avito's rendered UI."""
    if not isinstance(snapshot, dict):
        raise ReconRequired("Avito returned an unrecognized conversation state.")
    if snapshot.get("origin") != "https://www.avito.ru":
        raise ReconRequired("The active page is not the verified Avito origin.")
    if snapshot.get("login_required") or snapshot.get("captcha"):
        raise HumanRequired("Avito requires manual login or security verification.")
    if snapshot.get("account_verified") is not True:
        raise HumanRequired("The visible Avito profile does not match the configured account.")
    if snapshot.get("loading") or snapshot.get("history_loaded") is not True:
        raise ReconRequired("The Avito conversation has not finished loading.")
    if snapshot.get("bounded_window_verified") is not True:
        codes = snapshot.get("coverage_failure_codes", [])
        safe_codes = [
            code for code in codes
            if code in {
                "short_window_with_more_or_unknown_history", "message_root_count_mismatch",
                "participant_count_mismatch", "owner_identity_mismatch", "unknown_event",
                "unsupported_event", "channel_identity_mismatch", "direction_unverified",
                "message_side_mismatch", "deleted_message", "missing_message_identity_or_text",
                "duplicate_message_id", "timestamp_invalid", "message_order_invalid",
                "incoming_on_right", "outgoing_on_left", "message_side_unrecognized",
            }
        ] if isinstance(codes, list) else []
        detail = ",".join(safe_codes) if safe_codes else "unclassified"
        raise ReconRequired(f"The latest-message window is incomplete or could not be verified ({detail}).")
    chat_id = snapshot.get("chat_id")
    title = snapshot.get("listing_title")
    listing_id = snapshot.get("listing_id")
    peer_name = snapshot.get("peer_name", "")
    if not isinstance(peer_name, str) or len(peer_name) > 160:
        peer_name = ""
    else:
        peer_name = peer_name.strip()
    messages = snapshot.get("messages")
    root_count = snapshot.get("root_count")
    if (
        not isinstance(chat_id, str) or not chat_id or len(chat_id) > 200
        or not isinstance(title, str) or not title
        or not isinstance(listing_id, str) or not listing_id
        or not isinstance(messages, list) or type(root_count) is not int
        or root_count != len(messages)
    ):
        raise ReconRequired("The selected conversation is missing its verified identity or message window.")

    if snapshot.get("platform_event") == "empty_chat_created":
        path = snapshot.get("path", "")
        if (
            not _CHANNEL_PATH.fullmatch(path)
            or not messages
            or not all(
                isinstance(event, dict)
                and event.get("kind") == "platform_system"
                and event.get("source_marker") == "platformMessage/text"
                and isinstance(event.get("text"), str)
                and _EMPTY_CHAT_CREATED_TEXT.fullmatch(" ".join(event["text"].split()))
                for event in messages
            )
        ):
            raise ReconRequired("The empty-chat event did not match the verified Avito system marker.")
        return Chat(
            chat_id=chat_id,
            title=title,
            messages=(),
            listing_id=listing_id,
            peer_name=peer_name,
            platform_event="empty_chat_created",
            history_complete=True,
        )
    if not messages:
        raise ReconRequired("The selected conversation has no supported text messages.")

    converted: list[Message] = []
    seen_message_ids: set[str] = set()
    for raw in messages:
        if not isinstance(raw, dict):
            raise ReconRequired("A rendered message has an unsupported structure.")
        kind = raw.get("kind")
        if kind == "platform_system":
            if raw.get("source_marker") != "platformMessage/text":
                raise ReconRequired("A platform event has unverified origin.")
            continue
        if kind == "deleted":
            if (
                raw.get("deleted") is not True
                or raw.get("source_marker")
                or not all(
                    isinstance(raw.get(key), str) and raw[key]
                    for key in ("message_id", "direction", "at")
                )
                or raw.get("direction") not in {"in", "out"}
                or len(raw["message_id"]) > 200
                or not _valid_timestamp(raw["at"])
                or raw.get("channel_matches") is not True
                or raw.get("direction_side_matches") is not True
            ):
                raise ReconRequired("A deleted event lacks verified identity, direction, time, or origin.")
            if raw["message_id"] in seen_message_ids:
                raise ReconRequired("The selected conversation contains duplicate message IDs.")
            seen_message_ids.add(raw["message_id"])
            # Keep its ID/order in live verification, but never store a deleted
            # event in the inbox or expose it to Humanizer context.
            continue
        if kind == "attachment":
            if (
                raw.get("attachment_type") != "image"
                or raw.get("source_marker")
                or raw.get("deleted") is True
                or not all(
                    isinstance(raw.get(key), str) and raw[key]
                    for key in ("message_id", "direction", "at")
                )
                or raw.get("direction") not in {"in", "out"}
                or len(raw["message_id"]) > 200
                or not _valid_timestamp(raw["at"])
                or raw.get("channel_matches") is not True
                or raw.get("direction_side_matches") is not True
            ):
                raise ReconRequired("An image attachment lacks verified identity, direction, time, or origin.")
            if raw["message_id"] in seen_message_ids:
                raise ReconRequired("The selected conversation contains duplicate message IDs.")
            seen_message_ids.add(raw["message_id"])
            converted.append(Message(
                message_id=raw["message_id"], direction=raw["direction"],
                text="[Avito attachment metadata: image; content not inspected]",
                at=raw["at"],
            ))
            continue
        if kind != "conversation" or raw.get("source_marker") == "platformMessage/text":
            raise ReconRequired("A message has an ambiguous event type.")
        if not all(isinstance(raw.get(key), str) and raw[key] for key in ("message_id", "direction", "text", "at")):
            raise ReconRequired("A message lacks a stable ID, verified author, timestamp, or text.")
        if len(raw["message_id"]) > 200 or len(raw["text"]) > 20000 or not _valid_timestamp(raw["at"]):
            raise ReconRequired("A message identity, text, or timestamp is malformed.")
        if raw["message_id"] in seen_message_ids:
            raise ReconRequired("The selected conversation contains duplicate message IDs.")
        seen_message_ids.add(raw["message_id"])
        try:
            converted.append(Message(
                message_id=raw["message_id"], direction=raw["direction"],
                text=raw["text"], at=raw["at"],
            ))
        except ValueError as exc:
            raise ReconRequired("A conversation message could not be normalized safely.") from exc
    if not converted:
        raise ReconRequired("The selected conversation has no supported text messages.")
    try:
        return Chat(
            chat_id=chat_id, title=title, listing_id=listing_id, peer_name=peer_name,
            messages=tuple(converted),
            history_complete=True,
        )
    except ValueError as exc:
        raise ReconRequired("The selected conversation contains ambiguous message identities.") from exc


_LIVE_THREAD_JS = r"""(arg) => {
  const visible = (el) => {
    if (!el) return false;
    const r = el.getBoundingClientRect();
    const s = getComputedStyle(el);
    return r.width > 0 && r.height > 0 && s.display !== 'none' && s.visibility !== 'hidden';
  };
  const marker = (name) => [...document.querySelectorAll('[data-marker]')]
    .find(el => el.getAttribute('data-marker') === name && visible(el));
  const norm = value => String(value || '').replace(/\s+/g, ' ').trim().toLocaleLowerCase();
  const path = location.pathname;
  const route = path.match(/^\/profile\/messenger\/channel\/([^/?#]+)\/?$/);
  const profile = marker('osp-sidebar/tools/profile/name');
  const profileName = profile?.innerText || marker('profile-sidebar-head/avatar')?.title || '';
  const login = /^\/(profile\/login|registration)(\/|$)/.test(path) || !!marker('auth-popup');
  const captcha = [...document.querySelectorAll('[data-marker*="captcha" i],iframe[src*="captcha" i]')].some(visible);
  const history = marker('messagesHistory/list');
  const messageFor = el => {
    const key = Object.keys(el).find(k => k.startsWith('__reactFiber'));
    let fiber = key ? el[key] : null;
    for (let depth = 0; fiber && depth < 16; depth++, fiber = fiber.return) {
      const props = fiber.pendingProps || fiber.memoizedProps;
      if (props && props.message && typeof props.message === 'object') return {message: props.message, props};
    }
    return null;
  };
  const allRoots = history ? [...history.querySelectorAll('[data-marker="message"]')] : [];
  const roots = allRoots;
  let channel = null;
  for (const root of roots) {
    const key = Object.keys(root).find(k => k.startsWith('__reactFiber'));
    let fiber = key ? root[key] : null;
    for (let depth = 0; fiber && depth < 40; depth++, fiber = fiber.return) {
      const props = fiber.pendingProps || fiber.memoizedProps;
      if (props && props.channel && typeof props.channel === 'object') { channel = props.channel; break; }
    }
    if (channel) break;
  }
  const users = channel && Array.isArray(channel.users) ? channel.users : [];
  const owners = users.filter(user => norm(user && user.name) === norm(arg.expectedAccountName));
  const ownerId = owners.length === 1 ? String(owners[0].id) : '';
  const peers = users.filter(user => String(user && user.id) !== ownerId);
  const peerName = peers.length === 1 && typeof peers[0].name === 'string'
    ? peers[0].name.trim() : '';
  let canLoadMore;
  for (const root of roots) {
    const key = Object.keys(root).find(k => k.startsWith('__reactFiber'));
    let fiber = key ? root[key] : null;
    for (let depth = 0; fiber && depth < 40; depth++, fiber = fiber.return) {
      const props = fiber.pendingProps || fiber.memoizedProps;
      if (props && typeof props.canLoadMore === 'boolean') { canLoadMore = props.canLoadMore; break; }
    }
    if (typeof canLoadMore === 'boolean') break;
  }
  const windowRoots = roots.length > 50 ? roots.slice(-50) : roots;
  const messages = windowRoots.map(el => {
    const source = el.querySelector('[data-marker="platformMessage/text"]') ? 'platformMessage/text' : '';
    const found = messageFor(el);
    if (!found) return source ? {
      kind: 'platform_system', source_marker: source,
      text: (el.querySelector('[data-marker="platformMessage/text"]')?.innerText ||
        el.querySelector('[data-marker="platformMessage/text"]')?.textContent ||
        el.innerText || el.textContent || '').trim(),
    } : {kind: 'unknown'};
    const message = found.message;
    const senderId = String(message.fromUid || '');
    const direction = senderId && senderId === ownerId ? 'out'
      : senderId && users.some(user => String(user && user.id) === senderId) ? 'in' : '';
    const side = String(el.className || '').split(/\s+/).some(value => value.startsWith('left-')) ? 'left'
      : String(el.className || '').split(/\s+/).some(value => value.startsWith('right-')) ? 'right' : '';
    const textNode = el.querySelector('[data-marker="messageText"]');
    const rawCreated = Number(message.created);
    let createdMs = rawCreated < 1000000000000 ? rawCreated * 1000 : rawCreated;
    if (rawCreated >= 100000000000000) {
      // Some rendered Avito message objects use a finer-grained tick scale.
      // Accept that only when exactly one candidate matches this message's
      // visible <time datetime> value; magnitude alone is not evidence.
      const uiTime = el.querySelector('time[datetime]');
      const uiMillis = uiTime ? Date.parse(uiTime.getAttribute('datetime') || '') : NaN;
      const candidates = [rawCreated, rawCreated / 1000, rawCreated / 10000, rawCreated / 1e6]
        .filter(value => Number.isFinite(value) && value >= 946684800000 && value <= Date.now() + 86400000);
      const matched = Number.isFinite(uiMillis)
        ? candidates.filter(value => Math.abs(value - uiMillis) <= 120000) : [];
      createdMs = matched.length === 1 ? matched[0] : NaN;
    }
    const at = Number.isFinite(rawCreated) && Number.isFinite(createdMs)
      ? new Date(createdMs).toISOString() : '';
    return {
      kind: source ? 'platform_system' : message.isDeleted === true ? 'deleted'
        : message.type === 'text' ? 'conversation' : message.type === 'image' ? 'attachment' : 'unsupported',
      attachment_type: message.type === 'image' ? 'image' : '',
      source_marker: source,
      message_id: typeof message.id === 'string' ? message.id : '',
      direction,
      side,
      text: textNode ? (textNode.innerText || textNode.textContent || '').trim() : '',
      at,
      channel_matches: String(message.channelId || '') === (route ? decodeURIComponent(route[1]) : ''),
      direction_side_matches: (direction === 'out' && side === 'right') || (direction === 'in' && side === 'left'),
      deleted: message.isDeleted === true,
    };
  });
  const item = marker('header/itemLink');
  const listingTitle = item ? ((item.innerText || '').trim().split(/\r?\n/)[0] || '').trim() : '';
  const now = Date.now();
  const timestampsValid = messages.every(message => {
    if (message.kind === 'platform_system') return true;
    const time = Date.parse(message.at);
    return Number.isFinite(time) && time >= 946684800000 && time <= now + 86400000;
  });
  const timedMessages = messages.filter(message => message.kind !== 'platform_system');
  const monotonic = timedMessages.every((message, index) => index === 0 ||
    Date.parse(timedMessages[index - 1].at) <= Date.parse(message.at));
  const accountVerified = !!arg.expectedAccountName && !!profileName && norm(profileName) === norm(arg.expectedAccountName);
  const chatCreatedOnly = messages.length > 0 && messages.every(message =>
    message.kind === 'platform_system' && message.source_marker === 'platformMessage/text' &&
    /^✏️?\s*пользователь создал чат, но пока ничего не написал\.\s*напишите первыми и ускорьте вашу сделку!?$/iu.test(norm(message.text))
  );
  const boundedWindowVerified = (chatCreatedOnly && accountVerified && !!history && !!route && !!listingTitle)
    || (roots.length > 0
    && (roots.length >= 50 || canLoadMore === false)
    && roots.length === messages.length && users.length === 2 && owners.length === 1
    && messages.every(message => message.kind === 'platform_system'
      ? message.source_marker === 'platformMessage/text'
      : message.kind === 'deleted'
        ? !message.source_marker && message.deleted && message.channel_matches && message.direction
          && message.direction_side_matches && message.message_id
        : message.kind === 'attachment'
          ? !message.source_marker && message.attachment_type === 'image' && !message.deleted
            && message.channel_matches && message.direction && message.direction_side_matches && message.message_id
        : message.kind === 'conversation' && message.channel_matches && message.direction
          && message.direction_side_matches && !message.deleted && message.message_id && message.text)
    && new Set(messages.filter(message => ['conversation', 'deleted', 'attachment'].includes(message.kind)).map(message => message.message_id)).size
      === messages.filter(message => ['conversation', 'deleted', 'attachment'].includes(message.kind)).length
    && timestampsValid && monotonic);
  const coverageFailureCodes = [];
  if (!(roots.length >= 50 || canLoadMore === false)) coverageFailureCodes.push('short_window_with_more_or_unknown_history');
  if (roots.length !== messages.length) coverageFailureCodes.push('message_root_count_mismatch');
  if (users.length !== 2) coverageFailureCodes.push('participant_count_mismatch');
  if (owners.length !== 1) coverageFailureCodes.push('owner_identity_mismatch');
  if (messages.some(message => message.kind === 'unknown')) coverageFailureCodes.push('unknown_event');
  if (messages.some(message => message.kind === 'unsupported')) coverageFailureCodes.push('unsupported_event');
  if (messages.some(message => ['conversation', 'deleted', 'attachment'].includes(message.kind) && !message.channel_matches)) coverageFailureCodes.push('channel_identity_mismatch');
  if (messages.some(message => ['conversation', 'deleted', 'attachment'].includes(message.kind) && !message.direction)) coverageFailureCodes.push('direction_unverified');
  if (messages.some(message => ['conversation', 'deleted', 'attachment'].includes(message.kind) && !message.direction_side_matches)) coverageFailureCodes.push('message_side_mismatch');
  if (messages.some(message => ['conversation', 'deleted', 'attachment'].includes(message.kind) && message.direction === 'in' && message.side === 'right')) coverageFailureCodes.push('incoming_on_right');
  if (messages.some(message => ['conversation', 'deleted', 'attachment'].includes(message.kind) && message.direction === 'out' && message.side === 'left')) coverageFailureCodes.push('outgoing_on_left');
  if (messages.some(message => ['conversation', 'deleted', 'attachment'].includes(message.kind) && !message.side)) coverageFailureCodes.push('message_side_unrecognized');
  if (messages.some(message => message.kind === 'conversation' && (!message.message_id || !message.text))) coverageFailureCodes.push('missing_message_identity_or_text');
  if (new Set(messages.filter(message => ['conversation', 'deleted', 'attachment'].includes(message.kind)).map(message => message.message_id)).size
      !== messages.filter(message => ['conversation', 'deleted', 'attachment'].includes(message.kind)).length) coverageFailureCodes.push('duplicate_message_id');
  if (!timestampsValid) coverageFailureCodes.push('timestamp_invalid');
  if (!monotonic) coverageFailureCodes.push('message_order_invalid');
  return {
    origin: location.origin, path, chat_id: route ? decodeURIComponent(route[1]) : '',
    login_required: login, captcha,
    account_verified: accountVerified,
    loading: [...document.querySelectorAll('[role="progressbar"],[aria-busy="true"],[data-marker*="loading" i]')].some(visible),
    history_loaded: !!history,
    listing_title: listingTitle,
    peer_name: peerName,
    listing_id: arg.listingId,
    root_count: windowRoots.length,
    can_load_more: canLoadMore,
    bounded_window_verified: boundedWindowVerified,
    platform_event: chatCreatedOnly ? 'empty_chat_created' : '',
    coverage_failure_codes: coverageFailureCodes,
    messages,
  };
}"""


_LIVE_SNAPSHOT_JS = r"""(expectedAccountName) => {
  const visible = (el) => {
    if (!el) return false;
    const r = el.getBoundingClientRect();
    const style = getComputedStyle(el);
    const ownBox = r.width > 0 && r.height > 0;
    const childBox = [...el.children].some((child) => child.getClientRects().length > 0);
    return style.display !== 'none' && style.visibility !== 'hidden' && (ownBox || childBox);
  };
  const marker = (name) => [...document.querySelectorAll('[data-marker]')]
    .find((el) => el.getAttribute('data-marker') === name && visible(el));
  const path = location.pathname;
  const authPath = /^\/(profile\/login|registration)(\/|$)/.test(path);
  const captcha = [...document.querySelectorAll(
    '[data-marker*="captcha" i], iframe[src*="captcha" i]'
  )].some(visible);
  const channels = [...document.querySelectorAll('[data-marker="channels/channelLink"]')]
    .filter(visible).map((el) => {
      const href = new URL(el.getAttribute('href') || '', location.href);
      const match = href.pathname.match(/^\/profile\/messenger\/channel\/([^/?#]+)\/?$/);
      return { id: match ? match[1] : '', hasPreview: !!el.querySelector('[data-marker="channels/last-message"]') };
    });
  const history = marker('messagesHistory/list');
  const messageNodes = history
    ? [...history.querySelectorAll('[data-marker="message"]')]
    : [];
  const messageEvidence = messageNodes.map((el) => {
    const directionValue = el.getAttribute('data-direction') || '';
    const direction = directionValue === 'in' || directionValue === 'out' ? directionValue : '';
    const timestamp = el.querySelector('time[datetime]')?.getAttribute('datetime') ||
      el.getAttribute('data-timestamp') || '';
    const messageId = el.getAttribute('data-message-id') || '';
    const hasVerifiedIdentity = !!messageId && !!direction && !!timestamp;
    return {
      messageId,
      direction,
      at: timestamp,
      text: hasVerifiedIdentity
        ? el.querySelector('[data-marker="messageText"]')?.innerText?.trim() || ''
        : '',
      platform: !!el.querySelector('[data-marker="platformMessage/text"]'),
    };
  });
  const filterNodes = [...document.querySelectorAll('[data-marker^="channels-filters/option("]')]
    .filter(visible);
  const filterLabels = filterNodes.map((el) => (el.innerText || '').replace(/\s+/g, ' ').trim().toLocaleLowerCase());
  const expectedFilterLabels = ['важные', 'все объявления', 'непрочитанные'];
  const filterShapeKnown = filterNodes.length === expectedFilterLabels.length &&
    [...filterLabels].sort().every((label, index) => label === expectedFilterLabels[index]);
  const selectedFilters = filterNodes.filter((el) => {
    const control = el.querySelector('input[type="checkbox"], input[type="radio"]');
    return !!control?.checked || el.getAttribute('aria-pressed') === 'true' ||
      el.getAttribute('aria-selected') === 'true' || el.getAttribute('aria-checked') === 'true';
  });
  const list = marker('channels/list');
  const inbox = marker('desktop-messenger');
  const explicitEmpty = !!inbox && [...inbox.querySelectorAll('[data-marker]')]
    .some((el) => visible(el) && /(?:empty|no-results|no-chats)/i.test(el.getAttribute('data-marker') || ''));
  const loading = [...document.querySelectorAll(
    '[role="progressbar"], [aria-busy="true"], [data-marker*="loading" i]'
  )].some(visible);
  const username = marker('header/username-button');
  const activeProfileName = marker('osp-sidebar/tools/profile/name');
  const activeProfileLabel = activeProfileName?.innerText || marker('profile-sidebar-head/avatar')?.title || '';
  const normalizeName = (value) => (value || '').replace(/\s+/g, ' ').trim().toLocaleLowerCase();
  const accountVerified = !!expectedAccountName && !!activeProfileLabel &&
    normalizeName(activeProfileLabel) === normalizeName(expectedAccountName);
  const isThreadView = /^\/profile\/messenger\/channel\/[^/?#]+\/?$/.test(path);
  const filterKnown = isThreadView || filterShapeKnown;
  const rowsHaveStableIds = channels.length > 0 && channels.every((row) => !!row.id);
  const messagesHaveIdentity = messageEvidence.length > 0 && messageEvidence.every((m) =>
    m.messageId && m.direction && m.at && (m.text || m.platform)
  );
  const verifiedEmptyInbox = path === '/profile/messenger' && !!inbox && !!list &&
    filterKnown && !loading && channels.length === 0 && explicitEmpty;
  // Avito's current list exposes only conversation previews; it does not expose
  // all message histories without opening each chat. Never infer completeness.
  return {
    origin: location.origin,
    path,
    login_required: authPath || !!marker('auth-popup'),
    captcha,
    account_visible: !!username && !!activeProfileName,
    account_verified: accountVerified,
    inbox_loaded: !!inbox && !loading,
    loading,
    filter_known: filterKnown,
    filtered: !isThreadView && selectedFilters.length > 0,
    explicit_empty: explicitEmpty,
    channel_count: channels.length,
    rows_have_stable_ids: rowsHaveStableIds,
    message_count: messageEvidence.length,
    messages_have_identity: messagesHaveIdentity,
    // Non-empty coverage is intentionally unproven for the current UI: the
    // list has previews, and opening every chat may mark it read.
    complete: verifiedEmptyInbox,
    chats: [],
  };
}"""


class LiveCDPReader:
    """Read a bounded, exact-route conversation window from the owner browser."""

    def __init__(
        self, url: str, expected_account_name: str | None = None,
        listings: dict | None = None, chat_handler=None, max_dialogs: int = 50,
        max_list_rows: int = 50, watch_top_rows: int = 10,
    ):
        self.url = cdp_endpoint(url)
        self.expected_account_name = (
            expected_account_name.strip() if expected_account_name else ""
        )
        self.listings = listings or {}
        self.chat_handler = chat_handler
        if type(max_dialogs) is not int or not 1 <= max_dialogs <= 50:
            raise ValueError("max_dialogs must be between 1 and 50")
        if type(max_list_rows) is not int or not 1 <= max_list_rows <= 50:
            raise ValueError("max_list_rows must be between 1 and 50")
        if type(watch_top_rows) is not int or not 1 <= watch_top_rows <= 50:
            raise ValueError("watch_top_rows must be between 1 and 50")
        self.max_dialogs = max_dialogs
        self.max_list_rows = max_list_rows
        self.watch_top_rows = watch_top_rows
        self.last_scan_stats: dict[str, int] = {}
        self._row_signatures: dict[str, str] = {}
        self.force_chat_ids: set[str] = set()
        self.force_chat_listing_ids: dict[str, str] = {}
        self.force_chat_preview: dict[str, tuple[str, bool | None, str]] = {}
        self.scan_all_routes = False
        self._baseline_established = False

    async def probe(self) -> dict[str, object]:
        try:
            from playwright.async_api import Error as PlaywrightError
        except ImportError as exc:
            raise RuntimeError(
                "Install optional browser dependency: pip install -e '.[browser]'"
            ) from exc
        async with local_cdp_playwright() as pw:
            try:
                browser = await pw.chromium.connect_over_cdp(self.url, timeout=10000)
            except PlaywrightError:
                raise ReconRequired(
                    "Chrome CDP is unavailable; check the local endpoint and proxy settings."
                ) from None
            try:
                pages = [p for c in browser.contexts for p in c.pages]
                # Never dump page content, cookies, headers, or private messages.
                count = sum(
                    urlparse(p.url).hostname in ("avito.ru", "www.avito.ru")
                    for p in pages
                )
                return {"cdp_reachable": True, "avito_tabs": count}
            finally:
                await browser.close()

    async def read_chats(self) -> list[Chat]:
        try:
            from playwright.async_api import Error as PlaywrightError
        except ImportError as exc:
            raise RuntimeError(
                "Install optional browser dependency: pip install -e '.[browser]'"
            ) from exc
        async with local_cdp_playwright() as pw:
            try:
                browser = await pw.chromium.connect_over_cdp(self.url, timeout=10000)
            except PlaywrightError:
                raise ReconRequired(
                    "Chrome CDP is unavailable; check the local endpoint and proxy settings."
                ) from None
            try:
                pages = [page for context in browser.contexts for page in context.pages]
                avito_pages = [
                    page
                    for page in pages
                    if urlparse(page.url).scheme == "https"
                    and urlparse(page.url).hostname in {"avito.ru", "www.avito.ru"}
                ]
                # The inbox is the worker's entry point. Leave owner-opened
                # conversation tabs untouched and never mistake them for an
                # ambiguous inbox; all routed reads happen from this unique list tab.
                messenger_pages = [
                    page for page in avito_pages
                    if urlparse(page.url).path.rstrip("/") == "/profile/messenger"
                ]
                if len(messenger_pages) != 1:
                    raise ReconRequired(
                        "Expected exactly one Messenger inbox tab in the dedicated Chrome profile."
                    )
                page = messenger_pages[0]
                parsed = urlparse(page.url)
                if parsed.netloc != "www.avito.ru" or not (
                    parsed.path == "/profile/messenger"
                    or _CHANNEL_PATH.fullmatch(parsed.path)
                ):
                    raise ReconRequired(
                        "Open the Avito messenger inbox in the authorized Chrome tab first."
                    )
                try:
                    if _CHANNEL_PATH.fullmatch(parsed.path):
                        snapshot = await self._thread_snapshot(page, "")
                        listing = self._route_for_title(snapshot.get("listing_title", ""))
                        if listing is None:
                            raise ReconRequired("The open conversation has no unique enabled Slovak listing route.")
                        snapshot["listing_id"] = listing.id
                        from .dialog_routing import normalize_listing_title
                        if normalize_listing_title(snapshot.get("listing_title", "")) not in {
                            normalize_listing_title(title) for title in (listing.name, *listing.aliases)
                        }:
                            raise ReconRequired("The conversation header changed after route verification.")
                        return [normalize_live_thread(snapshot)]
                    return await self._read_routed_threads(page)
                except PlaywrightError:
                    raise ReconRequired(
                        "The messenger DOM could not be inspected; no snapshot was ingested."
                    ) from None
            finally:
                await browser.close()

    async def wait_for_inbox_change(self, timeout_seconds: int = 60) -> str:
        """Wake on a top-row DOM mutation; retain a bounded periodic fallback."""
        if type(timeout_seconds) is not int or timeout_seconds < 1:
            raise ValueError("timeout_seconds must be a positive integer")
        try:
            from playwright.async_api import Error as PlaywrightError
        except ImportError as exc:
            raise RuntimeError("Install optional browser dependency: pip install -e '.[browser]'") from exc
        async with local_cdp_playwright() as pw:
            try:
                browser = await pw.chromium.connect_over_cdp(self.url, timeout=10000)
            except PlaywrightError:
                raise ReconRequired("Chrome CDP is unavailable while waiting for inbox activity.") from None
            try:
                pages = [page for context in browser.contexts for page in context.pages]
                inboxes = [
                    page for page in pages
                    if urlparse(page.url).scheme == "https"
                    and urlparse(page.url).netloc == "www.avito.ru"
                    and urlparse(page.url).path.rstrip("/") == "/profile/messenger"
                ]
                if len(inboxes) != 1:
                    raise ReconRequired("Expected exactly one Avito Messenger inbox while waiting.")
                page = inboxes[0]
                state = await page.evaluate(_LIVE_SNAPSHOT_JS, self.expected_account_name)
                if state.get("account_verified") is not True:
                    raise HumanRequired("The visible Avito profile does not match the configured account.")
                if state.get("login_required") or state.get("captcha"):
                    raise HumanRequired("Avito requires manual login or security verification.")
                observer = await page.evaluate(
                    _INSTALL_INBOX_OBSERVER_JS, {"topRows": self.watch_top_rows}
                )
                if observer.get("ok") is not True:
                    raise ReconRequired("The Avito inbox list DOM is unavailable for observation.")
                waiter = await page.evaluate(
                    _START_INBOX_OBSERVER_WAIT_JS, {"version": observer["version"]}
                )
                if waiter.get("reason"):
                    return str(waiter["reason"])
                pending = asyncio.create_task(
                    page.evaluate(_AWAIT_INBOX_OBSERVER_WAIT_JS, waiter["id"])
                )
                done, _ = await asyncio.wait({pending}, timeout=timeout_seconds)
                if pending in done:
                    return await pending
                await page.evaluate(_CANCEL_INBOX_OBSERVER_WAIT_JS, waiter["id"])
                await pending
                return "timeout"
            finally:
                await browser.close()

    def _route_for_title(self, title: str):
        from .listing_config import route_listing_by_title

        return route_listing_by_title(self.listings, title)

    async def _read_routed_threads(self, page) -> list[Chat]:
        """Walk the virtualized inbox and open only exact enabled listing routes."""
        from .dialog_routing import _MARK_ROUTE_TARGET_JS

        try:
            from playwright.async_api import Error as PlaywrightError
        except ImportError as exc:
            raise RuntimeError("Install optional browser dependency: pip install -e '.[browser]'") from exc

        # The channel list can retain a virtualized mid-list scroll position
        # across worker restarts. Return it to the newest conversations before
        # observing rows, or new messages near the top can remain invisible.
        await page.evaluate(r"""() => {
          const root = document.querySelector('[data-marker="channels/list"]');
          if (!root) return false;
          const descendants = [...root.querySelectorAll('*')];
          let node = root;
          const ancestors = [];
          while (node && node !== document.body) { ancestors.push(node); node = node.parentElement; }
          const candidates = [...descendants, ...ancestors];
          const scrollable = candidates.find(el => {
            const style = getComputedStyle(el);
            return el.scrollHeight > el.clientHeight + 1 &&
              (style.overflowY === 'auto' || style.overflowY === 'scroll');
          });
          if (scrollable && scrollable.scrollTop !== 0) {
            scrollable.scrollTop = 0;
            scrollable.dispatchEvent(new Event('scroll', {bubbles: true}));
          }
          return true;
        }""")
        await page.wait_for_timeout(250)
        # Verify the inbox before any click. Route reads are then driven by row
        # metadata changes and unread state among the newest channels.
        state = await page.evaluate(_LIVE_SNAPSHOT_JS, self.expected_account_name)
        if state.get("account_verified") is not True:
            raise HumanRequired("The visible Avito profile does not match the configured account.")
        if state.get("login_required") or state.get("captcha"):
            raise HumanRequired("Avito requires manual login or security verification.")
        if (
            state.get("origin") != "https://www.avito.ru"
            or state.get("path") != "/profile/messenger"
            or state.get("inbox_loaded") is not True
            or state.get("filter_known") is not True
            or state.get("filtered") is True
        ):
            raise ReconRequired("The Avito inbox is not fully loaded or has an active filter.")

        results: dict[str, Chat] = {}
        routed_any = False
        observed_row_ids: set[str] = set()
        eligible_row_ids: set[str] = set()
        attempted_dialog_ids: set[str] = set()
        unread_signals = changed_signals = unchanged_rows = 0
        unverified_threads = 0
        unverified_reasons: dict[str, int] = {}
        row_budget_reached = False
        for _ in range(1):
            rows = await page.evaluate(r"""({topRows, forcedIds}) => [...document.querySelectorAll('[data-marker="channels/channelLink"]')]
              .map(link => {
                const path = new URL(link.getAttribute('href') || '', location.href).pathname;
                const match = path.match(/^\/profile\/messenger\/channel\/([^/?#]+)\/?$/);
                const row = link.querySelector('[data-marker="channels/channel"]') || link;
                const status = [...link.querySelectorAll('[data-marker]')].map(el => el.getAttribute('data-marker'));
                const preview = link.querySelector('[data-marker="channels/last-message"]');
                return {
                  id: match ? match[1] : '',
                  rowId: row.getAttribute('data-id') || '',
                  title: link.querySelector('[data-marker="channels/item-title"]')?.innerText?.replace(/\s+/g, ' ').trim() || '',
                  read: row.getAttribute('data-read'),
                  date: link.querySelector('[data-marker="channels/channel-datetime"]')?.getAttribute('datetime') || '',
                  sender: status.some(x => x === 'icon/messenger-statusRead' || x === 'icon/messenger-statusDelivered') ? 'seller' : 'unknown',
                  preview: preview?.innerText || '',
                };
              }).filter(row => row.id && row.rowId === row.id && row.title)
              .filter((row, index) => index < topRows || forcedIds.includes(row.id))""",
                {
                    "topRows": self.max_list_rows if self.scan_all_routes else self.watch_top_rows,
                    "forcedIds": sorted(self.force_chat_ids),
                },
            )
            for row in rows:
                if row["id"] not in observed_row_ids:
                    if len(observed_row_ids) >= self.max_list_rows:
                        row_budget_reached = True
                        break
                    observed_row_ids.add(row["id"])
                listing = self._route_for_title(row["title"])
                if listing is None:
                    continue
                eligible_row_ids.add(row["id"])
                recent_read_inbound = (
                    not self._baseline_established
                    and _recent_read_inbound_preview(
                        date=str(row.get("date") or ""),
                        read_state=row.get("read"),
                        sender=str(row.get("sender") or "unknown"),
                    )
                )
                signature = _row_signature(row)
                previous_signature = self._row_signatures.get(row["id"])
                self._row_signatures[row["id"]] = signature
                signature_changed = previous_signature is not None and signature != previous_signature
                chat_created_preview = _is_chat_created_preview(row.get("preview"))
                if row.get("read") == "false" and (previous_signature is None or signature_changed):
                    unread_signals += 1
                elif signature_changed:
                    changed_signals += 1
                if not _row_needs_read(
                    signature=signature, previous_signature=previous_signature,
                    read_state=row.get("read"),
                    forced=(
                        row["id"] in self.force_chat_ids
                        or chat_created_preview or recent_read_inbound
                    ),
                    scan_all=self.scan_all_routes,
                    establishing_baseline=not self._baseline_established,
                ):
                    unchanged_rows += 1
                    continue
                if chat_created_preview:
                    # The exact, verified system preview can already be read
                    # because inspection opened it. Route that single event by
                    # its stable channel ID and verify the full thread there.
                    self.force_chat_ids.add(row["id"])
                    self.force_chat_listing_ids[row["id"]] = listing.id
                    read_state = row.get("read")
                    self.force_chat_preview[row["id"]] = (
                        str(row.get("date") or ""),
                        None if read_state not in {"true", "false"} else read_state == "false",
                        str(row.get("preview") or ""),
                    )
                    continue
                if (
                    row["id"] in self.force_chat_ids or chat_created_preview
                    or recent_read_inbound
                ) and row.get("read") != "false":
                    changed_signals += 1
                if row["id"] in attempted_dialog_ids:
                    continue
                if len(attempted_dialog_ids) >= self.max_dialogs:
                    break
                attempted_dialog_ids.add(row["id"])
                routed_any = True
                target_state = await page.evaluate(
                    _MARK_ROUTE_TARGET_JS,
                    {"chatId": row["id"], "expectedAccountName": self.expected_account_name},
                )
                if target_state.get("status") != "ready":
                    raise ReconRequired("A routed Slovak conversation row changed before it could be opened.")
                target = page.locator('[data-avito-worker-route-target="selected"]')
                if await target.count() != 1:
                    raise ReconRequired("The selected Slovak conversation row is ambiguous.")
                stage = "click"
                try:
                    # Messenger switches conversations with client-side routing.
                    # Waiting for a full navigation here can time out after the
                    # click already opened the channel, so wait on the verified
                    # route and thread markers below instead.
                    await target.click(timeout=5000, no_wait_after=True)
                    stage = "wait_for_thread"
                    await page.wait_for_function(
                        """(id) => {
                          const history = document.querySelector('[data-marker="messagesHistory/list"]');
                          const roots = history ? [...history.querySelectorAll('[data-marker="message"]')] : [];
                          const eventsReady = roots.length > 0 && roots.every(root => {
                            const marker = root.querySelector('[data-marker="platformMessage/text"]');
                            return !marker || !!(marker.innerText || marker.textContent || root.innerText || root.textContent || '').trim();
                          });
                          return location.origin === 'https://www.avito.ru' &&
                            location.pathname === '/profile/messenger/channel/' + id && eventsReady;
                        }""",
                        arg=row["id"], timeout=15000,
                    )
                    stage = "read_thread"
                    snapshot = await self._thread_snapshot(page, listing.id)
                    from .dialog_routing import normalize_listing_title
                    if normalize_listing_title(snapshot.get("listing_title", "")) not in {
                        normalize_listing_title(title) for title in (listing.name, *listing.aliases)
                    }:
                        raise ReconRequired("The selected conversation header does not match its exact listing route.")
                    chat = normalize_live_thread(snapshot)
                    chat = replace(
                        chat,
                        preview_at=str(row.get("date") or ""),
                        preview_read_state=(row.get("read") == "false"),
                    )
                    results[row["id"]] = chat
                    if self.chat_handler is not None:
                        await self.chat_handler(page, chat, listing)
                except ReconRequired as exc:
                    # Keep scanning other exact routes, but never pass this
                    # conversation to ingestion, generation, or the sender.
                    unverified_threads += 1
                    reason = str(exc)
                    unverified_reasons[reason] = unverified_reasons.get(reason, 0) + 1
                except PlaywrightError:
                    raise ReconRequired(
                        "A routed Slovak conversation failed during "
                        f"{stage}; no partial messages were returned."
                    ) from None
                finally:
                    if _CHANNEL_PATH.fullmatch(urlparse(page.url).path):
                        try:
                            await page.go_back(wait_until="domcontentloaded")
                            await page.wait_for_function(
                                "location.origin === 'https://www.avito.ru' && location.pathname === '/profile/messenger' && !!document.querySelector('[data-marker=\"channels/list\"]')",
                                timeout=12000,
                            )
                            fresh_row = await page.evaluate(r"""(chatId) => {
                              const link = [...document.querySelectorAll('[data-marker="channels/channelLink"]')]
                                .find(el => (new URL(el.getAttribute('href') || '', location.href).pathname.match(
                                  /^\/profile\/messenger\/channel\/([^/?#]+)\/?$/) || [])[1] === chatId);
                              if (!link) return null;
                              const row = link.querySelector('[data-marker="channels/channel"]') || link;
                              const status = [...link.querySelectorAll('[data-marker]')].map(el => el.getAttribute('data-marker'));
                              return {
                                read: row.getAttribute('data-read'),
                                date: link.querySelector('[data-marker="channels/channel-datetime"]')?.getAttribute('datetime') || '',
                                sender: status.some(x => x === 'icon/messenger-statusRead' || x === 'icon/messenger-statusDelivered') ? 'seller' : 'unknown',
                                preview: link.querySelector('[data-marker="channels/last-message"]')?.innerText || '',
                              };
                            }""", row["id"])
                            if fresh_row:
                                self._row_signatures[row["id"]] = _row_signature(fresh_row)
                        except PlaywrightError:
                            raise ReconRequired("Could not return to the verified inbox after reading a conversation.") from None
            break

        # A due follow-up can belong to a chat outside Avito's currently
        # rendered list window. Read that exact verified channel route directly
        # in a temporary page, then recheck its listing header and full bounded
        # message window before handing it to the sender.
        missing_forced_ids = self.force_chat_ids - set(results)
        for chat_id in sorted(missing_forced_ids):
            if len(attempted_dialog_ids) >= self.max_dialogs:
                row_budget_reached = True
                break
            listing_id = self.force_chat_listing_ids.get(chat_id)
            listing = self.listings.get(listing_id) if listing_id else None
            if listing is None or listing.id != listing_id or not listing.enabled:
                continue
            attempted_dialog_ids.add(chat_id)
            routed_any = True
            target_page = await page.context.new_page()
            try:
                target_url = (
                    "https://www.avito.ru/profile/messenger/channel/"
                    + quote(chat_id, safe="~._-")
                )
                await target_page.goto(target_url, wait_until="commit", timeout=15000)
                await target_page.wait_for_function(
                    """() => {
                      const history = document.querySelector('[data-marker="messagesHistory/list"]');
                      const roots = history ? [...history.querySelectorAll('[data-marker="message"]')] : [];
                      const eventsReady = roots.length > 0 && roots.every(root => {
                        const marker = root.querySelector('[data-marker="platformMessage/text"]');
                        return !marker || !!(marker.innerText || marker.textContent || root.innerText || root.textContent || '').trim();
                      });
                      return location.origin === 'https://www.avito.ru' &&
                        location.pathname.startsWith('/profile/messenger/channel/') && eventsReady;
                    }""",
                    timeout=15000,
                )
                snapshot = await self._thread_snapshot(target_page, listing.id)
                from .dialog_routing import normalize_listing_title
                if normalize_listing_title(snapshot.get("listing_title", "")) not in {
                    normalize_listing_title(title) for title in (listing.name, *listing.aliases)
                }:
                    raise ReconRequired(
                        "The forced conversation header does not match its verified listing route."
                    )
                preview = self.force_chat_preview.get(chat_id)
                if preview is not None:
                    snapshot = _apply_verified_chat_created_preview(snapshot, preview[2])
                chat = normalize_live_thread(snapshot)
                if chat.chat_id != chat_id or chat.listing_id != listing.id:
                    raise ReconRequired("The forced conversation identity changed during its read.")
                if preview is not None:
                    chat = replace(
                        chat, preview_at=preview[0], preview_read_state=preview[1],
                    )
                results[chat_id] = chat
                if self.chat_handler is not None:
                    await self.chat_handler(target_page, chat, listing)
            except ReconRequired as exc:
                unverified_threads += 1
                reason = str(exc)
                unverified_reasons[reason] = unverified_reasons.get(reason, 0) + 1
            except PlaywrightError:
                raise ReconRequired(
                    "A due conversation failed during exact-route reading; no partial messages were returned."
                ) from None
            finally:
                await target_page.close()

        self._baseline_established = True

        self.last_scan_stats = {
            "scroll_steps": 0,
            "unique_rows_seen": len(observed_row_ids),
            "eligible_slovak_rows_seen": len(eligible_row_ids),
            "dialogs_attempted": len(attempted_dialog_ids),
            "unread_signals": unread_signals,
            "changed_signals": changed_signals,
            "unchanged_rows_skipped": unchanged_rows,
            "routed_threads_read": len(results),
            "unverified_threads": unverified_threads,
            "unverified_reasons": unverified_reasons,
            "max_list_rows": self.max_list_rows,
            "watch_top_rows": self.watch_top_rows,
            "row_budget_reached": row_budget_reached,
        }

        if not routed_any:
            # A bounded, verified scan with no matching Slovak rows is a valid
            # no-op; the caller must not interpret it as global inbox emptiness.
            return []
        if not results:
            raise ReconRequired("No exact Slovak conversation route passed message verification.")
        if unverified_threads:
            import logging

            logging.getLogger("avito_worker.reader").warning(
                "routed_thread_verification_failed count=%d reasons=%s",
                unverified_threads, unverified_reasons,
            )
        return list(results.values())

    async def _thread_snapshot(self, page, listing_id: str) -> dict[str, Any]:
        """Load only enough older history to prove a recent window of at most 50."""
        try:
            from playwright.async_api import Error as PlaywrightError
        except ImportError as exc:
            raise RuntimeError("Install optional browser dependency: pip install -e '.[browser]'") from exc
        arg = {"expectedAccountName": self.expected_account_name, "listingId": listing_id}
        snapshot: dict[str, Any] = {}
        previous_count = -1
        stagnant_passes = 0
        for _ in range(12):
            for attempt in range(4):
                try:
                    snapshot = await page.evaluate(_LIVE_THREAD_JS, arg)
                    break
                except PlaywrightError as exc:
                    if attempt == 3:
                        reason = str(exc).lower()
                        category = (
                            "context_replaced" if "execution context was destroyed" in reason
                            else "frame_detached" if "frame was detached" in reason
                            else "target_closed" if "target closed" in reason
                            else "browser_read_error"
                        )
                        raise ReconRequired(
                            "The conversation DOM kept changing during a read-only "
                            f"snapshot ({category})."
                        ) from None
                    await page.wait_for_timeout(350)
            if snapshot.get("bounded_window_verified") is True:
                return snapshot
            count = snapshot.get("root_count", 0)
            # Avito mounts the history container before its messages arrive.
            # Do not mistake this transient state for an empty conversation.
            if count == 0 and snapshot.get("history_loaded") is True:
                await page.wait_for_timeout(350)
                continue
            if type(count) is not int or count < 0 or count >= 50:
                return snapshot
            if snapshot.get("can_load_more") is not True:
                return snapshot
            if count <= previous_count:
                stagnant_passes += 1
            else:
                stagnant_passes = 0
            if stagnant_passes >= 2:
                return snapshot
            previous_count = count
            history = page.locator('[data-marker="messagesHistory/list"]')
            if await history.count() != 1:
                return snapshot
            await history.evaluate("el => { el.scrollTop = 0; el.dispatchEvent(new Event('scroll', {bubbles:true})); }")
            await page.wait_for_timeout(350)
        return snapshot


# Preserve the CLI's established import while exposing the explicit adapter name.
CDPReader = LiveCDPReader
