# Brief for the local coding agent

## Goal

Turn the scaffold into a **reliable read-only browser inbox observer** for the owner's Avito account, on their Linux desktop or a VPS with a persistent Chrome profile. The future service should periodically run, detect *new* incoming messages across chats, save them in SQLite, and send a notification to Telegram after a later approval step. Do not implement mass outreach.

## Current repository state (2026-11-29)

- Legacy frontend, FastAPI backend, resale/outreach, old n8n workflows and historical tests were intentionally removed from this proposed refactor. Their history remains recoverable from Git.
- `src/avito_worker/` has validated fixture reader, CLI, SQLite, safety guards and a read-only live CDP reader that fails closed unless the expected visible profile name matches and inbox coverage/identity are verified. A separate manual one-shot test sender is limited to `AVITO_TEST_CHAT_ID`, owner-entered text and full-ID terminal confirmation; it is not connected to AI/live lead processing.
- `harness/` plus the listing creation skill were preserved for authorized listing work.
- On 2026-11-29, the owner authorized read-only reconnaissance through the already authenticated Chrome. DOM and sanitized WebSocket metadata were inspected; no message text, socket payloads, credentials or screenshots were retained. One conversation whose last seller message showed a read receipt was opened; whether that changed unread state was not measured. No message was sent and no inbox data was ingested.
- Reconnaissance is documented in `docs/reports/2026-11-29-browser-recon.md`. The current page does not expose stable message IDs, explicit direction/timestamps or complete inbox coverage in its visible DOM. `CDPReader.read_chats()` requires an expected visible account name, then raises `ReconRequired` rather than importing partial data.

## Required investigation: research before implementation

Start by reading `AGENTS.md` and `docs/recon-playbook.md`. Work in a dedicated user-authenticated Chrome, **never** with credentials in scripts.

1. Find the inbox and determine which UI states reliably establish loading/completion, logged-in account, and a conversation list.
2. Inspect real DOM only with owner permission; document a stable selector strategy and failure modes. Check whether opening a conversation marks it read.
3. Inspect read-only WebSocket metadata to determine whether notifications exist; document endpoint family / lifecycle only in sanitized form. Do not copy cookies, tokens, private frames or replay private calls.
4. Establish stable IDs for conversations, messages and per-message directions. Prove behavior on two identical messages, long conversations, message order changes, and own replies.
5. Generate sanitized synthetic fixtures plus an evidence-based decision: DOM polling vs WebSocket-assisted polling (WS can be merely a trigger, DOM remains source of truth).
6. Implement a `LiveCDPReader` satisfying `ChatReader`, with tests that fail closed on missing selectors/login/CAPTCHA/partial lists.
7. Run `bootstrap` manually once, then `once` twice on an authorized account. Confirm zero replay tasks and reproducible fresh detection. Collect *redacted* evidence only.
8. Verify the built-in POSIX **single-instance** database lock and add bounded retry for read-only browser operations. Do not retry sends.
9. A manual test-only UI sender exists for an owner-controlled allowlisted chat. Do not extend it to lead automation until the reader proves stable message IDs, direction, ordering, complete history and listing routing. Only then add Telegram **notifications**, policy-based draft generation and a separately reviewed production sender.

## Sales Engine / Humanizer integration status (2026-11-30)

Humanizer Framework is pinned as an optional dependency at commit
`6e931d0da7f84f809728c61fb894fca667fc40cb`. Business logic is project-owned:
`sales_engine.py` validates per-chat state, chooses the sales action, applies
offer/price/scheduling/contact/follow-up rules and creates a SalesPlan.
`store.py` persists an explicitly supplied SalesRuntimeContext per verified
chat/listing and invalidates it when the listing route changes. It does not yet
extract that state from live messages. `humanizer.py` is only an adapter from
SalesPlan + verified conversation to Humanizer request types and generation.

The `chat-synthetic` command uses only synthetic fixtures and a local
`MockProvider`; it does not open Chrome, read live chats, call an external model
or send messages. This is prompt-packet validation only, not G4 completion.
The pinned framework currently forwards at most 8 messages / 5,000 characters
and clips JSON context to 3,500 characters; do not assume unlimited full history.
No live conversation text is passed to Humanizer. G2 remains blocked by missing
stable message IDs/direction/timestamps and complete history coverage. Telegram
has no transport configured; do not add credentials or send notifications before
G2 acceptance. The local `.env.local` stores the Work Chrome CDP/profile settings

## Non-goals

No new web UI; no FastAPI, bulk listing generation, mass follow-up, login bot, CAPTCHA solver, stealth, proxy rotation, unofficial API replay or invented course facts. No background costs (promotion/publishing) without a clearly authorized action.

## Acceptance criteria for first iteration

- Script exits successfully only if inbox state was **verified**; otherwise raises an actionable error.
- Same observed conversation twice creates no duplicate message or task.
- New inbound produces one task; own outbound never triggers one.
- Historical bootstrap produces zero tasks.
- Browser can be restarted without losing SQLite state; login challenges require manual intervention.
- Health and error logs contain no private message text or tokens.
- Python tests and harness tests pass offline; a real read-only smoke is explicitly authorized and documented.
- If no reliable message identity exists, report `BLOCKED` instead of hashing list index.

## Required output from local agent

Write `docs/reports/YYYY-MM-DD-browser-recon.md` with: environment and browser version, observed UI states, alternative approaches considered, selectors or event contracts (sanitized), screenshots only locally, confirmed behaviors, known uncertainties, tests (actual output), exact changes, and next milestone. Include a short runtime runbook and how to reproduce a failure **without publishing credentials**.

