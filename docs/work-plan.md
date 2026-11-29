# Delivery milestones / local-agent task board

| Gate | Deliverable | Acceptance |
| --- | --- | --- |
| G0 — scaffold | clean Python package, fixture CLI, store/tests, existing listing Harness | offline tests pass; no live account touched |
| G1 — recon | evidence-based DOM + optional WS survey, sanitized fixtures, stable ID strategy | fail-closed unknown UI, no secrets saved |
| G2 — live reader | `read_chats()` for verified account, bootstrap, once, verify POSIX single-instance lock | two repeated polls no duplicates; auth challenge requires human |
| G3 — Telegram | notification of new tasks; local queue tracks delivery | idempotent and no chat body leaked to logs |
| G4 — draft composer | per-language facts, grounded offers, risk escalation | no invented prices/slots, review before send |
| G5 — guarded sender | single-use outbox + explicit per-draft approval and visible confirmation | unknown outcome never blindly retried |
| G6 — listing flow | continue using independent Harness, optionally deterministic verified form adapters | no unapproved publication, duplicates or costs |

## Current gate status — 2026-11-29

- **G1: BLOCKED.** Read-only inbox and WebSocket reconnaissance is recorded in `docs/reports/2026-11-29-browser-recon.md`. The visible DOM lacks stable per-message IDs, explicit direction/timestamps, and proven complete conversation coverage. Opening a chat may also change its unread state; that effect is not measured.
- **G2: guarded preflight only.** `CDPReader` validates the live view and refuses partial ingestion with `ReconRequired`. Bootstrap/once against a non-empty live inbox are not yet safe.
- Offline Harness remains available independently; its Slovak Unicode round-trip test exercises deterministic preparation only and creates no listing.
- Humanizer Framework is pinned as an optional dependency. Project-owned `SalesEngine` builds a deterministic SalesPlan from listing config and trusted per-chat state; Store persists explicitly supplied state per verified chat/listing. The thin Humanizer adapter only maps the plan to framework types and invokes generation. `chat-synthetic` tests this boundary with `MockProvider` and synthetic data only. No live state extraction is wired. **G4 remains blocked/not started**: no live conversation text is passed to Humanizer, no live draft is generated, and no message is sent. Telegram transport remains unimplemented.
- Work Chrome session preparation is automated: the CLI reuses the running profile or starts Chrome with that profile when stopped, then opens only the Messenger inbox. Live `once` passed the configured account and unfiltered-state guards but remains blocked at complete conversation coverage; no message history was ingested. Launching a second Chrome process against an already-running profile is refused.

The local agent should complete only G1/G2 first. No live G3–G6 implementation until G2 has real evidence. The synthetic request packet is a local contract test only and must not be connected to live messages.

