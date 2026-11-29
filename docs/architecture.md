# Architecture: capture != decide != send

## Scope

Read Avito inbox through a user-owned browser; normalize into stable events; store history locally; route new inbound messages for human review; later add Telegram notification and fact-grounded replies. Listing Harness remains an independent agent-assisted tool.

```text
Dedicated Chrome profile (local Linux or VPS)
          |
  live adapter (TBD: DOM, socket observation)
          |
  explicit dialog-title routing (optional; may mark a chat read)
          |
  normalized Chat/Message records
          |
   SQLite inbox and review tasks
          |
  [future] policy/AI draft composer
          |
  [future] Telegram approval UI
          |
  [manual test only] allowlisted one-shot UI sender
          |
  [future] verified reply/follow-up sender
```

## Boundaries

| Component | Responsibility | Must never do |
| --- | --- | --- |
| Reader adapter | Read verified browser state and produce stable IDs/direction | Draft/send, store DB state, decide price |
| Listing router | Resolve a visible dialog ad title to one enabled local listing profile | Guess on an unknown or ambiguous title; read buyer message bodies |
| Core | Select new messages, route to review | Depend on CSS selectors |
| Store | Transactional ingestion, uniqueness, bootstrap flag, draft lifecycle | Parse Avito HTML |
| Composer (future) | Propose replies based on approved facts | Confirm unavailable slots, invent pricing |
| Test sender | Execute one manually typed, explicitly confirmed UI send to `AVITO_TEST_CHAT_ID` | Arbitrary chats, AI drafts, blind retries |
| Production sender (future) | Execute one approved reply after fresh verified reader evidence | Unverified direction, stale drafts, blind retries |
| Listing Harness | Prepare/edit/publish only after authorization | Messaging or changing ad spend |

## Durable facts

- `messages` has primary key `(chat_id, message_id)`.
- `drafts` has unique `(chat_id, source_message_id)`.
- Historical first snapshot is recorded by `bootstrap`, **not** turned into leads.
- A task is created only when the latest verified observed chat message is **incoming and newly discovered**.
- Current live task text is NULL and Humanizer is not connected to live chats. The manual `send-test` path accepts only owner-entered text for an allowlisted test chat; it cannot send generated lead replies.
- Humanizer request assembly now has a synthetic-only contract: exact listing route -> approved facts/offer/playbook/voice -> trusted per-chat runtime state -> bounded conversation -> prompt package. `chat-synthetic` exercises it with MockProvider only; it is not connected to the live reader or sender.
- `route-scan` uses exact listing names/aliases and persists title evidence per channel. A changed/missing/stale title is rechecked; unresolved or disabled listings stay in manual review.
- `Store.ingest` writes transactionally.
- A live DOM mismatch raises `ReconRequired` rather than returning `[]`.
- The CLI prints counts/IDs, not private message bodies.
- The DB directory and file are private; existing shared directories are **rejected**, never chmodded. On Linux, an OS-backed lock prevents concurrent Worker processes using the same DB.

## Known future design edges

- Multiple new incoming messages in one poll become one review task for the last message of that chat. Preserve full chat history for drafting and avoid repeated notifications.
- Message IDs can be missing in Avito DOM. The future adapter must derive stable IDs only from proven stable elements; identical texts and timestamps are a required test. Don't use chat order or text alone as the key.
- Opening a chat may mark it read; don't use unread marker as the only indication of new messages.
- Live browser errors/partial pagination require a distinguishable failure state, not "zero messages".
- The manual test sender records durable `sending/unknown` before one click and never retries an uncertain attempt. A production sender still requires verified message identity/direction and fresh conversation evidence.
- `watch` is a low-frequency loop; for a single-shot VPS timer use `once`. Implement single-instance process lock before production.
- Remote Chrome MCP is an optional browser host/human handoff, not a business-logic dependency.

See `docs/contracts.md` and `docs/recon-playbook.md`.



## Offline reply packet (not a live composer)

The current Humanizer adapter can prepare a listing-specific request from approved
facts, a typed offer, voice preferences, the repository Sales Playbook and a
validated `SalesRuntimeContext`. The runtime snapshot carries quote/acceptance
state, checked availability, confirmed slot, verified client timezone, contact
state, opt-out and manual-review flags. It is supplied by trusted application
logic; the model must not infer it from buyer text.

Only the synthetic `chat-synthetic` command reaches a provider, and that provider
is always local `MockProvider`. Live message history is still unavailable under
the reader's G2 gate, so no production reply or follow-up generation is wired.
