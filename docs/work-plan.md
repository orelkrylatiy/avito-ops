# Worker readiness plan

## Current state (2026-12-01)

| Area | State | Evidence / remaining work |
| --- | --- | --- |
| Passive list observer | Implemented | Remains list-only and does not open conversations. |
| Slovak routed reader | Live read verified with one blocker | The first 50 inbox rows contained 17 exact enabled routes. Sixteen passed identity, direction, time, order and bounded-window checks; one has an unsupported event and remains blocked. |
| Platform and deleted events | Filtered before model context | Explicit Avito system rows are ignored. Deleted tombstones are checked for stable identity, direction, timestamp, channel and ordering, then omitted from stored conversation history. |
| Humanizer input | Shape inspected from a real parsed chat | `prepare()` built two system messages, seven conversation turns and the final one-message instruction. No provider call occurred during that inspection. Limit is 50 recent messages / 24,000 characters. |
| Autonomous sender | Implemented and previously live-used; currently disabled | Durable single-use outbox and visible stable-ID confirmation exist. Wrong-language output was traced to missing Humanizer `sk` policy and fixed; first post-fix live generation is pending. Owner explicitly selected no per-message approval. |
| Follow-up policy | Tightened | One follow-up attempt per conversation, including `sending`, `sent` and `unknown`; private delay increased from 10 minutes to 24 hours. Generated follow-ups must advance one next step. |
| Browser isolation | Live-verified | The owner Work profile is connected through loopback CDP under a private Xvfb display. The ordinary desktop is not the browser display. |
| Systemd worker | Active; first post-fix cycle clean with zero eligible sends | Keep unsupported route blocked; enabled Slovak routes run automatically without per-message approval per owner's instruction. |
| Avito follow-up cleanup | Partially completed in UI | Eight extra follow-ups were removed for everyone; three were already absent from the interface; Avito did not offer deletion for three others. Historical outbox rows remain unchanged as audit evidence. |
| VPS deployment | Not verified | Only the local Work Chrome was inspected. |

## Next acceptance steps

1. Verify the new Humanizer Slovak policy on the next real eligible conversation and observe the resulting automatic send through stable visible IDs.
2. Keep the unsupported route blocked; identify its event type without exposing message content or weakening identity, direction, time or ordering checks.
3. Keep `AVITO_CHROME_ISOLATED_DISPLAY=true`; do not run the worker against a desktop-visible Chrome profile.

## Guardrails

- One process owns the configured browser profile and SQLite POSIX lock.
- Only exact enabled Slovak routes are eligible until the owner changes the approved scope.
- Historical bootstrap is context only; it is never a new reply trigger.
- Never infer stable IDs or direction from text, preview, row order or timestamps.
- Never retry a send after a click or uncertain outcome.
- No mass messaging, non-Slovak routes, listing publication, paid action or unsupported business claims.
