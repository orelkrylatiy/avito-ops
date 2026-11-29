# Repository readiness and documentation review — 2026-11-30

## Scope and evidence boundary

This review was performed against the repository's `main` head
`282476993a5c612dbbb31afb1b9d2ea6d76cbd54` and the checked-in source,
tests, workflow and operational documentation. The latest GitHub Actions run
for that head completed successfully.

This was a GitHub repository review only. No live Avito browser, Chrome profile,
VPS, customer conversation or outbound send was accessed during this review.
The live-browser observations below are drawn from the existing redacted
reports, not newly reproduced here.

## Verified implementation status

| Area | Verified status |
| --- | --- |
| Offline fixture ingestion | Implemented; bootstrap and idempotency are covered by the Python test suite. |
| SQLite persistence | Implemented; transactional storage and uniqueness constraints exist. |
| Single-instance ownership | POSIX Store lock is implemented. Do not start overlapping Workers against the same DB/profile. |
| Visible conversation list | Implemented as a metadata observer. It records stable channel IDs and conservative unread candidates, not message IDs. |
| Listing-title routing | Implemented with exact names/aliases and a bounded route scan. The scan opens dialogs and may mark them read. Live evidence is limited to the sample in the 2026-11-30 routing report. |
| WebSocket | Passive metadata diagnostics only. No proven new-message event or wake-up consumer. |
| Live message reader | Blocked. `CDPReader.read_chats()` rejects the current non-empty inbox because message identity/direction/timestamp/history guarantees are missing. |
| Sales Engine | Implemented as deterministic project-owned business policy. |
| Conversation state | Typed state and SQLite persistence are implemented, but state is explicitly supplied; it is not extracted automatically from live messages. |
| Humanizer | Thin generation adapter exists. `chat-synthetic` tests only a synthetic MockProvider path. No live conversation reaches Humanizer. |
| Fact extraction | Not implemented. The target contract is one structured generation call with a provenance-checked `facts_patch`, not a second LLM call solely for memory. |
| Telegram | No transport. |
| Follow-up | Planning and review-draft storage foundations exist; no live scheduler or sender. |
| Outbound | Only the owner-operated manual `send-test` path exists for `AVITO_TEST_CHAT_ID`. No production AI reply sender. |
| VPS | Not tested. Systemd files are disabled templates for list-only observation. |

## Documentation/specification changes in this review

- Replaced stale gate statuses with a dated G0–G6 readiness table.
- Clarified that fixture bootstrap/idempotency tests do not prove live ingestion.
- Documented that `list-watch` is passive unless `--route-dialogs` is passed,
  while `./scripts/run-worker.sh` explicitly enables bounded title routing and
  may open dialogs.
- Corrected the architecture note: the POSIX single-instance DB lock already
  exists; it must be preserved and tested, not reimplemented.
- Separated implemented behavior from planned behavior for Sales Engine,
  Humanizer, conversation memory and follow-ups.
- Added a safe future fact-patch contract: one generation call, strict schema,
  verified source message IDs and literal evidence quotes; no model-written
  price/availability/booking/contact/opt-out state.
- Clarified that the VPS guide is an operating plan, not a validated deployment
  recipe, and that current Systemd templates are list-only.
- Updated the agent handoff, next steps and non-secret environment comments.

## Checks

- GitHub Actions on reviewed `main` head: **success** (latest run recorded
  2026-11-29 20:48 UTC).
- No local Python/Node test command was run in this documentation-only review.
- No live Avito action, message ingestion, account login or outbound send was
  performed.

## Remaining blockers

1. Prove stable message IDs and explicit author/direction in an
   owner-controlled test conversation.
2. Prove timestamp source/timezone and deterministic ordering, including
   identical messages.
3. Prove complete history loading and classify system events/attachments.
4. Verify listing-title routing across the active listing families and measure
   read-state side effects when a dialog is opened.
5. Implement and test G2 only from that evidence. Do not hash text, timestamp,
   list position or DOM order to manufacture IDs.
6. Only after G2: add Telegram, live review-only drafts, production approval
   and sender as separate gates.
7. Validate a dedicated VPS Chrome profile and list-only observer separately.
   Do not call the VPS deployment production-ready.

## Next owner-assisted test

Use one owner-controlled test conversation, not a customer lead. Record its
read/unread state before opening. From a second account, send a known message,
then a second message with identical text. Inspect only the visible DOM contract
needed to establish stable message IDs, author, timestamps and order. Repeat
after refresh and history scroll. Keep raw DOM, message text, account names and
identifiers out of Git; commit only a synthetic fixture and a redacted report.

If the UI does not expose a stable per-message identity or complete history,
keep G2 blocked and continue with list-only monitoring.
