"""Browser transport boundary; no Dev API, undocumented request replay or stealth."""

import json
import re
from datetime import datetime
from pathlib import Path
from typing import Any, Protocol
from urllib.parse import urlparse

from .browser_session import local_cdp_playwright
from .guards import HumanRequired, ReconRequired, cdp_endpoint
from .models import Chat, Message

_CHANNEL_PATH = re.compile(r"^/profile/messenger/channel/[^/?#]+/?$")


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
    """Convert only a complete, explicitly identified DOM snapshot.

    This deliberately does not manufacture message IDs from text, timestamps,
    DOM order, or a list position. Avito's currently observed message nodes do
    not expose a stable message ID, direction, or timestamp, so the live reader
    raises ``ReconRequired`` before returning an incomplete inbox.
    """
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
  const normalizeName = (value) => (value || '').replace(/\s+/g, ' ').trim().toLocaleLowerCase();
  const accountVerified = !!expectedAccountName && !!activeProfileName &&
    normalizeName(activeProfileName.innerText) === normalizeName(expectedAccountName);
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
    """Read-only live adapter; currently fails closed on Avito's DOM contract."""

    def __init__(self, url: str, expected_account_name: str | None = None):
        self.url = cdp_endpoint(url)
        self.expected_account_name = (
            expected_account_name.strip() if expected_account_name else ""
        )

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
                if len(avito_pages) != 1:
                    raise ReconRequired(
                        "Expected exactly one Avito tab in the dedicated Chrome profile."
                    )
                page = avito_pages[0]
                parsed = urlparse(page.url)
                if parsed.netloc != "www.avito.ru" or not (
                    parsed.path == "/profile/messenger"
                    or _CHANNEL_PATH.fullmatch(parsed.path)
                ):
                    raise ReconRequired(
                        "Open the Avito messenger inbox in the authorized Chrome tab first."
                    )
                try:
                    snapshot = await page.evaluate(
                        _LIVE_SNAPSHOT_JS, self.expected_account_name
                    )
                except PlaywrightError:
                    raise ReconRequired(
                        "The messenger DOM could not be inspected; no snapshot was ingested."
                    ) from None
                return normalize_live_snapshot(snapshot)
            finally:
                await browser.close()


# Preserve the CLI's established import while exposing the explicit adapter name.
CDPReader = LiveCDPReader
