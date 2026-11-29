# Avito messenger browser reconnaissance — 2026-11-29

## Result

**BLOCKED for live ingestion.** The authorized Chrome showed a logged-in Avito messenger, but its visible DOM did not expose stable message IDs, explicit direction and per-message timestamps. The inbox list also did not prove that every conversation was loaded. The adapter requires an expected visible account name and then returns `ReconRequired` for this state; it does not ingest a partial snapshot.

No message was sent. No raw message text, account name, channel ID, WebSocket query, frame payload or screenshot was saved in this repository.

## Environment and observed UI

- Existing Work Chrome, Chrome `157.0.8103.78`, CDP bound to `127.0.0.1:9224`.
- Node Playwright CLI package `1.65.1`; Python adapter checked with Playwright `1.60.0` via an ephemeral `uv` environment.
- Current inbox route: `/profile/messenger`; one signed-in Avito tab was present. The visible header and profile area indicated an authenticated profile. The exact profile name/ID was not read or compared to an expected account identity, so live reads now require `--expected-account-name`; comparison stays in the browser process and the name is never logged.
- The initial list rendered 10 `channels/channelLink` rows. The filter markers existed, but their selected state and full-list pagination/virtualization were not established.
- One conversation whose latest seller message displayed `icon/messenger-statusRead` was opened for DOM inspection. Whether opening it changed the unread count was not measured; treat this as a possible read-state side effect.
- The opened thread had `messagesHistory/list`, five `message` roots, four `messageText` nodes and one `platformMessage/text`. Two user message roots contained an avatar marker and two contained a read-receipt marker. This sample is not enough to generalize direction across grouped messages.
- The observed message roots exposed `data-marker="message"`; one grouping node also had `elementtiming`. They did not expose `data-message-id`, `data-direction`, or a per-message `time[datetime]`/timestamp attribute. A unique channel route exists, but it cannot identify messages or prove inbox completeness.

## WebSocket observation

The page opened two secure WebSocket connections to the `socket.avito.ru` origin on `/`; query strings are intentionally omitted. Frames used JSON-RPC 2.0 envelopes and a session frame. Sanitized client method names observed during page load/reload were:

- `messenger.liquidity.v1`
- `messenger.getSettings.v2`
- `messenger.getUnreadCount.v2`
- `messenger.getLastActionTimes.v2`
- `messenger.quickReplies.v1`
- `suggest.getMessages.v1`
- `subscribeV2` (topics array length 4; topic values omitted)

`subscribeV2` returned an `ok` result. `suggest.getMessages.v1` returned an empty `items` array in this sample; it was not evidence of message-history retrieval. No new-message push event was observed during the short 15-second list and 12-second thread windows. This does **not** prove that push events do not exist. No socket payloads were replayed and no private endpoint was called directly.

## Adapter decision

DOM polling remains the source-of-truth candidate. WebSocket observation is not yet reliable enough to wake the worker: an actual new-message event and its stable identity were not observed. The live adapter only reads the existing page, checks origin/auth/account/loading/filter markers and accepts an explicitly empty inbox when the expected profile name matches. It does not click chats, scroll, send, or infer IDs from text, timestamps, or DOM order. A non-empty inbox currently raises `ReconRequired` because complete coverage is unproven and opening chats may mark them read.

The normalizer accepts only synthetic/verified snapshots with stable chat IDs, unique message IDs, explicit `in`/`out` direction, timestamp and text. Unknown direction, duplicate IDs, incomplete coverage, login/CAPTCHA, unverified filters and an unproven empty inbox fail closed.

## Changes and checks

- `src/avito_worker/adapters.py` and `src/avito_worker/cli.py`: read-only live `CDPReader` preflight, expected-account check and strict snapshot normalizer.
- `tests/test_worker.py`: same text/time with distinct stable IDs, explicit empty-state, unknown direction, duplicate chat IDs, database restart/idempotency and recovery after a reader failure.
- `harness/form-steps.test.mjs`: offline Slovak-language Unicode and paragraph round-trip case; no listing was created.
- `README.md` and this report: current blocker and observed evidence.

Offline checks at completion:

- `PYTHONPATH=src .venv/bin/python -m unittest discover -s tests -p 'test_*.py'` — 19 passed, 0 failed.
- `node --test harness/*.test.mjs` — 15 passed, 0 failed.
- `git diff --check` and Python compile check — passed.
- Live adapter probe — CDP reachable, one Avito tab; with no expected profile name configured, `read_chats()` raised `HumanRequired`. The observed DOM snapshot independently failed the complete-coverage and message-identity checks. No SQLite ingestion occurred.

Follow-up configuration and checks later on 2026-11-29:

- The Work Chrome `--user-data-dir` and `--profile-directory` were verified from the live process arguments and saved in ignored `.env.local` with mode `0600`; no profile path or credential was committed.
- `probe-cdp` connected to `127.0.0.1:9224` and reported one Avito tab. At this check the tab was on `/profile/pro/items`, not Messenger. A live `once` attempt stopped with the safe “open the Avito messenger inbox” guard and made no database ingestion.
- `open-messenger` then reused the running Chrome (`launched_chrome=false`), navigated that existing Avito tab to `/profile/messenger`, and reported one Avito tab. It did not click any conversation. The visible account name was matched in-process and stored only in ignored `.env.local` for the account guard.
- The messenger view showed three known checkbox filters (`Непрочитанные`, `Важные`, `Все объявления`), all unchecked. The adapter now recognizes this unfiltered state. A subsequent live `once` passed account and filter checks, then stopped at incomplete conversation coverage with no partial ingestion.
- Chrome's stopped-browser launch path was covered with a mocked process/CDP test because the authorized Work profile was already running. The live process-launch branch was not exercised against the signed-in profile. The live Work process was confirmed to own both the configured profile and CDP port, so the flow will not launch a duplicate profile.
- Humanizer Framework was pinned as an optional dependency and its synthetic `MockProvider` dry-run returned `status=ok`, one provider call, zero validation issues and `sent=false`. The aggregate Telegram preview returned zero pending tasks and `sent=0`; no Telegram transport or send was attempted.
- Final offline checks after autonomous browser-session changes: Avito Worker unit tests — 25 passed; Listing Harness — 15 passed; Humanizer Framework test suite — passed; Ruff check/format and package validator — passed. A CLI bootstrap with a synthetic fixture created zero review tasks even with the private CDP environment loaded.

## Second live pass: title association and passive socket window

- Reused the existing Work Chrome on CDP port `9224`; the tab remained at `/profile/messenger`. No conversation row was clicked and no page reload was performed.
- The inbox rendered 10 visible conversation rows. All 10 exposed a `/profile/messenger/channel/<id>` route. Nine contained the Avito DOM marker `channels/item-title`; the same rows also exposed `channels/user-title` and `channels/item-price`. Only marker names and counts were retained, not titles, prices, previews, chat IDs or buyer names. This supports a row-level link between a chat and its advertised item title, but does not prove the title is present for every conversation or identify message-level context.
- The live adapter does not currently copy `channels/item-title` or a listing ID into `Chat`; it only reports row identity evidence and still returns no live conversations. The existing `title` and `listing_id` fields are used by synthetic fixtures, not live parsing. No per-listing allowlist or reply persona router exists.
- Attached Chrome DevTools Protocol `Network` listeners after the page's socket connections were already established and observed for 25 seconds without reload. One inbound JSON-RPC-shaped frame was received; its sanitized schema keys were `jsonrpc`, `id`, `result`, `ok`. It exposed no `method`, `event`, or `topic` name. No `webSocketCreated` event occurred in this attach window, which is expected for sockets opened earlier and does not mean the sockets were absent. This window did not demonstrate a new-message push event.
- No raw frames, frame values, endpoint query strings or message bodies were printed or stored. Earlier page-load reconnaissance observed two Avito WebSocket connections and subscription/request methods, but it did not establish a stable incoming-message event or message identity contract.
- Code review confirms there is no live reply path: `guarded_send()` always raises `OperationBlocked`; Humanizer only runs a synthetic local `MockProvider` fixture; Telegram only has an aggregate dry-run preview with transport disabled. No buyer reply or Telegram message was sent.

## Next evidence needed

1. Establish complete conversation-list coverage, including pagination/virtualization and refresh behavior.
2. Identify stable message IDs, timestamps and explicit direction in the UI or a documented browser event without replaying private requests.
3. Establish whether opening unread chats changes their state, using a safe owner-approved test conversation and before/after unread evidence.
4. Test two identical messages, grouped messages, ordering changes, refresh and pagination with synthetic fixtures.
5. Only after those gates pass, perform one authorized read-only bootstrap and two repeated `once` runs. Do not send messages or run Listing Harness simultaneously with the Messenger worker.

To reproduce the current live guard without exposing credentials:

```bash
avito-worker --db .avito-local/worker.sqlite3 once --cdp http://127.0.0.1:9224 --expected-account-name "VISIBLE_PROFILE_NAME"
```

Without a matching profile name the expected result is `HumanRequired`; after a match, the current non-empty inbox remains blocked by `ReconRequired`. The database is not advanced on either error.
