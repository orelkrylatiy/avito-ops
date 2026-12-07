"""Read the displayed ad title from an explicitly selected Avito dialog."""

from __future__ import annotations

import re
from urllib.parse import urlparse

from .browser_session import local_cdp_playwright, verify_configured_chrome_profile
from .guards import HumanRequired, ReconRequired, cdp_endpoint
from .listing_config import (
    match_effective_listing_title,
    matching_listings_for_title,
    normalize_listing_title,
)

_CHANNEL_ROUTE = re.compile(r"^/profile/messenger/channel/([^/?#]+)/?$")


class ListingTitleUnavailable(ReconRequired):
    """The selected thread loaded, but Avito did not show one ad title."""

_MARK_ROUTE_TARGET_JS = r"""(arg) => {
  const visible = (el) => {
    const rect = el.getBoundingClientRect();
    const style = getComputedStyle(el);
    const ownBox = rect.width > 0 && rect.height > 0;
    const childBox = [...el.children].some((child) => child.getClientRects().length > 0);
    return (ownBox || childBox) && style.display !== 'none' && style.visibility !== 'hidden';
  };
  const marker = (name) => [...document.querySelectorAll('[data-marker]')]
    .find((el) => el.getAttribute('data-marker') === name && visible(el));
  const normalize = (value) => (value || '').replace(/\s+/g, ' ').trim().toLocaleLowerCase();
  const profile = marker('osp-sidebar/tools/profile/name');
  const profileName = profile?.innerText || marker('profile-sidebar-head/avatar')?.getAttribute('title') || '';
  const login = /^\/(profile\/login|registration)(\/|$)/.test(location.pathname) || !!marker('auth-popup');
  const captcha = [...document.querySelectorAll('[data-marker*="captcha" i], iframe[src*="captcha" i]')].some(visible);
  const loading = [...document.querySelectorAll('[role="progressbar"], [aria-busy="true"], [data-marker*="loading" i]')].some(visible);
  const inbox = marker('desktop-messenger');
  const list = marker('channels/list');
  const filters = [...document.querySelectorAll('[data-marker^="channels-filters/option("]')].filter(visible);
  const labels = filters.map((el) => normalize(el.innerText)).sort();
  const expectedLabels = ['важные', 'все объявления', 'непрочитанные'].sort();
  const filterKnown = labels.length === expectedLabels.length && labels.every((x, i) => x === expectedLabels[i]);
  const filtered = filters.some((el) => {
    const control = el.querySelector('input[type="checkbox"], input[type="radio"]');
    return !!control?.checked || el.getAttribute('aria-pressed') === 'true' ||
      el.getAttribute('aria-selected') === 'true' || el.getAttribute('aria-checked') === 'true';
  });
  document.querySelectorAll('[data-avito-worker-route-target]').forEach((el) =>
    el.removeAttribute('data-avito-worker-route-target')
  );
  const rows = [...document.querySelectorAll('[data-marker="channels/channelLink"]')].filter((link) => {
    const match = new URL(link.getAttribute('href') || '', location.href).pathname.match(/^\/profile\/messenger\/channel\/([^/?#]+)\/?$/);
    const row = link.querySelector('[data-marker="channels/channel"]');
    return !!match && match[1] === arg.chatId && row?.getAttribute('data-id') === arg.chatId;
  });
  if (location.origin !== 'https://www.avito.ru') return {status: 'wrong_origin'};
  if (login || captcha) return {status: 'manual_auth_required'};
  if (normalize(profileName) !== normalize(arg.expectedAccountName)) return {status: 'account_mismatch'};
  if (location.pathname !== '/profile/messenger' || !inbox || !list || loading) return {status: 'list_not_loaded'};
  if (!filterKnown || filtered) return {status: 'filter_unknown_or_active'};
  if (rows.length !== 1) return {status: rows.length ? 'duplicate_channel' : 'channel_not_visible'};
  rows[0].setAttribute('data-avito-worker-route-target', 'selected');
  return {status: 'ready'};
}"""

_DIALOG_TITLE_SNAPSHOT_JS = r"""(arg) => {
  const visible = (el) => {
    if (!el) return false;
    const rect = el.getBoundingClientRect();
    const style = getComputedStyle(el);
    return rect.width > 0 && rect.height > 0 &&
      style.display !== 'none' && style.visibility !== 'hidden';
  };
  const marker = (name) => [...document.querySelectorAll('[data-marker]')]
    .find((el) => el.getAttribute('data-marker') === name && visible(el));
  const normalize = (value) => (value || '').replace(/\s+/g, ' ').trim().toLocaleLowerCase();
  const profile = marker('osp-sidebar/tools/profile/name');
  const profileName = profile?.innerText || marker('profile-sidebar-head/avatar')?.getAttribute('title') || '';
  const authPath = /^\/(profile\/login|registration)(\/|$)/.test(location.pathname);
  const login = authPath || !!marker('auth-popup');
  const captcha = [...document.querySelectorAll('[data-marker*="captcha" i], iframe[src*="captcha" i]')].some(visible);
  const loading = [...document.querySelectorAll('[role="progressbar"], [aria-busy="true"], [data-marker*="loading" i]')].some(visible);
  const history = marker('messagesHistory/list');
  const match = location.pathname.match(/^\/profile\/messenger\/channel\/([^/?#]+)\/?$/);
  const item = marker('header/itemLink');
  const title = item ? ((item.innerText || '').trim().split(/\r?\n/)[0] || '').trim() : '';
  return {
    origin: location.origin,
    path: location.pathname,
    chat_id: match ? match[1] : '',
    account_verified: !!arg.expectedAccountName && !!profile &&
      normalize(profileName) === normalize(arg.expectedAccountName),
    login_required: login,
    captcha,
    loading,
    history_loaded: !!history && !loading,
    item_title_present: !!item,
    item_title: title
  };
}"""


def normalize_dialog_title_snapshot(snapshot: dict, expected_chat_id: str) -> str:
    """Fail closed unless the selected account/thread exposes one ad title."""
    if not isinstance(snapshot, dict):
        raise ReconRequired("Avito returned an unrecognized dialog-title state.")
    if snapshot.get("login_required") or snapshot.get("captcha"):
        raise HumanRequired("Avito requires manual login or security verification.")
    if snapshot.get("origin") != "https://www.avito.ru":
        raise ReconRequired("The active page is not the expected Avito origin.")
    path = snapshot.get("path", "")
    match = _CHANNEL_ROUTE.fullmatch(path) if isinstance(path, str) else None
    if not match or snapshot.get("chat_id") != expected_chat_id or match.group(1) != expected_chat_id:
        raise ReconRequired("The visible dialog does not match the selected channel.")
    if snapshot.get("account_verified") is not True:
        raise HumanRequired("The visible Avito seller account is not verified.")
    if snapshot.get("loading") or snapshot.get("history_loaded") is not True:
        raise ReconRequired("The selected dialog has not finished loading.")
    title = snapshot.get("item_title")
    if snapshot.get("item_title_present") is not True or not isinstance(title, str):
        raise ListingTitleUnavailable("Avito did not expose a listing title in the dialog header.")
    title = title.strip()
    if not title or len(title) > 500 or "\n" in title or "\r" in title:
        raise ListingTitleUnavailable("The dialog listing title is empty or ambiguous.")
    return title


class DialogListingTitleReader:
    """Open one visible list row and read only its ad-title header.

    Opening a conversation can mark it read. Callers must keep this separate
    from the passive list observer and serialize all access to the Chrome/DB.
    """

    def __init__(
        self,
        cdp_url: str,
        expected_account_name: str,
        user_data_dir: str | None,
        profile_directory: str | None,
    ):
        self.url = cdp_endpoint(cdp_url)
        self.expected_account_name = expected_account_name.strip()
        self.user_data_dir = user_data_dir
        self.profile_directory = profile_directory

    async def read_title(self, chat_id: str) -> str:
        if not self.expected_account_name:
            raise HumanRequired("Configure the expected Avito seller account name.")
        verify_configured_chrome_profile(self.user_data_dir, self.profile_directory, self.url)
        try:
            from playwright.async_api import Error as PlaywrightError
        except ImportError as exc:
            raise RuntimeError("Install the optional browser dependency: pip install -e '.[browser]'") from exc

        async with local_cdp_playwright() as playwright:
            try:
                browser = await playwright.chromium.connect_over_cdp(self.url, timeout=10000)
            except PlaywrightError:
                raise ReconRequired("Configured Work Chrome CDP is unavailable.") from None
            page = None
            try:
                avito_pages = [
                    page for context in browser.contexts for page in context.pages
                    if urlparse(page.url).hostname in {"avito.ru", "www.avito.ru"}
                ]
                if len(avito_pages) != 1:
                    raise ReconRequired("Leave exactly one Avito tab open for dialog routing.")
                page = avito_pages[0]
                state = await page.evaluate(
                    _MARK_ROUTE_TARGET_JS,
                    {"chatId": chat_id, "expectedAccountName": self.expected_account_name},
                )
                status = state.get("status") if isinstance(state, dict) else None
                if status == "manual_auth_required":
                    raise HumanRequired("Avito requires manual login or security verification.")
                if status == "account_mismatch":
                    raise HumanRequired("The visible Avito seller account does not match configuration.")
                if status != "ready":
                    raise ReconRequired(f"The selected channel is not safely openable ({status or 'unknown'}).")
                target = page.locator('[data-avito-worker-route-target="selected"]')
                if await target.count() != 1:
                    raise ReconRequired("The selected channel row changed before it was opened.")
                await target.click()
                try:
                    await page.wait_for_function(
                        """(arg) => {
                          const match = location.pathname.match(/^\\/profile\\/messenger\\/channel\\/([^/?#]+)\\/?$/);
                          return location.origin === 'https://www.avito.ru' && match &&
                            match[1] === arg.chatId &&
                            [...document.querySelectorAll('[data-marker]')].some(el =>
                              el.getAttribute('data-marker') === 'messagesHistory/list');
                        }""",
                        arg={"chatId": chat_id},
                        timeout=15000,
                    )
                    snapshot = await page.evaluate(
                        _DIALOG_TITLE_SNAPSHOT_JS,
                        arg={"expectedAccountName": self.expected_account_name},
                    )
                    title = normalize_dialog_title_snapshot(snapshot, chat_id)
                    await page.go_back(wait_until="domcontentloaded")
                    await page.wait_for_function(
                        """(arg) => {
                          const profile = [...document.querySelectorAll('[data-marker]')]
                            .find(el => el.getAttribute('data-marker') === 'osp-sidebar/tools/profile/name');
                          return location.origin === 'https://www.avito.ru' &&
                            location.pathname === '/profile/messenger' &&
                            !!document.querySelector('[data-marker="channels/list"]') && profile &&
                            (profile.innerText || '').replace(/\\s+/g, ' ').trim().toLocaleLowerCase() ===
                            arg.expectedAccountName.replace(/\\s+/g, ' ').trim().toLocaleLowerCase();
                        }""",
                        arg={"expectedAccountName": self.expected_account_name},
                        timeout=15000,
                    )
                    return title
                except PlaywrightError:
                    raise ReconRequired("The selected dialog did not reach a verified loaded state.") from None
            finally:
                if page is not None and _CHANNEL_ROUTE.fullmatch(urlparse(page.url).path):
                    try:
                        await page.go_back(wait_until="domcontentloaded")
                        await page.wait_for_function(
                            "location.origin==='https://www.avito.ru' && location.pathname==='/profile/messenger'",
                            timeout=10000,
                        )
                    except Exception:
                        pass
                await browser.close()


async def scan_dialog_listing_routes(
    *, store, rows, listings, title_reader: DialogListingTitleReader,
    limit: int = 25, max_age_days: int = 30, recheck_all: bool = False,
) -> dict[str, int]:
    """Resolve unmapped/stale channels by opening their UI dialog titles.

    This is intentionally separate from the passive conversation-list reader.
    Opening a dialog can mark it read; callers must invoke this explicit route
    scan, serialize it with all other Chrome/SQLite users, and expose that
    side-effect in their operator UI.
    """
    if type(limit) is not int or limit < 1 or limit > 100:
        raise ValueError("routing limit must be between 1 and 100")
    if type(max_age_days) is not int or max_age_days < 0:
        raise ValueError("route refresh age must be a non-negative integer")
    selected = []
    cached_skipped = 0
    for row in rows:
        cached = store.channel_listing_route(row.channel_id)
        stale = store.listing_route_needs_refresh(
            row.channel_id, row.item_title or None, max_age_days=max_age_days
        )
        if cached is not None and not recheck_all and not stale:
            # Local aliases, enablement and persona configuration can change
            # without an Avito title change. Re-resolve the trusted cached
            # header locally; no browser click is needed for that update.
            matches = matching_listings_for_title(listings, cached["display_title"])
            listing = match_effective_listing_title(listings, cached["display_title"])
            if matches and listing is None:
                listing_id, status = None, "ambiguous"
            elif not matches:
                listing_id, status = None, "manual_review"
            else:
                listing_id = listing.id
                status = "matched" if listing.enabled else "disabled"
            if (cached["listing_id"], cached["status"]) != (listing_id, status):
                store.save_channel_listing_route(
                    chat_id=row.channel_id, listing_id=listing_id,
                    display_title=cached["display_title"], status=status,
                )
            cached_skipped += 1
        elif recheck_all or stale:
            selected.append(row)
        else:
            cached_skipped += 1
    batch = selected[:limit]
    counts = {
        "visible_rows": len(rows), "opened_dialogs": 0,
        "routed": 0, "disabled": 0, "manual_review": 0,
        "ambiguous": 0, "cached_skipped": cached_skipped,
        "remaining": max(0, len(selected) - len(batch)),
        "unread_or_unknown_rows_may_be_marked_read": sum(row.read_state is not True for row in batch),
    }
    for row in batch:
        try:
            title = await title_reader.read_title(row.channel_id)
        except ListingTitleUnavailable:
            counts["opened_dialogs"] += 1
            store.save_channel_listing_route(
                chat_id=row.channel_id,
                listing_id=None,
                display_title=row.item_title,
                status="manual_review",
            )
            counts["manual_review"] += 1
            continue
        counts["opened_dialogs"] += 1
        list_title = normalize_listing_title(row.item_title)
        dialog_title = normalize_listing_title(title)
        if list_title and list_title != dialog_title:
            store.save_channel_listing_route(
                chat_id=row.channel_id, listing_id=None,
                display_title=title, status="manual_review",
            )
            counts["manual_review"] += 1
            continue
        matches = matching_listings_for_title(listings, title)
        listing = match_effective_listing_title(listings, title)
        if matches and listing is None:
            store.save_channel_listing_route(
                chat_id=row.channel_id, listing_id=None,
                display_title=title, status="ambiguous",
            )
            counts["ambiguous"] += 1
        elif not matches:
            store.save_channel_listing_route(
                chat_id=row.channel_id, listing_id=None,
                display_title=title, status="manual_review",
            )
            counts["manual_review"] += 1
        else:
            status = "matched" if listing.enabled else "disabled"
            store.save_channel_listing_route(
                chat_id=row.channel_id, listing_id=listing.id,
                display_title=title, status=status,
            )
            counts["routed" if listing.enabled else "disabled"] += 1
    return counts
