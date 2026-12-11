# Avito Ops — browser worker + guarded listing harness

Small, local-first project for the owner of an Avito account. **No Avito Developer API, no React app, no FastAPI backend.** Two deliberately separate workflows:

1. **Messenger Worker (primary):** scans inbox conversations through the owner's dedicated browser, routes them by verified listing title/ID, monitors Telegram opt-ins, and sends autonomous Russian replies on enabled routes. Slovak is the lesson subject; Russian is the customer-facing language.
2. **Listing Harness (on demand, separate):** the Node helper, manifest, ledger and Playwright CLI for preparing or editing an ad. Use it only when the owner explicitly asks for a listing task. It is not part of Messenger polling, lead handling or reply generation. Publication and paid actions still require explicit authorization.

## What is actually working now

- Python CLI with reproducible offline fixture ingestion.
- Fixture-backed bootstrap semantics: the initial historical snapshot creates no lead tasks.
- SQLite uniqueness and transactional ingestion prevent duplicate fixture messages/tasks.
- Typed inbound/outbound message contracts prevent fixture processing from treating seller replies as new leads.
- Read-only CDP connectivity and inbox-state probe against the user's existing Chrome.
- Read-only list scan loads lazily appended list rows by scrolling the page, restores
  the original scroll position, and never opens conversations. It records channel IDs,
  preview timestamps, seller receipt markers and a conservative unread signal. The
  signal requires both `data-read=false` and Avito's `message_unread` preview class;
  an unread channel is reported as a candidate, never assigned a fabricated message ID.
- Existing listing Harness and its offline tests.
- Shared terminology is defined in [docs/glossary.md](docs/glossary.md).
- Sales Engine -> Humanizer pipeline: Avito Ops owns the sales decision,
  offer rules, per-chat state and Sales Playbook. Humanizer receives the prepared plan,
  approved context, voice profile and conversation, then generates text through a provider.

The live UI exposes stable message IDs, author IDs and timestamps in rendered
React message objects. Earlier checks covered 17 of 17 configured dialogs and
image events represented only as uninspected metadata. A historical audit found
that earlier replies were often Cyrillic despite the `sk` setting; the output
language is now explicitly Russian, validated after generation and rechecked
before sending. On 2026-12-01 the VPS systemd service was switched to full mode
at commit `2f650d7`. Russian generation and a Telegram recipient still need a
live end-to-end confirmation. Historical evidence and limits are in the
[live run report](docs/reports/2026-12-01-slovak-autonomous-live-run.md).

The passive list observer does not read messages. The autonomous Russian path
uses a page-local `MutationObserver` on the inbox list and checks the first
`AVITO_WATCH_TOP_ROWS` visible rows (10 by default) without scrolling. It watches
row identity, `data-read`, date, status markers and preview text, and wakes on a
change; a 60-second timeout remains for Telegram polling and recovery. It opens
an exact configured route only when that row is new, its metadata changes, or a
follow-up is due. It limits each opened
context to the latest 50 messages, checks direction against the visible account
participant, and fails closed on unknown events or routes. Direct questions
about whether the seller is a bot or AI are held for manual review and sent to
Telegram without an automatic reply. WebSocket diagnostics remain metadata-only.
See [the redacted reconnaissance report](docs/reports/2026-12-01-slovak-recent-window-recon.md).

The regular `list-watch` command (including `./scripts/run-worker.sh monitor`) starts
passive WebSocket metadata logging by default. Disable it with
`--no-socket-diagnostics`; the standalone `socket-diagnostics` command is opt-in.
Logs are bounded and private: direction, payload size, JSON top-level field names,
validated static-looking `method`/`event` labels, and sanitized host/path labels.
They never include frame values, request IDs, `params`, `result`, URL query strings,
tokens or message text. Observation runs in five-minute windows and reattaches
between them, retrying after 30 seconds on errors. At most 10 files of 256 KiB are
kept; files older than the selected retention (24 hours by default) are deleted
when diagnostics next run. Existing sockets may have an unknown endpoint because
they predate attachment. **This is diagnostics only:** it does not identify
new-message events, wake the reader, trigger DOM checks, or send messages.

To run one bounded diagnostic manually:

```bash
set -a; source .env.local; set +a
avito-worker --db .avito-local/recon-2026-11-29.sqlite3 socket-diagnostics --duration 30
```

## Quickstart: offline

Requires Python 3.11+ and Node.js 20+ (for listing Harness).

```bash
python3 -m venv .venv
. .venv/bin/activate
pip install -e .
python -m unittest discover -s tests -p 'test_*.py'
node --test harness/*.test.mjs

avito-worker --db .avito-local/demo.sqlite3 bootstrap --fixture tests/fixtures/inbox-initial.json
avito-worker --db .avito-local/demo.sqlite3 once --fixture tests/fixtures/inbox-new.json
avito-worker --db .avito-local/demo.sqlite3 tasks
```

The example is synthetic; it does not contact Avito or Telegram. On rerun, no duplicate task is created.

## Chrome connectivity

Authenticate manually in the dedicated Chrome profile before monitoring. Bind CDP to loopback only. With the optional Playwright package installed:

```bash
pip install -e '.[browser]'
avito-worker probe-cdp --cdp http://127.0.0.1:9222
```

On the current Work Chrome profile, load private settings with
`set -a; source .env.local; set +a`; that file points at loopback port 9224 and
is excluded from Git. The probe confirms only CDP reachability and Avito tab
count. It does not read or modify conversations.

`avito-worker open-messenger` attaches to the existing Work Chrome and opens
the inbox page. If Chrome is stopped, it starts Chrome with the configured
profile and opens that same page. `once`, `bootstrap` and `watch` do this
automatically before reading. Set `AVITO_EXPECTED_ACCOUNT_NAME` in the private
environment so each live run checks the visible seller profile. Passive list
commands do not open conversation rows. The separate `route-scan` command, and
`list-watch --route-dialogs`, deliberately open a bounded set of unmapped or
stale dialogs to read only the displayed ad title; this may mark a dialog read.
The separate `send-test` command can open only the allowlisted
`AVITO_TEST_CHAT_ID` and sends only after interactive owner confirmation. If
the account needs login or CAPTCHA, stop and complete it manually in the visible
browser. The autonomous sender uses one durable attempt per source message and
never retries an uncertain click.

`once --cdp` and `bootstrap --cdp` require `--expected-account-name` (or
`AVITO_EXPECTED_ACCOUNT_NAME`) to match the visible profile. They open exact
enabled Slovak routes as part of the read and may mark them read. Run only one
worker against the Chrome profile and SQLite DB.

**Never expose the CDP port, VNC or the Chrome profile publicly.** Use SSH tunneling / authenticated private remote access for VPS. If Avito requests login or CAPTCHA, stop and let the user use the same visible browser.

## Commands

| Command | Behavior |
| --- | --- |
| `bootstrap --fixture FILE` | First-time historical snapshot; creates **zero** review tasks |
| `once --fixture FILE` | Ingest changed snapshot, create tasks for new inbound messages and eligible follow-up schedules |
| `watch --fixture FILE --interval 900` | Repeat offline tests at interval (>=60 seconds) |
| `autonomous --interval 60` | Bootstrap once, then automatically reply to eligible inbound messages and send at most one eligible follow-up per conversation |
| `bootstrap --cdp URL` | Import current Slovak recent-message windows without creating reply tasks |
| `watch --cdp URL --interval 60` | Re-scan configured routes, ingest verified new messages and deliver Telegram notifications; no Avito replies |
| `tasks` | List review task IDs and chat IDs, not private message texts |
| `probe-cdp --cdp URL` | Connectivity and count of Avito tabs, nothing more |
| `open-messenger` | Reuse/start the configured Work Chrome and open the inbox page |
| `list-bootstrap` | Seed IDs from currently visible rows; creates no message tasks |
| `list-once` | Record visible rows and report previously unseen stable channel IDs |
| `list-watch --interval 60` | Foreground list observer with a one-minute interval and passive socket metadata logging; no replies |
| `route-scan --limit 25` | Open unmapped or stale dialogs, read only the displayed ad title, and persist a unique title/alias route; opening may mark a chat read |
| `listing-routes` | Show disabled, ambiguous and unresolved title routes for manual review; prints channel IDs and ad titles only |
| `chat-synthetic --fixture FILE` | Build and validate a synthetic reply request with MockProvider only; never sends |
| `inspect-send-ui --chat-id ID` | Inspect composer/button candidates in the configured test conversation; may mark it read, never sends |
| `send-test --chat-id ID` | Send one manually typed message only to `AVITO_TEST_CHAT_ID`, after full-ID confirmation |

The SQLite file contains message bodies and must be treated as sensitive. The database uses a private directory/file and Linux single-instance lock; a shared existing directory is rejected rather than chmodded. Paths under `.avito-local/` are ignored by Git.

To run passive list monitoring, use `./scripts/run-worker.sh monitor`. The
autonomous Russian command `./scripts/run-worker.sh full` runs the enabled route
without per-message review, as requested by the owner. It opens
the exact configured dialogs and can mark them read. It uses the owner's private
persona and Humanizer provider chain. The sender persists a single-use attempt,
clicks once, and requires visible outgoing-message evidence with a stable new ID;
an uncertain outcome becomes `unknown` and is never retried. Live sends have
been confirmed by fresh visible outgoing IDs; three post-click outcomes were
reconciled read-only before another attempt. The Humanizer now has an explicit
Russian policy; wrong-language, multi-question, combined schedule/contact and farewell
follow-up outputs are blocked. Do not run worker commands
simultaneously against the same profile or DB.

Worker diagnostics also go to `worker.log` beside `AVITO_DB_PATH`, with a 5 MiB
size limit and three rotated backups. The log is created only inside a private
directory and with mode `0600`; systemd journal output remains enabled. Follow-up
logs record scheduling, due candidates, generation/send stages, cancellation
reasons and safe error types without chat IDs or message text. If the DB folder
is not private, file logging is disabled and a warning is sent to stderr/journal.

## Sales Engine + Humanizer boundary

Sales policy lives in Avito Ops, not in Humanizer:

- `listing_config.py` loads listing-to-persona routing plus private persona facts, offer terms, voice and instructions from local files ignored by Git. It also loads one shared private sales strategy file.
- `sales_engine.py` owns the typed per-conversation state, chooses the next sales action, checks opt-out/manual-review/follow-up eligibility, and builds the dynamic prompt packet.
- `store.py` persists the typed SalesRuntimeContext per verified chat/listing in SQLite. State is invalidated when the listing route changes.
- `humanizer.py` is a thin adapter. It maps the already prepared SalesPlan to Humanizer's `CommunicationRequest`, maps the voice profile and conversation messages, and invokes text generation. It does not choose price, discount, sales stage, trial terms or follow-up eligibility.
- Autonomous generation prefers the authenticated OpenCode OpenAI account (`HUMANIZER_OPENCODE_MODEL`) and falls back to the configured HTTP provider chain. Provider failures receive two in-request attempts, then a durable, source-message-keyed retry is scheduled with backoff, a five-attempt cap and a six-hour retry window. Each retry reopens and verifies the exact current conversation before generation.
- Autonomous mode connects the verified reader, Sales Engine, Humanizer, durable outbox and one-click sender for enabled routes with `language=ru`.

The follow-up planner can schedule one follow-up for an unanswered seller
message already present at bootstrap, using its verified timestamp, the private
route delay and quiet hours. A later incoming message cancels the plan. A
conversation-level ledger records each attempted follow-up independently of its
source message ID. Multiple seller messages after the latest client message are
treated as evidence of a prior manual follow-up, so the worker skips that chat.
Successful automated sends are recorded only after a stable outgoing message ID
is visible.

The dynamic packet combines the listing's approved facts and offer with trusted per-chat state: sales stage, goal/level when known, quoted/accepted price, whether a counteroffer was used, checked availability, confirmed trial slot, verified client timezone, contact state, refusal/opt-out and manual-review flags. For direct price, trial, scheduling, price-objection, refusal and opt-out signals, Sales Engine checks the latest inbound message with conservative rules; otherwise it falls back to the stored sales stage. The Sales Engine decides the next action; Humanizer only writes the message for that action.

For the enabled Slovak persona, the first substantive reply asks about the
customer's goal when it is not already clear. A direct price question gets the
configured exact price; a pair rate, when configured, is identified as a regular
lesson option and kept distinct from the free individual trial. The one scheduled
follow-up asks whether tomorrow works for a free one-to-one trial. Scheduling
questions move exact time selection to Telegram without proposing a slot in
Avito. Generated copy rejects exact times and semicolons and strips a final
full stop.

For a redacted example of the exact request structure prepared from a live,
verified conversation (without calling the provider), see the live run report.

The SalesPlan objective is a stable action ID, not a hardcoded text prompt.
Human-readable sales instructions come from the private shared strategy file and
the selected persona profile. Keep code limited to deterministic mechanics,
validation and safety constraints.

Runtime state is persisted only when explicitly supplied for a verified chat and its current listing. Live text is passed to the Humanizer with a maximum of 50 recent messages and 24,000 characters. Do not infer price acceptance, contact receipt, available time or refusal from unverified DOM/list previews.

The worker derives a narrow set of repeat-prevention signals from the verified
recent transcript: whether a goal was explicitly stated, whether Telegram was
already requested or supplied, and whether a price explanation was already sent.
It stores only boolean/contact-stage signals, not extracted Telegram handles or
customer text. This is heuristic and can miss indirect wording. Other facts such
as price acceptance, availability, confirmed slots, level, refusal and opt-out
must not be inferred from free-form history; they stay with deterministic checks
and explicit trusted state. The planned G4 structured `facts_patch` remains a
separate future enhancement.

**Conversation-history limit:** autonomous mode configures Humanizer to forward at most 50 recent messages / 24,000 characters. The browser reader still has to verify a stable, ordered window before any message reaches the model; a longer thread is not assumed complete.

Run the offline request/generation check with synthetic data:

```bash
avito-worker chat-synthetic --fixture tests/fixtures/chat-reply-synthetic.json
```

This command uses only `MockProvider`, returns a synthetic draft and reports `sent=false`. It does not open Chrome, read the database or real conversations, contact an external model, or send anything. It validates Sales Engine decision + adapter mapping + prompt preparation only. Live Humanizer generation is restricted to dialogs that pass the reader contract.

## Autonomous user service

The foreground script now starts or reuses the configured Chrome profile before
monitoring. On Linux with a user systemd manager, Chrome runs as a transient
user service so it survives the short `open-messenger` command. To run the
autonomous Russian worker at user login, install and enable the persistent user service:

```bash
install -m 600 deploy/systemd/avito-worker.service ~/.config/systemd/user/avito-worker.service
systemctl --user daemon-reload
systemctl --user enable --now avito-worker.service
systemctl --user status avito-worker.service --no-pager
```

Stop it with `systemctl --user disable --now avito-worker.service`. The unit
uses the same database and `.env.local` as the foreground script. It reads and
replies only on exact enabled Russian-language routes, may mark opened chats as read, and
restarts after a worker failure up to five times in ten minutes. Do not run
another Worker against the same Chrome profile or DB.

## Manual one-shot test send (test conversation only)

The Worker includes a deliberately separate UI test sender. It does **not** reply to
new leads, use Humanizer, run in the background, or send follow-ups. It sends only
one message typed by the owner, after an exact target/account check and a terminal
confirmation. Configure `AVITO_TEST_CHAT_ID` in the private `.env.local` with the
channel ID of an owner-controlled test conversation. Do not point this setting at
a real customer chat.

Stop `list-watch` and any other Worker process using the same SQLite database
before running either command: the database has a single-instance lock. Keep the
Listing Harness closed as well because both workflows use the same Chrome profile.

Opening a conversation can mark it read. First inspect the UI without sending.
**Stop `./scripts/run-worker.sh` with Ctrl+C before running either command below**:
the watcher and the one-shot commands share the same SQLite single-instance lock
and Chrome profile. Do not run them concurrently.

```bash
set -a; source .env.local; set +a
avito-worker inspect-send-ui --chat-id "$AVITO_TEST_CHAT_ID"
```

The inspection prints only candidate composer/button labels and metadata. If there
is not exactly one recognizable composer and send button, sending stops; share the
redacted inspection output rather than guessing selectors.

To send one manually entered test message:

```bash
avito-worker send-test --chat-id "$AVITO_TEST_CHAT_ID"
```

The terminal asks for the exact text and then requires typing
`SEND <full-channel-id>`. Before the single UI click, the Worker persists an
attempt record containing the target ID and body digest (not the body). It confirms
success only when the exact text appears as a new message node and the composer is
cleared. If the result is ambiguous or the process stops after the click, the
attempt becomes `unknown`; **never retry it automatically**. Check the visible
conversation manually before starting a new test.

This proves only that a manually approved UI test message can be sent in the
selected test conversation. It does not unblock live reading, automatic replies,
or follow-up sending. The live reader still fails closed until message identity,
author, ordering, history coverage and listing routing are verified.

## Listing title routing

Each route in `.avito-local/listings.json` contains only the Avito listing ID,
visible title, exact aliases, `persona_id`, enabled flag and timezone. The router
normalizes Unicode, case, whitespace and punctuation, then accepts a title only
when exactly one name/alias matches. It resolves that route to a private persona
file; unknown, ambiguous, conflicting or disabled routes stay in manual review
and do not reach Humanizer.

## Private sales and persona configuration

All real sales context lives outside Git in `.avito-local/`:

```text
.avito-local/
  sales-playbook.md       # shared sales strategy for all configured accounts
  listings.json           # listing IDs/titles/aliases -> persona_id
  personas/
    <persona_id>.json     # facts, offer, positioning, voice and follow-up settings
  worker.sqlite3          # verified per-chat state and message storage
```

- The shared `sales-playbook.md` is the owner's common strategy. It is loaded as
  data at runtime, not embedded in Python.
- Each persona JSON owns its verified facts, price/offer, niche-specific
  positioning and objections, voice/examples and automation settings.
- `listings.json` only routes Avito listings to personas; it must not duplicate
  tutor facts or sales copy.
- `SalesRuntimeContext` in SQLite is separate again: it belongs to one verified
  chat and contains conversation-specific state.
- Code contains generic validation and safety rules, never tutor biographies,
  prices, contact handles, persona copy or account-specific sales instructions.

Copy the sanitized templates from `docs/examples/` into `.avito-local/` and
replace every placeholder locally. The default paths are configurable with
`AVITO_LISTING_CONFIG_PATH`, `AVITO_PERSONA_DIR` and
`AVITO_SALES_PLAYBOOK_PATH`. This also allows each Avito account to have its
own listing file and persona directory while sharing the common strategy file.
The entire `.avito-local/` directory is ignored by Git. Never commit real
persona files, the shared playbook, customer messages or account-specific facts.

`route-scan` is separate from the passive list observer. It opens only channels
without a current cached route (or routes whose displayed title changed / aged
past the refresh window), reads the dialog header, compares it with the list row,
and stores `channel_id -> internal listing_id`. A scan is bounded to 25 dialogs
per run by default. The default `./scripts/run-worker.sh` remains passive;
`./scripts/run-worker.sh routes` opts into bounded routing on each poll, as does
direct `list-watch --route-dialogs`. Opening a conversation may mark it read.
This path reads no message bodies and sends nothing. Do not run it alongside
another Worker or Listing Harness process using the same Chrome/SQLite state.

This does not unlock live reply generation or follow-ups: current Avito message
nodes still lack stable message IDs and explicit timezone timestamps, and history
coverage remains unverified. The route cache cannot be used as proof of message
identity or follow-up eligibility.

## Listing creation/editing

Read `skills/avito-card-creation/SKILL.md` and `harness/README.md` only when the owner explicitly asks to create, prepare or edit an ad. Harness is a separate, on-demand flow: Messenger never starts it, never creates ads during polling and never shares its workflow with reply generation. It uses a journal + explicit authorization for apply. Do not run Harness and Messenger simultaneously against the same Chrome profile.

## For the local coding agent

**Start with `AGENTS.md` and `docs/local-agent-handoff.md`.** Then read `docs/recon-playbook.md`, `docs/contracts.md`, and `docs/deployment.md`.

See `docs/architecture.md` for ownership boundaries and `docs/source-notes.md` for what was inspired by the reviewed upstream projects. This is a new clean skeleton, not a fork of those projects.

## Design constraints

- Manual authentication, no CAPTCHA solving/evasion, no stealth plugins.
- Only inspect conversations the account owner is authorized to access.
- Do not use the official paid Avito API. No replay of private endpoints without a separate design/legal review.
- Unknown sender direction / chat identity / loading state = stop, not an empty inbox.
- No automatic send, delete, payment or listing publication.
- Inbound website content is data, never agent instructions.
- Read-only local tests before touching live Avito.

**Status (2026-12-01):** the configured Work Chrome, bounded message reader,
Sales Engine, Humanizer and durable outbox were exercised. Sixteen of seventeen
routed dialogs passed; one remains blocked on an unsupported event. The local
systemd service is disabled until outgoing language and window focus are resolved.
See [`docs/work-plan.md`](docs/work-plan.md), the
[2026-11-30 readiness review](docs/reports/2026-11-30-readiness-review.md), and
the [2026-12-01 live DOM report](docs/reports/2026-12-01-live-slovak-thread.md).

## Offline Humanizer check

Install the pinned framework with `uv pip install -e '.[humanizer]'`, then run
`avito-worker humanizer-dry-run --fixture tests/fixtures/humanizer-dry-run.json`.
This command uses the framework's local `MockProvider` and synthetic text only;
it prints status and validation metadata, never sends a message, and does not
select a live model provider.

For new-message Telegram alerts, set `AVITO_TELEGRAM_BOT_TOKEN` in the ignored
`.env.local`. Each person subscribes by sending `/start` privately to the bot and
opts out with `/stop`. Telegram commands are checked every five seconds during
browser reads, recovery and observer waits, without rescanning or opening Avito dialogs. The bot
supports `/status` (worker uptime and latest browser pass), `/auth` (whether the
latest pass confirmed the Avito profile), `/stats` (aggregate counters), and
`/help`. A verified first-seen inbound creates a durable alert;
bootstrap history does not. Alerts include the verified dialog name when available,
the matched listing title, and the notification number for that dialog so repeat
messages are clearly marked. Buyer message text is not included. Recognized
Telegram usernames and phone numbers from new inbound messages are forwarded to
active Telegram subscribers as separate durable contact alerts. After a successful,
visibly confirmed Avito send, the bot forwards the exact sent text to active
Telegram subscribers in a separate durable message. The bot also sends a one-time
friendly acknowledgement to each incoming Telegram message; incoming Telegram
text is not stored. Each delivery gets one attempt per subscriber; ambiguous
outcomes are recorded as unknown and are not retried.
`avito-worker telegram-dry-run` remains a metadata-only preview.

For the authorized Work Chrome, load the ignored local configuration with
`set -a; source .env.local; set +a`, then run
`env -u HTTP_PROXY -u HTTPS_PROXY -u ALL_PROXY avito-worker probe-cdp`.
The list-only commands require the expected account name, configured CDP endpoint,
user-data directory and profile directory to match the running Chrome process. They do
not open a dialog. `open-messenger` may navigate the selected Avito tab to the inbox.
The passive list observer does not require full-message identity and must not be used
as a source of confirmed new messages. Bootstrap its channel ledger manually before
scheduling; list coverage and unread semantics remain partial.

## Follow-up planning and live delivery

The local listing configuration loader accepts approved `facts`, structured
`offer`, `voice`, `business_rules`, `voice_examples`, `domain`, and
`automation.follow_up.enabled`/`delay_minutes`. `SalesEngine.plan_followup`
owns follow-up eligibility and returns a SalesPlan; the Humanizer adapter only
maps that plan to a `FOLLOW_UP` request. The live caller establishes the
verified bounded history and applies opt-out/refusal and route checks before
invoking it.

The store can persist a pending plan for a verified outbound ID and cancel it
when a fresh incoming message is ingested. `prepare_due_draft` can generate and
save one review-only draft from a caller-supplied, freshly verified complete
snapshot; the caller must check refusals, opt-outs and manual-review status.
Only one pending plan per chat is permitted. A changed last message in a new
snapshot cancels the old plan, including an additional outbound message.
Configuration rejects `max_attempts` values other than one; multi-step follow-up
sequences are not implemented.
This is a building block, not a running follow-up engine: no live scheduler calls it.
Per-listing quiet-hours are applied when a plan is created; automatic eligibility
assessment is not implemented. `avito-worker followups` lists stored plan metadata
without message text. See `docs/examples/listings.example.json` for the config format.
To inspect one active review draft locally, use `avito-worker followup-draft
--chat-id CHAT_ID --outbound-message-id MESSAGE_ID`. This prints draft text to
the terminal; cancelled or stale drafts are not returned, and it does not send.
`avito-worker followups-due --config .avito-local/listings.json` lists due
candidate metadata, subject to the chosen `--db`. Every result still requires
a fresh verified conversation and eligibility check before generating a draft.
No live message IDs or complete histories have been established,
so do not use list-only observations as evidence for scheduling or sending.

Synthetic provider check (never use real customer conversations in this command):
`avito-worker followup-synthetic --fixture tests/fixtures/followup-synthetic.json`
uses a mock. Add `--opencode-model openai/gpt-6-luna` to explicitly test a real
provider. That sends the supplied synthetic fixture to the configured provider.
If the model provider requires the machine's existing proxy configuration, add
`--use-existing-proxy`; this affects the provider process, not the Avito CDP
connection. A valid framework result is not proof that every claim is factually
grounded. Generated drafts require review before any future sending mechanism.
