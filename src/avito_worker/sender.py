"""Manual, one-shot UI test sender. No autonomous reply path is provided."""

from __future__ import annotations

import asyncio
import re
from contextlib import asynccontextmanager
from urllib.parse import quote, urlparse

from .browser_session import local_cdp_playwright, verify_configured_chrome_profile
from .guards import HumanRequired, OperationBlocked, ReconRequired, cdp_endpoint, guarded_send
from .store import Store

_CHAT_ID = re.compile(r"^[A-Za-z0-9_~-]{1,200}$")
_CHANNEL_PATH = re.compile(r"^/profile/messenger/channel/([^/?#]+)/?$")

_SEND_UI_SNAPSHOT_JS = r"""(expectedAccountName) => {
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
  const profileFallback = marker('profile-sidebar-head/avatar');
  const profileName = profile?.innerText || profileFallback?.getAttribute('title') || '';
  const authPath = /^\/(profile\/login|registration)(\/|$)/.test(location.pathname);
  const captcha = [...document.querySelectorAll('[data-marker*="captcha" i], iframe[src*="captcha" i]')].some(visible);
  const loading = [...document.querySelectorAll('[role="progressbar"], [aria-busy="true"], [data-marker*="loading" i]')].some(visible);
  const match = location.pathname.match(/^\/profile\/messenger\/channel\/([^/?#]+)\/?$/);
  const chatId = match ? decodeURIComponent(match[1]) : '';
  const inputSelector = 'textarea,input:not([type="hidden"]):not([type="submit"]):not([type="button"]),[contenteditable="true"],[role="textbox"]';
  const inputs = [...document.querySelectorAll(inputSelector)].filter(visible);
  const inputMeta = (el) => ({
    tag: el.tagName.toLowerCase(),
    marker: el.getAttribute('data-marker') || '',
    aria_label: el.getAttribute('aria-label') || '',
    placeholder: el.getAttribute('placeholder') || '',
    role: el.getAttribute('role') || '',
    contenteditable: el.getAttribute('contenteditable') === 'true'
  });
  const composerPattern = /message|сообщ|написать|ответить/i;
  const composerCandidates = inputs.filter((el) => {
    const m = inputMeta(el);
    return composerPattern.test([m.marker, m.aria_label, m.placeholder, m.role].join(' '));
  });
  const buttonSelector = 'button,[role="button"]';
  const buttons = [...document.querySelectorAll(buttonSelector)].filter(visible);
  const buttonMeta = (el) => ({
    tag: el.tagName.toLowerCase(),
    marker: el.getAttribute('data-marker') || '',
    aria_label: el.getAttribute('aria-label') || '',
    title: el.getAttribute('title') || '',
    text: (el.innerText || '').replace(/\s+/g, ' ').trim().slice(0, 60)
  });
  const sendPattern = /^(отправить|send)(\s+(сообщение|message))?$/i;
  const sendCandidates = buttons.filter((el) => {
    const m = buttonMeta(el);
    return [m.aria_label, m.title, m.text].some((value) => sendPattern.test(value.trim())) || /send|отправ/i.test(m.marker);
  });
  if (composerCandidates.length === 1) composerCandidates[0].setAttribute('data-avito-worker-target', 'composer');
  if (sendCandidates.length === 1) sendCandidates[0].setAttribute('data-avito-worker-target', 'send');
  return {
    origin: location.origin,
    path: location.pathname,
    chat_id: chatId,
    login_required: authPath || !!marker('auth-popup'),
    captcha,
    loading,
    account_verified: !!expectedAccountName && !!profileName &&
      normalize(profileName) === normalize(expectedAccountName),
    history_loaded: !!marker('messagesHistory/list'),
    composer_candidates: composerCandidates.slice(0, 10).map(inputMeta),
    input_candidates: inputs.slice(0, 10).map(inputMeta),
    send_button_candidates: sendCandidates.slice(0, 10).map(buttonMeta),
    button_candidates: buttons.slice(0, 20).map(buttonMeta)
  };
}"""


def _validate_chat_id(chat_id: str) -> None:
    if not isinstance(chat_id, str) or not _CHAT_ID.fullmatch(chat_id):
        raise ValueError("Chat ID must contain only letters, digits, underscore or hyphen")


def normalize_send_ui_snapshot(snapshot: dict, expected_chat_id: str) -> dict:
    """Validate target/account/thread state without assuming composer selectors."""
    if not isinstance(snapshot, dict):
        raise ReconRequired("Avito returned an unrecognized send-test page state.")
    if snapshot.get("origin") != "https://www.avito.ru":
        raise ReconRequired("The active page is not the expected Avito origin.")
    path = snapshot.get("path", "")
    match = _CHANNEL_PATH.fullmatch(path) if isinstance(path, str) else None
    if snapshot.get("login_required") or snapshot.get("captcha"):
        raise HumanRequired("Avito requires manual login or security verification.")
    if not match or snapshot.get("chat_id") != expected_chat_id:
        raise ReconRequired("The visible conversation does not match the requested test chat.")
    if snapshot.get("account_verified") is not True:
        raise HumanRequired("The visible seller account does not match AVITO_EXPECTED_ACCOUNT_NAME.")
    if snapshot.get("loading") or snapshot.get("history_loaded") is not True:
        raise ReconRequired("The conversation history has not reached a verified loaded state.")
    list_fields = ("composer_candidates", "input_candidates", "send_button_candidates", "button_candidates")
    if any(not isinstance(snapshot.get(key, []), list) for key in list_fields):
        raise ReconRequired("Avito returned an unsupported composer/button snapshot.")
    return {
        "chat_id": expected_chat_id,
        "account_verified": True,
        "history_loaded": True,
        "composer_candidates": snapshot.get("composer_candidates", []),
        "input_candidates": snapshot.get("input_candidates", []),
        "send_button_candidates": snapshot.get("send_button_candidates", []),
        "button_candidates": snapshot.get("button_candidates", []),
    }


@asynccontextmanager
async def _target_chat_page(
    cdp_url: str,
    chat_id: str,
    expected_account_name: str,
    user_data_dir: str | None,
    profile_directory: str | None,
):
    _validate_chat_id(chat_id)
    if not expected_account_name or not expected_account_name.strip():
        raise HumanRequired("Set AVITO_EXPECTED_ACCOUNT_NAME in the private environment.")
    endpoint = cdp_endpoint(cdp_url)
    verify_configured_chrome_profile(user_data_dir, profile_directory, endpoint)
    async with local_cdp_playwright() as playwright:
        from playwright.async_api import Error as PlaywrightError

        try:
            browser = await playwright.chromium.connect_over_cdp(endpoint, timeout=10000)
        except PlaywrightError:
            raise ReconRequired("Configured Work Chrome CDP is unavailable.") from None
        page = None
        created_page = False
        try:
            pages = [
                candidate for context in browser.contexts for candidate in context.pages
                if urlparse(candidate.url).hostname in {"avito.ru", "www.avito.ru"}
            ]
            if len(pages) > 1:
                raise ReconRequired("Leave exactly one Avito tab open for the test sender.")
            if pages:
                page = pages[0]
            elif browser.contexts:
                page = await browser.contexts[0].new_page()
                created_page = True
            else:
                raise ReconRequired("Configured Chrome has no browser context.")
            target_url = f"https://www.avito.ru/profile/messenger/channel/{quote(chat_id, safe='')}"
            if page.url != target_url:
                try:
                    await page.goto(target_url, wait_until="domcontentloaded", timeout=30000)
                except PlaywrightError:
                    raise ReconRequired("Could not open the explicitly selected test conversation.") from None
            try:
                await page.wait_for_load_state("domcontentloaded", timeout=10000)
                await page.wait_for_function(
                    r"""() => {
                      const path = location.pathname;
                      const login = /^\/(profile\/login|registration)(\/|$)/.test(path) ||
                        !!document.querySelector('[data-marker="auth-popup"]');
                      const captcha = [...document.querySelectorAll(
                        '[data-marker*="captcha" i], iframe[src*="captcha" i]'
                      )].some(el => {
                        const rect = el.getBoundingClientRect();
                        const style = getComputedStyle(el);
                        return rect.width > 0 && rect.height > 0 &&
                          style.display !== 'none' && style.visibility !== 'hidden';
                      });
                      const history = [...document.querySelectorAll('[data-marker]')].some(el =>
                        el.getAttribute('data-marker') === 'messagesHistory/list'
                      );
                      return login || captcha || history;
                    }""",
                    timeout=15000,
                )
                snapshot = await page.evaluate(_SEND_UI_SNAPSHOT_JS, expected_account_name)
            except PlaywrightError:
                raise ReconRequired("The test conversation did not reach a verified loaded state.") from None
            normalized = normalize_send_ui_snapshot(snapshot, chat_id)
            yield page, normalized
        finally:
            # Do not close the owner's CDP-attached browser. The Playwright
            # context disconnects the client on exit; close only our own new tab.
            if created_page and page is not None:
                try:
                    await page.close()
                except PlaywrightError:
                    pass


async def inspect_send_ui(
    cdp_url: str,
    chat_id: str,
    expected_account_name: str,
    user_data_dir: str | None,
    profile_directory: str | None,
) -> dict:
    """Inspect candidate composer/button labels only; never types or sends."""
    async with _target_chat_page(
        cdp_url, chat_id, expected_account_name, user_data_dir, profile_directory
    ) as (_page, snapshot):
        return {
            "status": "inspect_only",
            "chat_id": snapshot["chat_id"],
            "account_verified": snapshot["account_verified"],
            "history_loaded": snapshot["history_loaded"],
            "composer_candidates": snapshot["composer_candidates"],
            "input_candidates": snapshot["input_candidates"],
            "send_button_candidates": snapshot["send_button_candidates"],
            "button_candidates": snapshot["button_candidates"],
            "sent": False,
        }


async def send_one_test_message(
    *,
    store: Store,
    cdp_url: str,
    chat_id: str,
    allowlisted_chat_id: str,
    expected_account_name: str,
    user_data_dir: str | None,
    profile_directory: str | None,
    body: str,
    confirmation: str,
) -> dict:
    """Send one manually reviewed test message; uncertain attempts are never retried."""
    _validate_chat_id(chat_id)
    if not allowlisted_chat_id or allowlisted_chat_id != chat_id:
        raise OperationBlocked("The requested conversation is not the configured test-chat allowlist")
    if not isinstance(body, str) or not body.strip() or len(body) > 2000:
        raise OperationBlocked("Test message must contain 1..2000 characters")
    async with _target_chat_page(
        cdp_url, chat_id, expected_account_name, user_data_dir, profile_directory
    ) as (page, snapshot):
        composers = snapshot["composer_candidates"]
        buttons = snapshot["send_button_candidates"]
        if len(composers) != 1 or len(buttons) != 1:
            raise ReconRequired(
                "No unique verified message composer/send button. Run inspect-send-ui and share its redacted output."
            )
        composer = page.locator('[data-avito-worker-target="composer"]')
        send_button = page.locator('[data-avito-worker-target="send"]')
        if await composer.count() != 1 or await send_button.count() != 1:
            raise ReconRequired("The verified composer or send button changed before use.")
        guarded_send(
            target_chat_id=chat_id,
            allowlisted_chat_id=allowlisted_chat_id,
            visible_chat_id=snapshot["chat_id"],
            expected_account_name=expected_account_name,
            account_verified=snapshot["account_verified"],
            body=body,
            reviewed_body=body,
            confirmation=confirmation,
        )
        body_normalized = " ".join(body.split())
        try:
            existing_value = await composer.evaluate(
                r"el => ('value' in el ? el.value : (el.innerText || el.textContent || '')).trim()"
            )
        except Exception:
            raise ReconRequired("The current composer value could not be inspected safely.") from None
        if existing_value:
            raise OperationBlocked(
                "The message composer already contains an unsent draft. Clear or review it manually before using send-test."
            )
        before_count = await page.locator('[data-marker="messageText"]').evaluate_all(
            r"(nodes, text) => { const n = s => (s || '').replace(/\s+/g, ' ').trim(); return nodes.filter(el => n(el.innerText || el.textContent) === n(text)).length; }",
            body,
        )
        try:
            await composer.fill(body)
            current_value = await composer.evaluate(
                r"el => ('value' in el ? el.value : (el.innerText || el.textContent || '')).replace(/\s+/g, ' ').trim()"
            )
        except Exception:
            raise ReconRequired("The message composer could not be filled safely.") from None
        if current_value != body_normalized:
            try:
                await composer.fill("")
            except Exception:
                pass
            raise ReconRequired("The visible composer did not preserve the exact reviewed message.")
        if not await send_button.is_enabled():
            try:
                await composer.fill("")
            except Exception:
                pass
            raise ReconRequired("Avito's send button is not enabled for this message.")
        attempt_id = store.begin_test_send(chat_id, body)
        try:
            # One click only. Never retry after a timeout or ambiguous result.
            await send_button.click(timeout=5000)
            await page.wait_for_function(
                r"""(arg) => {
                  const n = s => (s || '').replace(/\s+/g, ' ').trim();
                  const visible = (el) => {
                    const rect = el.getBoundingClientRect();
                    const style = getComputedStyle(el);
                    return rect.width > 0 && rect.height > 0 &&
                      style.display !== 'none' && style.visibility !== 'hidden';
                  };
                  const roots = [...document.querySelectorAll('[data-marker="message"]')];
                  const count = roots.filter(root => {
                    const text = root.querySelector('[data-marker="messageText"]');
                    return text && n(text.innerText || text.textContent) === n(arg.body);
                  }).length;
                  const candidates = [...document.querySelectorAll(
                    'textarea,input:not([type="hidden"]):not([type="submit"]):not([type="button"]),[contenteditable="true"],[role="textbox"]'
                  )].filter(visible).filter(el => {
                    const label = [
                      el.getAttribute('data-marker') || '',
                      el.getAttribute('aria-label') || '',
                      el.getAttribute('placeholder') || '',
                      el.getAttribute('role') || ''
                    ].join(' ');
                    return /message|сообщ|написать|ответить/i.test(label);
                  });
                  const composer = candidates.length === 1 ? candidates[0] : null;
                  const value = composer
                    ? ('value' in composer ? composer.value : (composer.innerText || composer.textContent || ''))
                    : 'missing';
                  return location.origin === 'https://www.avito.ru' &&
                    location.pathname === arg.path &&
                    count > arg.before && !!composer && !n(value);
                }""",
                {"body": body, "before": before_count, "path": f"/profile/messenger/channel/{chat_id}"},
                timeout=12000,
            )
        except asyncio.CancelledError:
            store.finish_test_send(attempt_id, confirmed=False)
            raise
        except Exception:
            store.finish_test_send(attempt_id, confirmed=False)
            raise OperationBlocked(
                f"Send attempt {attempt_id} is UNKNOWN. Check the target conversation manually; do not retry this attempt."
            ) from None
        if not store.finish_test_send(attempt_id, confirmed=True):
            raise OperationBlocked(
                f"UI showed the message but attempt {attempt_id} could not be finalized; inspect manually and do not retry."
            )
        return {
            "status": "sent",
            "attempt_id": attempt_id,
            "chat_id": chat_id,
            "confirmation": "message_text_visible_and_composer_cleared",
            "sent": True,
            "automatic_retries": 0,
        }
