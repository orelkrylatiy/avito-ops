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

## Draft and outbound lifecycle (future)

`needs_review -> approved -> sending -> sent`, or `rejected`. Any uncertainty after an outbound click results in `unknown`; reconciliation happens through fresh on-screen outbound evidence before any further action. Manual approval is explicit per message and per body (changing text invalidates approval). No auto-followups in the first version.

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

## Telegram contract (future)

Transport-neutral lead event: `source=avito`, stable `chat_id`, optional `listing_id`, last-inbound ID, preview (PII-minimized), status, `observed_at`. Store an idempotency key before posting to Telegram. Never post raw browser session data or secret-bearing URLs.

## Listing contract

Separate `harness/example.manifest.json` and `skills/avito-card-creation/SKILL.md`. No shared queue with messenger; publication has its own durable ledger, evidence check and approval. No mass duplicates or automatic paid steps.



## Offline Humanizer request packet

The listing profile is the source of approved static facts and contains:
- `facts`: verified tutor/listing facts;
- `offer`: optional typed price, price policy, trial terms, platform and contact policy;
- `business_rules`: listing-specific constraints;
- `voice` and `voice_examples`: speaking style only;
- `playbook_id`: a repository Markdown Sales Playbook loaded by exact ID.

The listing's `language` field is the language of the outgoing chat text,
not the language being taught (for example, Russian for a Russian-language Avito
conversation about Slovak lessons).

A request builder combines those fields with the ordered conversation and a
`SalesRuntimeContext`. The runtime object is trusted application state, not a
summary inferred by the language model. It may contain the current or already
quoted price, explicit price state, whether a counteroffer was used, availability
status and exact checked slots, a confirmed trial slot, verified client timezone,
contact state, refusal/opt-out, manual-review and follow-up-attempt flags, and the
current sales stage.

Price precedence is: already quoted price -> explicit runtime override -> listing
offer -> an integer `facts.price_rub`. If no approved price exists, the model is
told not to invent one. An unknown price unit stays unknown. Availability can be
offered only when status is `available` and at least one exact slot is supplied;
`unknown` and `none` do not produce a slot. The listing timezone is not treated
as a verified client timezone. A confirmed slot and an accepted quote are carried
forward without reopening them. Opt-out, refusal, manual review and an already
used follow-up block the corresponding request.

The complete listing playbook is included as a trusted business rule, outside the
framework's bounded JSON context, so long playbooks cannot silently truncate the
runtime decision fields. Voice preferences are passed through `VoiceProfile`.

This request packet is currently an **offline contract only**. The
`chat-synthetic` command uses synthetic fixtures and `MockProvider`; it does not
read live chats, invoke an external model, send messages or unlock G4. Live reply
generation and follow-up remain blocked until the reader contract and G2
acceptance criteria are met.
