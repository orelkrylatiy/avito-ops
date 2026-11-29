# Source comparison / attribution

This refactor studies design ideas only; no source files were copied from third-party repositories. Review upstream license, security and maintenance status **before** vendoring dependencies.

| Source | Patterns extracted | Intentionally NOT adopted |
| --- | --- | --- |
| `marko1olo/avito-dental-ai-bot` | Capture/brain separation, SQLite dedup, pending review queue, fail-closed direction check | Medical prompts, dental pricing, unverified selectors, mass auto-send |
| `AlexButiev/avito-personal-mcp` | Browser-visible state, guarded writes, local-first CDP | Extra search/favorites tooling, unverified network assumptions |
| `eladrave/remotechromemcp` | Persistent remote Chrome + noVNC human handoff | Running an external MCP server by default, public MCP endpoint as requirement |
| `orelkrylatiy/profi-worker` | Modes of operation, lead pipeline, idempotency, Telegram bridge as future interface | Platform-specific selectors and business logic |
| Existing `avito-ops` main branch | Preserved `harness/` and listing skill with single-operation ledger and preflight | Legacy React/FastAPI monolith, old n8n, resale and outreach |

## Repository history

The previous implementation is **not erased from Git history**. This branch proposes removal from the new branch tree only. This matters for rollback and for any prior leaked secrets: **deleting a file from the branch does not revoke credentials or scrub Git history.** Audit and rotate compromised keys separately.

## Why not fork Dentist Bot?

The domain is different, and copying old selectors/logic produces a fragile and possibly insecure system. Instead we keep the layering, define new contracts, create offline proof, and ask the local agent to discover the real Avito UI.

