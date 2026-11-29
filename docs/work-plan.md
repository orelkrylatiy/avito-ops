# Delivery milestones and current readiness

Last reviewed: **2026-11-30**  
Repository head reviewed: `282476993a5c612dbbb31afb1b9d2ea6d76cbd54`

## Gate status

| Gate | Scope | Status | Evidence / exit condition |
| --- | --- | --- | --- |
| G0 — scaffold | Python package, fixture CLI, SQLite store, offline tests, independent Listing Harness | **COMPLETE** | Offline workflow and GitHub Actions are green. |
| G1 — reconnaissance | Verify live Avito UI states, message identity, author, order, timestamps, history coverage and listing association | **PARTIAL / BLOCKED** | List DOM and passive WebSocket reconnaissance are documented. Stable per-message IDs, reliable direction, timezone-bearing timestamps and complete history are still unproven. |
| G2 — live reader | Implement verified `read_chats()`, bootstrap, idempotent polling and recovery behavior | **BLOCKED** | `CDPReader` intentionally raises `ReconRequired` for the current non-empty live inbox. No live message history is ingested. |
| G3 — Telegram | Idempotent notification transport and delivery queue | **NOT STARTED** | No Telegram transport or credentials are configured. |
| G4 — review-only AI drafts | Connect verified messages, listing facts and trusted state to Humanizer | **FOUNDATION ONLY** | Sales Engine, Store state and Humanizer adapter exist; `chat-synthetic` tests only a synthetic MockProvider path. No live chat reaches Humanizer and no live draft is created. |
| G5 — production approval and sender | Per-draft approval, single-use outbox, fresh verification and visible send reconciliation | **NOT STARTED** | A separate manual `send-test` exists only for an owner-controlled `AVITO_TEST_CHAT_ID`; it is not a production sender. |
| G6 — Listing Harness | Assisted listing preparation/edit/publication | **SEPARATE / ON DEMAND** | Run only when the owner explicitly requests an ad task. Never part of Messenger polling or lead handling; publication and paid actions still require explicit approval. |

## What is already implemented

- SQLite message/task uniqueness, transactional ingestion, bootstrap semantics and per-chat `SalesRuntimeContext` persistence.
- POSIX single-instance lock for a Worker database; do not bypass it.
- Read-only CDP preflight and visible-list observer. The list observer records stable channel IDs and conservative unread candidates, not message IDs or customer-message counts.
- Bounded listing-title routing. The route scanner reads the displayed ad title and maps only exact names/aliases; unknown, ambiguous and disabled routes remain in manual review.
- Passive, bounded WebSocket metadata diagnostics. No stable new-message event has been established; diagnostics do not wake the reader.
- Project-owned Sales Engine and a thin Humanizer adapter. Commercial decisions stay in Sales Engine; Humanizer generates wording only.
- Private runtime configuration: route-only listing manifest, external per-persona JSON profiles and one shared external sales-strategy file. Real persona facts and sales copy are not stored in code or tracked repository files.
- An allowlisted, manually typed, one-shot test sender. It records attempt state before one UI click and never retries an uncertain result.

## Explicit non-capabilities

- The live reader does not yet ingest a non-empty inbox.
- List unread candidates are not proof of a new customer message; platform events can also be unread.
- The route scanner opens a bounded number of dialogs to inspect ad titles and may mark them read. It does not read message bodies.
- Runtime sales facts are persisted only when supplied by trusted application logic. They are not automatically extracted from live conversations.
- Humanizer has only been exercised with synthetic conversations in the project pipeline. No production prompt, approval or send path is connected.
- Follow-up planning/draft storage is a building block, not a running scheduler or sender.
- The Systemd files are templates for list-only observation, are not enabled, and do not constitute a tested VPS deployment.

## Next implementation order

1. **Finish G1 with an owner-controlled test conversation.** Establish stable message IDs, explicit author/direction, deterministic ordering, timezone semantics, complete history behavior, system-event classification and the effect of opening a chat on unread state. Test identical messages, grouped messages, scroll/loading, refresh, edit/delete and restart.
2. **Complete G2 only from that evidence.** Implement the reader behind the existing contract; fail closed on every unknown or partial state. Prove historical bootstrap followed by two identical polls without duplicate tasks.
3. **Then start G3.** Add Telegram notifications with an idempotency key and privacy-minimized payloads.
4. **Then G4.** Connect only verified conversations to review-only drafts. Keep approved listing facts separate from model-suggested conversation facts; do not add a second LLM call solely for extraction.
5. **Then G5.** Add per-draft human approval, single-use production outbox and visible reconciliation. The test sender is not a shortcut around this gate.
6. **Verify VPS deployment separately.** Provision a dedicated persistent Chrome profile, manual login, loopback-only CDP, private DB and restart behavior. Do not enable a timer for production message processing until G2 is accepted.

Do not skip G1/G2 or manufacture message IDs from text, timestamps, list positions or DOM order. If the UI does not expose a stable identity, keep the production reader blocked and report the evidence gap.
