# Messenger contracts and state semantics

## Reader contract

An adapter implements async `read_chats() -> list[Chat]`.

`Chat`: stable `chat_id`, visible `title`, optional `listing_id`, ordered `messages`.

`Message`: stable `message_id`, verified `direction` (`in`/`out`), text and optional timestamp `at`.
When provided, `at` must include an explicit timezone and is converted to UTC
before ingestion; an empty value means unknown and cannot schedule a follow-up.
Existing stored rows are not automatically migrated by this normalization.

For a complete verified snapshot, the normalizer discards an event explicitly
classified as `platform_system` only when its observed source marker is
`platformMessage/text`. Unknown or contradictory event classifications fail closed.
This is an offline normalization contract, not a claim that the live browser
reader can currently classify every Avito system event or collect complete history.

Live image messages are retained only when Avito exposes a stable message ID,
sender direction, channel match, ordering and timestamp. Their model context is a
fixed marker stating that an image was attached and its content was not inspected;
the worker does not download the image, infer its contents or claim to have seen it.
Other non-text event types remain unsupported and fail closed.

This model is an initial contract; future parsing may introduce an explicit source timestamp, attachments, pagination cursor and account ID **with backward-compatible migration**.

## Mandatory evidence before returning an empty list

- Avito origin and intended account verified.
- User logged in; not a login/CAPTCHA/consent/security page.
- Inbox application completed loading.
- UI shows an explicitly empty inbox (not a spinner, stale tab, timeout, unread-only filter or failed virtual list).
- Pagination/virtualization checked enough to avoid dropping older/newer items.

If any check fails, raise a typed error and do not advance ingestion checkpoint.

## Ingestion

`bootstrap`: one-time historical import with no lead tasks. `once`: for each chat, save previously unseen messages, create one review task only if its latest message is a **new incoming**. The uniqueness constraints prevent duplicate tasks on repeated polls. Changes to live message ordering must not cause repeated IDs.

No side effects on the website are required for fixture ingestion.

## Draft and outbound lifecycle

Review-only drafts use `needs_review` and never send. Autonomous replies require an explicitly enabled route whose persona has `language=ru`; this is the output language even when the advertised subject is Slovak. Humanizer output is checked for Russian, retried once with a Russian-only instruction, and blocked if the retry still fails. The sender repeats the language check before reserving a single-use attempt. The production outbox reserves one immutable body per source message, changes to `sending` before a single UI click, then requires fresh visible evidence with a stable outgoing message ID to mark `sent`. Any uncertainty after click becomes `unknown` and is never retried. Follow-up attempts are recorded per conversation, including successful sends and uncertain attempts. Verified history with multiple seller messages after the latest client message conservatively counts as a prior manual follow-up and blocks another automated follow-up.

Provider transport failures are retried twice within the Humanizer call. If generation still fails, a durable retry record is keyed to the exact inbound message and retried with backoff for up to five generation attempts within six hours of the first failure. Each retry requires a fresh verified read of that same current conversation. A newer message cancels the older retry. This retry ends before reserving/sending; it never retries a click or an unknown send outcome.

An agent must **not** set `sent` merely because a DOM button was clicked or because a network call returned HTTP 200.

`FollowupOutbox` remains an offline, single-use approval-state building block
for follow-up drafts; it has no browser sender or live approval interface.
Separately, `send-test` is a manual one-shot UI test path limited to the exact
`AVITO_TEST_CHAT_ID` configured in the private environment. It does not use
Humanizer, process live leads, or send follow-ups. The owner types the exact
message and confirms `SEND <full-channel-id>` in the terminal. `guarded_send`
validates the allowlist, visible account, exact target chat, unchanged reviewed
body and explicit confirmation; it is no longer an unconditional refusal.
The sender persists `sending` before one UI click and marks an interrupted or
ambiguous attempt `unknown`. It never retries. Success requires the exact new
message text to appear in the thread and the composer to clear. This UI evidence
is sufficient only for a manually selected test send, not for automatic reply
processing or production delivery guarantees.

## Telegram new-message notifications

After verified ingestion, each newly seen inbound stable message ID creates one
durable `telegram_notification_outbox` row. Historical bootstrap never creates
notifications. Repeated polls use the `(chat_id, source_message_id)` uniqueness
constraint and cannot enqueue duplicates. Telegram delivery requires
`AVITO_TELEGRAM_BOT_TOKEN`. Private users subscribe with `/start` and opt out
with `/stop`; group chats are not subscribed. The bot sends one friendly,
generic acknowledgement for every received Telegram message, including group
messages, without storing its text. A durable acknowledgement outbox keyed by
Telegram `update_id` prevents duplicate replies.

Notifications contain a generic new-message alert and an Avito chat link. They
never include buyer text, buyer name, message IDs, or browser/session data. The
deterministic idempotency key is stored before network delivery. The sender
records `sending` before its single attempt per subscriber; confirmed responses
become `sent`, and ambiguous/network-failed responses become `unknown` and are
never retried automatically because Telegram's send endpoint has no idempotency
guarantee.

## Listing contract

Separate `harness/example.manifest.json` and `skills/avito-card-creation/SKILL.md`. No shared queue with messenger; publication has its own durable ledger, evidence check and approval. No mass duplicates or automatic paid steps.



## Sales Engine and Humanizer contract (implementation status: live verification pending)

### Private listing and persona configuration

Real business context is loaded from ignored local files; it is not embedded in
the code or committed repository content.

The listing manifest uses schema_version 2 and contains routing only:

~~~json
{
  "schema_version": 2,
  "listings": [
    {
      "id": "<verified-avito-listing-id>",
      "name": "<exact-visible-title>",
      "aliases": ["<exact-alternative-title>"],
      "persona_id": "example-tutor",
      "enabled": false,
      "timezone": "Europe/Moscow"
    }
  ]
}
~~~

The matching private persona file is .avito-local/personas/example-tutor.json
(schema_version 1). It contains language, Humanizer profile, domain, approved
facts, typed offer, business rules, persona-specific positioning/instructions,
voice, voice examples and follow-up/quiet-hours settings. A persona can be
referenced by multiple listing titles; the route manifest does not duplicate
those facts.

One shared private file, .avito-local/sales-playbook.md, contains the owner's
general sales strategy and is supplied to every selected persona. It is loaded
as runtime data, not a Python/JavaScript constant or a tracked repository
prompt. The persona file adds niche-specific positioning and verified facts.
Conversation-specific facts and progress belong in the per-chat SQLite
SalesRuntimeContext, never in the shared playbook or persona profile.

Default paths are configurable with AVITO_LISTING_CONFIG_PATH,
AVITO_PERSONA_DIR and AVITO_SALES_PLAYBOOK_PATH. The default persona directory
is a personas/ sibling of the listing manifest; the default shared strategy
path is .avito-local/sales-playbook.md. The entire .avito-local/ directory is
Git-ignored. docs/examples/ contains placeholders only.

Legacy schema_version 1 inline listing configurations remain readable during
migration only when they do not reference repository playbook_id. The old
repository-playbook lookup has been removed. New configuration must use
schema_version 2 and private persona files.

The listing/persona language field is the language of outgoing chat text, not
the language being taught. Customer-facing replies and follow-ups for this
deployment are Russian-only (`language=ru`).

`sales_engine.py` is the project-owned business layer. It receives a typed
`SalesRuntimeContext` maintained by trusted application logic and returns a
`SalesPlan`: allow/block result, action, stage, message type, objective, dynamic
context and business rules. It owns price precedence, one-time counteroffer
eligibility, trial terms, verified availability, confirmed time, timezone,
contact policy, refusal/opt-out, manual-review and follow-up checks. It does not
generate text or access the browser.

The Sales Engine also classifies a small set of high-confidence signals in the
latest inbound message (direct price/trial/scheduling question, price objection,
refusal or explicit opt-out) and selects the corresponding action. Unrecognized
text falls back to the trusted stored stage. This is intentionally a narrow
deterministic router, not an NLP classifier; the conversation is still passed to
Humanizer for natural-language formulation.

The SalesPlan objective is a stable action key (for example,
answer_and_discover_goal or coordinate_time), not a natural-language prompt.
Detailed sales strategy and wording guidance come from the private shared
sales-playbook file and the selected persona instructions. Do not add persona
copy or general sales scripts to sales_engine.py; keep only deterministic state,
validation and safety constraints in code.

The Humanizer adapter only converts a SalesPlan and verified ordered messages
to `CommunicationRequest`, maps the configured voice profile, and invokes
generation. It must not contain sales decisions or independently change offer
terms. The framework's internal planner can tune response format/length, but
the commercial action and constraints come from SalesPlan. The Worker remains
responsible for verified reading, durable state and delivery.

Price precedence is: already quoted price -> explicit runtime override -> listing
offer -> positive integer `facts.price_rub`. If no approved price exists, the
Sales Engine marks price as unavailable. An unknown price unit remains unknown.
Availability is offered only when status is `available` and exact checked slots
are supplied; `unknown` and `none` never produce a slot. The listing timezone
is not treated as a verified client timezone. A confirmed slot and accepted
quote are preserved. Opt-out, refusal, manual review, closed/booked state and an
already used follow-up block the corresponding follow-up task.

Store persists the typed SalesRuntimeContext in a dedicated SQLite row keyed by
chat ID and listing ID. Saving requires an ingested verified chat and a matching
listing route; changing the listing or making the route unresolved invalidates
the stored state. Missing state is returned as absent, never guessed. The Sales
Engine derives limited goal, contact request/receipt and prior-price-response
signals from the verified recent transcript to prevent repeated asks. It does
not retain handles or extracted customer text. Price acceptance and agreed
trial slots are not inferred from arbitrary free text: the deterministic checks
require a configured price or exact configured slot in the prior seller turn,
followed by a clear affirmative reply. Availability, level, refusal and opt-out
are not inferred from arbitrary free text.

Personas may configure a `trial_schedule` with Moscow-time weekday/weekend
windows and ordered proposal times. The Worker offers one unused configured
start time for tomorrow and labels it as a proposal, not a completed booking.
It treats the slot as agreed only when the client's next verified message
clearly accepts that exact proposal. It then states the configured free-trial
and regular price terms and waits for explicit price approval. An external
contact request is allowed only after both the exact slot and the price are
approved. These agreements remain in the verified conversation history; the
Worker does not create an external calendar event.

The shared private sales strategy and selected persona instructions are included
in the SalesPlan's trusted business rules, not embedded into the bounded JSON
context. The adapter forwards those rules without making business decisions.

**History limit:** autonomous mode configures the Humanizer Framework to forward
at most 50 recent messages / 24,000 characters. This does not claim complete
thread history; the browser must first verify the bounded ordered window.

The synthetic command remains an offline check. A read-only live scan on
2026-12-01 passed 17 of 17 enabled Slovak dialogs after recognizing one image
attachment as uninspected metadata. This scan did not call a generation provider
or send a message; VPS behavior remains unverified.

## Conversation facts and memory updates (planned, not implemented)

The current implementation does **not** extract facts from live Avito messages.
`SalesRuntimeContext` is trusted application state and is persisted only when
explicitly supplied for a verified chat and its current listing. Do not treat
a model-generated summary as trusted state.

The preferred future G4 design is one Humanizer generation call returning a
strict structured envelope:

```json
{
  "reply": "Text intended for the customer",
  "facts_patch": [
    {
      "field": "client_goal",
      "value": "Поступление в Словакию",
      "source_message_id": "verified-message-id",
      "evidence_quote": "Хочу поступить в университет в Словакии"
    }
  ]
}
```

The schema is closed: unknown fields, invalid types, missing source IDs or
evidence quotes that are not literal substrings of the referenced verified
message must be rejected. A fact patch may contain only explicitly stated,
low-risk profile facts such as `client_goal`, `current_level` and
`preferred_time`. Unknown or unstated values are omitted, not guessed.

The model must not update price/price acceptance, counteroffers, availability,
confirmed trial slots, timezone, contact-received, refusal, opt-out or
do-not-contact state. Those values affect commercial or operational decisions
and remain controlled by deterministic checks or human confirmation.

This is a design target, not a feature claim. It deliberately avoids a separate
LLM call solely for memory extraction. If the selected provider/framework cannot
enforce the structured response contract, no patch is applied and the Worker
must not silently add a second extraction call. Live message ingestion and live
Humanizer generation remain blocked until G2 acceptance.

