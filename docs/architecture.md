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
| Store | Transactional ingestion, uniqueness, bootstrap flag, draft lifecycle and per-chat sales state | Parse Avito HTML |
| Sales Engine (project-owned) | Own conversation state, sales stages, price/offer rules, next action, follow-up eligibility and dynamic prompt packet | Generate natural-language text, read browser DOM, send messages |
| Humanizer adapter | Map a prepared SalesPlan to framework request types and invoke text generation | Decide price, discount, stage, booking, contact policy or follow-up eligibility |
| Composer (future) | Connect verified messages + persisted state to review-only drafts | Bypass G2, confirm unverified slots, send automatically |
| Test sender | Execute one manually typed, explicitly confirmed UI send to `AVITO_TEST_CHAT_ID` | Arbitrary chats, AI drafts, blind retries |
| Production sender (future) | Execute one approved reply after fresh verified reader evidence | Unverified direction, stale drafts, blind retries |
| Listing Harness | Prepare/edit/publish only after authorization | Messaging or changing ad spend |

## Durable facts

- `messages` has primary key `(chat_id, message_id)`.
- `drafts` has unique `(chat_id, source_message_id)`.
- Historical first snapshot is recorded by `bootstrap`, **not** turned into leads.
- A task is created only when the latest verified observed chat message is **incoming and newly discovered**.
- Current live task text is NULL and Humanizer is not connected to live chats. The manual `send-test` path accepts only owner-entered text for an allowlisted test chat; it cannot send generated lead replies.
- Sales Engine and Humanizer have separate responsibilities. The project-owned Sales Engine produces a deterministic SalesPlan from approved listing data and trusted conversation state; the thin Humanizer adapter only maps that plan and the conversation to framework types and invokes generation. `chat-synthetic` exercises the boundary with MockProvider only; it is not connected to the live reader or sender.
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





## Sales decision and generation boundary (offline-only)

`listing_config.py` loads approved listing facts, typed offer terms, voice
preferences and the Markdown playbook selected by exact `playbook_id`.
`sales_engine.py` owns `SalesRuntimeContext`, stage/action selection, price and
trial rules, verified scheduling/contact constraints, refusal/opt-out handling,
follow-up eligibility and the dynamic SalesPlan. It checks a narrow set of
high-confidence latest-message signals (price/trial/scheduling questions,
price objections, refusal and explicit opt-out); unknown intent falls back to
the saved stage. This module has no Humanizer or browser dependency.

`store.py` persists the typed state per verified chat/listing. It invalidates
state if the chat is ingested under another listing or its cached listing route
changes. State is currently supplied explicitly; the live reader does not yet
extract goal, level, price acceptance, refusal, contact or scheduling facts.

`humanizer.py` is a thin adapter: it validates the message envelope, maps the
SalesPlan into `CommunicationRequest`, maps the configured voice profile, and
calls the text-generation framework. It does not choose the sales action or
change commercial terms. The Worker owns verified ingestion, persistence,
approval and future delivery.

The pinned Humanizer Framework passes at most 8 conversation messages / 5,000
characters to its provider and clips JSON context to 3,500 characters. A longer
history supplied to the adapter is therefore not necessarily visible to the
model. Critical historical facts must be preserved in project-owned state before
live generation is enabled.

`chat-synthetic` validates Sales Engine -> adapter -> prompt preparation with
synthetic data and a local MockProvider only. It never reads live chats, calls an
external model, or sends messages.
