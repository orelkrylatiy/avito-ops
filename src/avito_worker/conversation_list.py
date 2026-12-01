"""Conservative read-only observation of Avito's conversation list."""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime
from typing import Any
from urllib.parse import urlparse

from .browser_session import local_cdp_playwright
from .guards import HumanRequired, ReconRequired, cdp_endpoint

_CHANNEL_ROUTE = re.compile(r"^/profile/messenger/channel/([^/?#]+)/?$")
_SELLER_LAST_MARKERS = {"icon/messenger-statusRead", "icon/messenger-statusDelivered"}


@dataclass(frozen=True)
class ConversationPreview:
    """Metadata visible in a list row; deliberately contains no message body."""

    channel_id: str
    peer_title_present: bool
    item_title_present: bool
    preview_present: bool
    preview_at: str
    read_state: bool | None
    last_sender: str
    incoming_unread: bool = False
    item_title: str = ""


def normalize_conversation_rows(snapshot: dict[str, Any]) -> list[ConversationPreview]:
    """Validate stable channel identities and preserve unknown row semantics."""
    if snapshot.get("origin") != "https://www.avito.ru" or snapshot.get("path") != "/profile/messenger":
        raise ReconRequired("The active page is not the Avito conversation list.")
    if snapshot.get("account_verified") is not True:
        raise HumanRequired("The visible Avito profile does not match the configured account.")
    if snapshot.get("login_required") or snapshot.get("captcha"):
        raise HumanRequired("Avito requires manual login or security verification.")
    if snapshot.get("inbox_loaded") is not True or snapshot.get("loading"):
        raise ReconRequired("The Avito conversation list is not fully rendered.")
    if snapshot.get("filter_known") is not True or snapshot.get("filtered"):
        raise ReconRequired("The selected conversation filter is unknown or active.")
    rows = snapshot.get("rows")
    if not isinstance(rows, list):
        raise ReconRequired("The conversation list has an unsupported structure.")
    if not rows and snapshot.get("explicit_empty") is not True:
        raise ReconRequired("An empty conversation list was not explicitly shown by Avito.")
    result: list[ConversationPreview] = []
    for row in rows:
        if not isinstance(row, dict):
            raise ReconRequired("A conversation row has an unsupported structure.")
        channel_id = row.get("channel_id")
        if not isinstance(channel_id, str) or not channel_id or len(channel_id) > 200:
            raise ReconRequired("A conversation row lacks a stable channel ID.")
        if any(ord(char) < 32 for char in channel_id):
            raise ReconRequired("A conversation row has a malformed channel ID.")
        if row.get("identity_matches") is not True:
            raise ReconRequired("The channel route and row identity do not agree.")
        read_state = row.get("read_state")
        if read_state not in (True, False, None):
            raise ReconRequired("A conversation row has an unknown read-state value.")
        preview_at = row.get("preview_at", "")
        if preview_at:
            try:
                datetime.fromisoformat(preview_at.replace("Z", "+00:00"))
            except (TypeError, ValueError):
                raise ReconRequired("A conversation preview timestamp is malformed.") from None
        sender = row.get("last_sender")
        if sender not in ("seller", "unknown"):
            raise ReconRequired("The conversation row has ambiguous sender evidence.")
        item_title = row.get("item_title", "")
        if not isinstance(item_title, str) or len(item_title) > 500:
            raise ReconRequired("The conversation row has an invalid listing title.")
        incoming_unread = (
            read_state is False
            and row.get("unread_indicator") is True
            and sender == "unknown"
            and row.get("preview_present") is True
        )
        result.append(
            ConversationPreview(
                channel_id=channel_id,
                peer_title_present=bool(row.get("peer_title_present")),
                item_title_present=bool(row.get("item_title_present")),
                preview_present=bool(row.get("preview_present")),
                preview_at=preview_at,
                read_state=read_state,
                last_sender=sender,
                incoming_unread=incoming_unread,
                item_title=item_title.strip(),
            )
        )
    ids = [row.channel_id for row in result]
    if len(ids) != len(set(ids)):
        raise ReconRequired("The visible conversation list contains duplicate channel IDs.")
    return result


_LIST_SNAPSHOT_JS = r"""(expectedAccountName) => {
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
  const normalizeName = (value) => (value || '').replace(/\s+/g, ' ').trim().toLocaleLowerCase();
  const profile = marker('osp-sidebar/tools/profile/name');
  const profileName = profile?.innerText || marker('profile-sidebar-head/avatar')?.getAttribute('title') || '';
  const filters = [...document.querySelectorAll('[data-marker^="channels-filters/option("]')].filter(visible);
  const labels = filters.map((el) => (el.innerText || '').replace(/\s+/g, ' ').trim().toLocaleLowerCase()).sort();
  const knownLabels = ['важные', 'все объявления', 'непрочитанные'].sort();
  const filterKnown = labels.length === knownLabels.length && labels.every((x, i) => x === knownLabels[i]);
  const filtered = filters.some((el) => {
    const control = el.querySelector('input[type="checkbox"], input[type="radio"]');
    return !!control?.checked || el.getAttribute('aria-pressed') === 'true' || el.getAttribute('aria-selected') === 'true' || el.getAttribute('aria-checked') === 'true';
  });
  const inbox = marker('desktop-messenger');
  const list = marker('channels/list');
  const authPath = /^\/(profile\/login|registration)(\/|$)/.test(location.pathname);
  const captcha = [...document.querySelectorAll('[data-marker*="captcha" i], iframe[src*="captcha" i]')].some(visible);
  const explicitEmpty = !!inbox && [...inbox.querySelectorAll('[data-marker]')]
    .some((el) => visible(el) && /(?:empty|no-results|no-chats)/i.test(el.getAttribute('data-marker') || ''));
  const loading = [...document.querySelectorAll('[role="progressbar"], [aria-busy="true"], [data-marker*="loading" i]')].some(visible);
  const rows = [...document.querySelectorAll('[data-marker="channels/channelLink"]')].filter(visible).map((link) => {
    const path = new URL(link.getAttribute('href') || '', location.href).pathname;
    const match = path.match(/^\/profile\/messenger\/channel\/([^/?#]+)\/?$/);
    const row = link.querySelector('[data-marker="channels/channel"]') || link;
    const rowId = row.getAttribute('data-id');
    const rawRead = row.getAttribute('data-read');
    const status = [...link.querySelectorAll('[data-marker]')].map((el) => el.getAttribute('data-marker'));
    const preview = link.querySelector('[data-marker="channels/last-message"]');
    const previewNodes = preview ? [preview, ...preview.querySelectorAll('*')] : [];
    const unreadIndicator = previewNodes.some((el) =>
      String(el.className || '').split(/\s+/).some((name) => name.startsWith('message_unread'))
    );
    return {
      channel_id: match ? match[1] : '',
      identity_matches: !!match && !!rowId && rowId === match[1],
      peer_title_present: !!link.querySelector('[data-marker="channels/user-title"]'),
      item_title_present: !!link.querySelector('[data-marker="channels/item-title"]'),
      item_title: link.querySelector('[data-marker="channels/item-title"]')?.innerText?.replace(/\s+/g, ' ').trim() || '',
      preview_present: !!preview,
      unread_indicator: unreadIndicator,
      preview_at: link.querySelector('[data-marker="channels/channel-datetime"]')?.getAttribute('datetime') || '',
      read_state: rawRead === 'true' ? true : rawRead === 'false' ? false : null,
      last_sender: status.some((x) => x === 'icon/messenger-statusRead' || x === 'icon/messenger-statusDelivered') ? 'seller' : 'unknown'
    };
  });
  return {
    origin: location.origin, path: location.pathname,
    account_verified: !!expectedAccountName && !!profileName && normalizeName(profileName) === normalizeName(expectedAccountName),
    login_required: authPath || !!marker('auth-popup'), captcha, explicit_empty: explicitEmpty,
    inbox_loaded: !!inbox && !!list && !loading, loading,
    filter_known: filterKnown, filtered, rows
  };
}"""


class ConversationListReader:
    """Observe visible rows only; never opens a chat or claims full-list coverage."""

    def __init__(self, url: str, expected_account_name: str | None = None):
        self.url = cdp_endpoint(url)
        self.expected_account_name = expected_account_name.strip() if expected_account_name else ""

    async def read_rows(self) -> list[ConversationPreview]:
        try:
            from playwright.async_api import Error as PlaywrightError
        except ImportError as exc:
            raise RuntimeError("Install optional browser dependency: pip install -e '.[browser]'") from exc
        async with local_cdp_playwright() as pw:
            try:
                browser = await pw.chromium.connect_over_cdp(self.url, timeout=10000)
            except PlaywrightError:
                raise ReconRequired("Chrome CDP is unavailable; check the local endpoint.") from None
            try:
                pages = [p for c in browser.contexts for p in c.pages]
                avito_pages = [p for p in pages if urlparse(p.url).hostname in {"avito.ru", "www.avito.ru"}]
                if len(avito_pages) != 1:
                    raise ReconRequired("Expected exactly one Avito tab in the configured Chrome profile.")
                page = avito_pages[0]
                original_scroll = await page.evaluate("() => window.scrollY")
                collected: dict[str, ConversationPreview] = {}
                stable_bottom_passes = 0
                try:
                    # Avito lazily appends old rows as the page scrolls. This uses
                    # ordinary page scrolling only; it never focuses or opens rows.
                    # A previous session may already be at the bottom. Merely
                    # scrolling to the same position would not trigger lazy load.
                    await page.evaluate("() => window.scrollTo({top: 0, behavior: 'instant'})")
                    await page.wait_for_timeout(300)
                    for _ in range(100):
                        snapshot = await page.evaluate(
                            _LIST_SNAPSHOT_JS, self.expected_account_name
                        )
                        current = normalize_conversation_rows(snapshot)
                        unseen = {row.channel_id for row in current} - collected.keys()
                        for row in current:
                            collected[row.channel_id] = row
                        stable_bottom_passes = 0 if unseen else stable_bottom_passes + 1
                        if stable_bottom_passes >= 2:
                            break
                        await page.evaluate(
                            "() => window.scrollTo({top: document.documentElement.scrollHeight, behavior: 'instant'})"
                        )
                        await page.wait_for_timeout(1250)
                    else:
                        raise ReconRequired(
                            "The conversation list kept loading; a stable sweep was not reached."
                        )
                finally:
                    await page.evaluate(
                        "(y) => window.scrollTo({top: y, behavior: 'instant'})",
                        original_scroll,
                    )
                return list(collected.values())
            finally:
                await browser.close()
