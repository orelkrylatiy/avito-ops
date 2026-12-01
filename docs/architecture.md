# Architecture: capture != decide != send

## Scope

Read Avito Messenger through the account owner's dedicated browser, store verified
conversation events locally, route each dialog to an explicitly configured persona,
and later prepare review-only replies. Listing Harness is a separate, on-demand
workflow used only when the owner explicitly requests ad preparation or editing.

## Current execution paths

```text
Dedicated Chrome profile (owner-authenticated; CDP on loopback)
       |
       +--> list observer (implemented)
       |       stable channel IDs + preview/read metadata
       |       unread activity is only a candidate, not a message
       |
       +--> passive list observer
       |       stable channel IDs + preview/read metadata
       |
       +--> title-routed conversation reader (implemented; may mark dialogs read)
               opens exact enabled listing routes; may mark dialogs read
               reads at most 50 recent message objects from rendered React state
               checks stable message ID, owner participant, direction and epoch time
                         |
                  SQLite inbox + idempotent reply/follow-up outbox
                         |
                  Sales Engine -> Humanizer (50 messages / 24k chars)
                         |
                  single-click sender -> visible outgoing message ID check
                  uncertain result => unknown; no retry
```

The passive list observer remains list-only. The routed reader extracts Avito's
stable message IDs and author/timestamp fields from the rendered React message
objects; one live chat showed 16 unique IDs that survived refresh. The bounded
reader passed 17 of 17 enabled Slovak dialogs in a read-only scan after image
events were represented as uninspected attachment metadata. Other unsupported
event types still fail closed. On 2026-12-01 the sender confirmed historical live replies
and follow-ups through fresh visible outgoing IDs. A script audit found mostly
Cyrillic output under the earlier `sk` setting prompted a correction: the persona
language now controls output language and must be `ru` for autonomous sends.
Generated text and the sender both enforce Russian; a second invalid generation
fails closed. The separate VPS deployment is being checked independently.

## Component boundaries

| Component | Responsibility | Must never do |
| --- | --- | --- |
| Reader adapter | Read verified browser state and produce bounded stable IDs, direction and order | Draft/send, store DB state, decide price |
| Conversation-list observer | Record visible stable channel IDs and conservative preview signals | Invent message IDs/counts or treat unread as proof of a customer message |
| Listing router | Resolve a visible dialog ad title to one configured listing profile | Guess on unknown/ambiguous titles; read buyer message bodies |
| Core | Select newly observed verified messages and create review tasks | Depend on CSS selectors |
| Store | Transactional ingestion, uniqueness, bootstrap flag, draft lifecycle and per-chat sales state | Parse Avito HTML |
| Sales Engine (project-owned) | Own conversation state, sales stages, price/offer rules, next action, follow-up eligibility and dynamic prompt packet | Generate natural-language text, read browser DOM, send messages |
| Humanizer adapter | Map a prepared SalesPlan to framework request types and invoke text generation | Decide price, discount, stage, booking, contact policy or follow-up eligibility |
| Future fact-patch validator | Validate model-proposed, source-backed low-risk conversation facts | Trust free-form model output or update commercial/operational state |
| Autonomous orchestrator | Connect verified messages, Sales Engine, Humanizer, outbox and sender for the enabled Slovak route | Other routes/languages, unsupported facts, duplicate attempts |
| Test sender | Execute one manually typed, explicitly confirmed UI send to `AVITO_TEST_CHAT_ID` | Arbitrary chats, AI drafts, blind retries |
| Autonomous sender | Execute one owner-authorized reply/follow-up after fresh source-message verification | Unverified direction, stale body, blind retries |
| Listing Harness | Prepare/edit/publish only after authorization | Messaging or changing ad spend |

## Durable facts and current guarantees

- `messages` has primary key `(chat_id, message_id)`; `drafts` has a unique
  `(chat_id, source_message_id)` key.
- Fixture ingestion exercises bootstrap and idempotency. Live evidence verifies
  message IDs, authors and timestamps in 16 routed conversations; one route
  remains blocked on an unsupported recent event.
- A task is created only when the latest verified observed chat message is
  incoming and newly discovered.
- The passive list observer still does not expose message text. The routed reader
  does, and autonomous mode passes the latest 50 messages to Humanizer.
- `route-scan` uses exact listing names/aliases and persists title evidence per
  channel. Unknown, ambiguous, conflicting or disabled listings stay in manual
  review. The scanner opens dialogs and may mark them read.
- `Store.ingest` writes transactionally. A live DOM mismatch raises
  `ReconRequired` rather than returning an empty list.
- The CLI prints counts/IDs, not private message bodies.
- The DB directory/file are private. On POSIX, the Store already holds a
  single-instance OS lock; every Worker command sharing that DB must respect it.
- The manual test sender persists `sending/unknown` before one UI click and
  never retries an uncertain attempt. The autonomous sender has a separate
  durable outbox; live replies and follow-ups were verified by visible stable IDs.
- The local systemd unit is disabled. The private environment requests Xvfb for
  Chrome launch; live isolation and message parsing are verified, but generation
  and outbound language are not. VPS deployment has not been validated.

## Private sales configuration and persona resolution

Real account and sales context is runtime data, not source code or tracked
repository content. The default local layout is:

~~~text
.avito-local/
  sales-playbook.md       # shared sales strategy for configured accounts
  listings.json           # Avito listing IDs/titles/aliases -> persona_id
  personas/
    <persona_id>.json     # facts, offer, positioning, voice and automation
  worker.sqlite3          # verified per-chat state
~~~

The listing router reads only the route manifest. A unique exact title/alias
match selects a persona ID; listing_config.py loads that persona's JSON from
the configured private persona directory. The persona file is the sole source
for its approved facts, offer, niche positioning, business rules, voice,
examples and follow-up settings. One private shared sales-playbook file is
loaded separately and supplied to every configured persona. No tutor facts,
prices, contact handles, persona copy or account-specific instructions belong
in Python/JavaScript constants, tracked docs or real test fixtures.

Paths are configurable with AVITO_LISTING_CONFIG_PATH, AVITO_PERSONA_DIR
and AVITO_SALES_PLAYBOOK_PATH. For another Avito account, point the listing
config and persona directory at that account's private files; the shared
strategy path can remain common. The entire .avito-local/ directory is
Git-ignored. docs/examples/ contains placeholders only.

Schema v2 listing manifests contain routing fields only: id, name, aliases,
persona_id, enabled and timezone. Persona JSON schema v1 contains language,
humanizer_profile, domain, facts, offer, business_rules, persona_instructions,
voice, voice_examples and automation. Legacy inline schema v1 is read only
for migration; repository playbook_id loading has been removed. See
docs/contracts.md.

The Messenger Worker and Listing Harness are independent. The Harness is
invoked only for an explicit ad-creation/editing task; it is never part of
inbox polling, persona selection, Sales Engine or reply generation.

## Sales decision, conversation state and generation

listing_config.py loads the private route manifest, selected persona and
shared private sales strategy. sales_engine.py owns SalesRuntimeContext,
deterministic stage/action selection, price and trial validation, verified
scheduling/contact constraints, refusal/opt-out handling, follow-up eligibility
and the dynamic SalesPlan. It checks a narrow set of high-confidence
latest-message signals (price/trial/scheduling questions, price objections,
refusal and explicit opt-out); unknown intent falls back to the saved stage.
It has no Humanizer or browser dependency. Generic safety and validation logic
may remain in code; commercial facts and persona-specific sales instructions
must remain external data.

`store.py` persists typed state per verified chat/listing. It invalidates state
if the chat is ingested under another listing or its cached listing route changes.
The live reader verifies and supplies the transcript. Sales Engine derives only
limited goal/contact/previous-price-response markers from those verified recent
turns to avoid asking the same question twice; it does not persist handles or
customer text from those heuristics. Price acceptance, availability, confirmed
slots, level and refusal still require explicit trusted state or deterministic
signals.

`humanizer.py` validates the message envelope, maps the SalesPlan into
`CommunicationRequest`, maps the configured voice profile and invokes the
text-generation framework. It does not choose the sales action or change
commercial terms. The Worker owns verified ingestion, persistence, approval
and future delivery.

The pinned Humanizer Framework forwards at most the last 8 conversation
messages / 5,000 characters and clips JSON context to 3,500 characters. A longer
history supplied to the adapter is therefore not necessarily visible to the
model. Critical historical facts must be preserved in project-owned state before
live generation is enabled.

### Planned conversation-fact extraction (not implemented)

The default design is **one model call for a reply**, not a second LLM call
solely to extract memory. Once G2 is accepted, the preferred G4 contract is a
strict structured response containing both `reply` and an optional
`facts_patch`. The patch must cite verified source message IDs and include a
literal evidence quote that the Worker can check against the source message.

Only explicitly stated, low-risk facts such as client goal, current level and
preferred time may be candidates for automatic persistence after schema and
provenance validation. The model must not set quoted/accepted price, counteroffer,
availability, confirmed trial slot, timezone, contact-received, refusal,
opt-out or do-not-contact state. Those remain under deterministic rules or
human confirmation.

This is a target contract, not current behavior. If the pinned provider/framework
cannot guarantee the structured schema, reject the structured result and leave
state unchanged; do not scrape arbitrary prose or silently add another model
call. No live conversation text currently reaches Humanizer.

## Known future design edges

- Multiple new incoming messages in one poll become one review task for the last
  message of that chat. Preserve verified history for drafting and avoid repeated
  notifications.
- Message IDs can be missing in Avito DOM. The future adapter must derive stable
  IDs only from proven stable elements; identical texts and timestamps are a
  required test. Never use chat order or text alone as the key.
- Opening a chat may mark it read; do not use unread marker as the only indication
  of new messages.
- Live browser errors/partial pagination require a distinguishable failure state,
  not "zero messages".
- The existing POSIX database lock is implemented. Test crash/restart behavior;
  do not implement a bypass or start overlapping Worker processes.
- `watch` and `list-watch` are foreground loops. The existing Systemd
  templates run only list metadata scans; they do not enable message processing.
- Remote browser hosting is an optional infrastructure choice, not a
  business-logic dependency.

See `docs/contracts.md`, `docs/recon-playbook.md`,
`docs/work-plan.md` and `docs/deployment.md`.
