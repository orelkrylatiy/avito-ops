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

The local agent should complete only G1/G2 first. No G3–G6 implementation until G2 has real evidence.

