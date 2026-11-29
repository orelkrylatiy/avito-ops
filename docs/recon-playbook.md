# Live Avito reconnaissance: no guessed selectors

This document instructs a local coding agent **with the owner's explicit permission**. It is not proof of any current Avito DOM or endpoint structure.

## Preconditions

- Dedicated Chrome profile; logged in manually by owner.
- CDP binds only to 127.0.0.1; use SSH tunneling or an authenticated private browser handoff on VPS.
- Never store cookies, localStorage, passwords, OTP, access tokens, raw frames, or private-message screenshots in Git.
- Only one process controls the browser. Confirm active account and selected inbox.

## Recon phases

### Phase A — page states

Identify login, CAPTCHA/challenge, normal inbox, empty inbox, loading/spinner, failed network, account switch, and chat-open states. For each, record a **redacted** visual clue and stable DOM locator candidates. Avoid relying on CSS modules/hashes or ordinal `nth` positions.

### Phase B — data and invariants

Check chat ID vs list position, listing ID, message ID, direction class, exact time, virtualization/pagination, unread marker, edit/delete, attachments, identical messages, server-side reorder, pagination after scrolling. Document whether visiting a chat marks it read. Distinguish outbound from inbound unequivocally.

### Phase C — sockets (optional)

In *your own* browser DevTools, observe whether incoming chat messages produce WebSocket or other client events. Log only **non-sensitive schema summaries**, timing and origin family. Do not copy/replay undocumented requests, authentication headers, session tokens or payloads. Treat socket signals as optional wake-ups; the current visible DOM should remain the reconciliation source unless verified otherwise.

### Phase D — failure testing

Disconnect network, close a tab, expire login, simulate a changed selector on offline HTML, ensure the adapter returns a typed error. No silent fallthrough to `[]`; no automatic CAPTCHA bypass. Ask the owner to complete challenges via the same visible browser and resume after fresh validation.

### Phase E — normalized fixtures

Translate observations into fully synthetic JSON fixtures matching `tests/fixtures/`. Preserve structural edge cases, not real buyer details. Unit tests should cover duplicate/identical messages, reversed or virtualized chat lists, outgoing last messages, history bootstrap, restart, and unknown UI.

## Engineering decision

Prefer DOM polling at a conservative, configurable interval as the first working solution. Add a WebSocket notification optimization only after demonstrated stability; it must not become a dependency for correctness.

No live sends during reconnaissance. Sending requires a new separately reviewed and approved milestone with durable outbox and evidence reconciliation.

