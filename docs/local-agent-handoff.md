# Brief for the local coding agent

## Goal

Build a reliable, read-only browser inbox observer for the owner's Avito
account on local Linux or a VPS with a persistent Chrome profile. The future
service may detect new incoming messages, store them in SQLite, notify Telegram
and prepare human-reviewed drafts. Do not implement mass outreach. Listing
Harness is separate and must run only when the owner explicitly requests an
ad-creation or editing task; never start it from Messenger polling.

## Current repository state (2026-11-30)

- Always inspect the current main branch and latest GitHub Actions run before
  changing code; this handoff intentionally does not pin an old commit SHA.
- `src/avito_worker/` contains fixture ingestion, SQLite storage, safety
  guards, a visible-list observer, title-based dialog routing and a separate
  manual one-shot test sender.
- The list observer records stable channel IDs and preview/read metadata only.
  It does not read message bodies or create verified per-message events.
- The route scanner reads a visible dialog ad title using exact listing names
  and aliases. It opens a bounded number of dialogs and may mark them read.
  The 2026-11-30 report records a three-dialog sample, not exhaustive route
  verification.
- `CDPReader.read_chats()` remains fail-closed. The current non-empty inbox
  does not prove stable per-message IDs, explicit direction, timezone-bearing
  timestamps or complete history; the adapter raises `ReconRequired` instead
  of importing partial data.
- The Store already implements a POSIX single-instance database lock.
  Preserve and test it; do not add a bypass.
- Sales Engine, typed `SalesRuntimeContext`, SQLite persistence and the thin
  Humanizer adapter exist. State is explicitly supplied; it is not extracted
  automatically from live messages. `chat-synthetic` is a synthetic
  MockProvider test, not live G4.
- Telegram transport, live AI draft generation, production approval/sending
  and a live follow-up scheduler are not implemented.
- `send-test` is limited to an owner-controlled `AVITO_TEST_CHAT_ID`,
  owner-entered text, full-ID terminal confirmation, one UI click and no retry.
  It is not a production sender.
- VPS deployment has not been tested. Systemd files are disabled templates
  for list-only observation.

See [the 2026-11-30 readiness review](reports/2026-11-30-readiness-review.md),
[the browser reconnaissance](reports/2026-11-29-browser-recon.md) and
[the listing-title routing check](reports/2026-11-30-listing-title-routing.md).

## Private persona configuration

Do not put real account context, persona text, tutor facts, prices, contacts or
sales copy in source code, tracked docs, fixtures or PRs. Runtime configuration
is kept under the Git-ignored .avito-local directory:

- sales-playbook.md: one shared private sales strategy used across configured
  accounts;
- listings.json: route-only mapping from Avito listing IDs/titles/aliases to
  persona_id;
- personas/<persona_id>.json: approved facts, offer, niche positioning,
  business rules, voice/examples and follow-up settings;
- SQLite: state and history for each verified conversation.

Use schema_version 2 for listing routes and schema_version 1 for persona files.
The listing manifest must not duplicate persona facts. Paths are configured by
AVITO_LISTING_CONFIG_PATH, AVITO_PERSONA_DIR and AVITO_SALES_PLAYBOOK_PATH.
Examples in docs/examples are placeholders only. Keep code generic; do not
reintroduce repository playbook IDs or hardcoded sales copy.

## Required investigation: evidence before implementation

Start with `AGENTS.md` and `docs/recon-playbook.md`. Work in a dedicated,
owner-authenticated Chrome profile. Never request or store passwords, OTPs,
cookies, tokens or CAPTCHA answers.

1. Confirm the loaded inbox, visible seller account and supported page states.
2. Use one owner-controlled test conversation. Record read/unread state before
   opening; opening may change it.
3. Inspect message roots for a stable message ID, explicit author/direction,
   timestamp source and event type. Do not infer identity from text, time,
   grouping, DOM order or list position.
4. Test two identical messages, long history, scroll/lazy loading, refresh,
   reordering, edit/delete, grouped messages and own replies.
5. Determine whether full history can be proven complete. A visible subset is
   not a complete snapshot.
6. Observe WebSocket metadata passively only. A static method/event label is
   not proof of a new message. Never replay private requests or persist frame
   payloads.
7. Confirm exact listing-title routing across the relevant active listing
   families. Unknown, ambiguous, conflicting and disabled routes remain in
   manual review.
8. Implement a live reader behind `ChatReader` only after the evidence exists.
   Fail closed on missing selectors, login/CAPTCHA, unknown events, partial
   history or ambiguous direction.
9. Test historical bootstrap and two repeated read-only polls on the
   owner-controlled account. Confirm no replay tasks and no duplicate IDs.
10. Preserve the existing POSIX single-instance lock. Add bounded retries only
    for safe read-only browser operations if evidence shows they are needed;
    never retry sends.

## Sales Engine / Humanizer contract

The Sales Engine owns deterministic state, validation, offer constraints and
stable action IDs only. Human-readable selling strategy is loaded from the
private shared sales-playbook file; niche positioning and approved facts are
loaded from the selected private persona JSON. Do not hardcode sales scripts,
persona facts or account-specific copy in sales_engine.py. Humanizer only writes
text for the prepared SalesPlan and must not decide price, discount, scheduling,
contact or follow-up eligibility.

The planned default is one generation call, not a second LLM call solely for
memory. A future structured response may contain `reply` plus a validated
`facts_patch`. Only explicitly stated low-risk facts with a verified source
message ID and literal evidence quote may be persisted. Price acceptance,
availability, confirmed slots, contact state, refusal and opt-out must remain
under deterministic rules or human confirmation. This contract is documented
in `docs/contracts.md` and is not implemented yet.

The pinned Humanizer Framework currently forwards at most 8 messages /
5,000 characters and clips JSON context to 3,500 characters. Do not assume
unlimited history. No live customer text is passed to Humanizer.

## Non-goals

No web UI, FastAPI rebuild, bulk listing generation, mass follow-up, login bot,
CAPTCHA solver, stealth, proxy rotation, unofficial API replay or invented
course facts. No publishing, paid promotion or other money-bearing action
without explicit owner approval.

## Acceptance criteria

- The reader returns only a verified complete snapshot; unknown state is a
  typed failure, never an empty inbox.
- Repeated snapshots do not duplicate messages/tasks.
- Historical bootstrap creates no fresh-lead tasks.
- Own outbound messages never trigger inbound tasks.
- Browser restarts do not lose SQLite state; login challenges require manual
  intervention.
- Logs contain no private message text, tokens or raw browser payloads.
- Python and Node offline suites pass; a real read-only smoke is separately
  authorized and documented.
- If stable message identity cannot be established, report `BLOCKED`; do not
  manufacture IDs.

## Required output from a live reconnaissance task

Write `docs/reports/YYYY-MM-DD-browser-recon.md` with the environment and
browser version, UI states, sanitized selector/event contracts, confirmed
behaviors, uncertainties, actual tests and exact next milestone. Keep private
screenshots local. Include a runbook that reproduces failures without exposing
credentials or customer data.
