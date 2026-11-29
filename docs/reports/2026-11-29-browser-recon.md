# Avito messenger browser reconnaissance — 2026-11-29

## Result

**BLOCKED for live ingestion.** The authorized Chrome showed a logged-in Avito messenger, but its visible DOM did not expose stable message IDs, explicit direction and per-message timestamps. The inbox list also did not prove that every conversation was loaded. The adapter requires an expected visible account name and then returns `ReconRequired` for this state; it does not ingest a partial snapshot.

No message was sent. No raw message text, account name, channel ID, WebSocket query, frame payload or screenshot was saved in this repository.

## Environment and observed UI

- Existing Work Chrome, Chrome `157.0.8103.78`, CDP bound to `127.0.0.1:9224`.
- Node Playwright CLI package `1.65.1`; Python adapter checked with Playwright `1.60.0` via an ephemeral `uv` environment.
- Current inbox route: `/profile/messenger`; one signed-in Avito tab was present. The visible header and profile area indicated an authenticated profile. The exact profile name/ID was not read or compared to an expected account identity, so live reads now require `--expected-account-name`; comparison stays in the browser process and the name is never logged.
- The initial list rendered 10 `channels/channelLink` rows. The filter markers existed, but their selected state and full-list pagination/virtualization were not established.
- One conversation whose latest seller message displayed `icon/messenger-statusRead` was opened for DOM inspection. Whether opening it changed the unread count was not measured; treat this as a possible read-state side effect.
- The opened thread had `messagesHistory/list`, five `message` roots, four `messageText` nodes and one `platformMessage/text`. Two user message roots contained an avatar marker and two contained a read-receipt marker. This sample is not enough to generalize direction across grouped messages.
- The observed message roots exposed `data-marker="message"`; one grouping node also had `elementtiming`. They did not expose `data-message-id`, `data-direction`, or a per-message `time[datetime]`/timestamp attribute. A unique channel route exists, but it cannot identify messages or prove inbox completeness.

## WebSocket observation

The page opened two secure WebSocket connections to the `socket.avito.ru` origin on `/`; query strings are intentionally omitted. Frames used JSON-RPC 2.0 envelopes and a session frame. Sanitized client method names observed during page load/reload were:

- `messenger.liquidity.v1`
- `messenger.getSettings.v2`
- `messenger.getUnreadCount.v2`
- `messenger.getLastActionTimes.v2`
- `messenger.quickReplies.v1`
- `suggest.getMessages.v1`
- `subscribeV2` (topics array length 4; topic values omitted)

`subscribeV2` returned an `ok` result. `suggest.getMessages.v1` returned an empty `items` array in this sample; it was not evidence of message-history retrieval. No new-message push event was observed during the short 15-second list and 12-second thread windows. This does **not** prove that push events do not exist. No socket payloads were replayed and no private endpoint was called directly.

## Adapter decision

DOM polling remains the source-of-truth candidate. WebSocket observation is not yet reliable enough to wake the worker: an actual new-message event and its stable identity were not observed. The live adapter only reads the existing page, checks origin/auth/account/loading/filter markers and accepts an explicitly empty inbox when the expected profile name matches. It does not click chats, scroll, send, or infer IDs from text, timestamps, or DOM order. A non-empty inbox currently raises `ReconRequired` because complete coverage is unproven and opening chats may mark them read.

The normalizer accepts only synthetic/verified snapshots with stable chat IDs, unique message IDs, explicit `in`/`out` direction, timestamp and text. Unknown direction, duplicate IDs, incomplete coverage, login/CAPTCHA, unverified filters and an unproven empty inbox fail closed.

## Changes and checks

- `src/avito_worker/adapters.py` and `src/avito_worker/cli.py`: read-only live `CDPReader` preflight, expected-account check and strict snapshot normalizer.
- `tests/test_worker.py`: same text/time with distinct stable IDs, explicit empty-state, unknown direction, duplicate chat IDs, database restart/idempotency and recovery after a reader failure.
- `harness/form-steps.test.mjs`: offline Slovak-language Unicode and paragraph round-trip case; no listing was created.
- `README.md` and this report: current blocker and observed evidence.

Offline checks at completion:

- `PYTHONPATH=src .venv/bin/python -m unittest discover -s tests -p 'test_*.py'` — 19 passed, 0 failed.
- `node --test harness/*.test.mjs` — 15 passed, 0 failed.
- `git diff --check` and Python compile check — passed.
- Live adapter probe — CDP reachable, one Avito tab; with no expected profile name configured, `read_chats()` raised `HumanRequired`. The observed DOM snapshot independently failed the complete-coverage and message-identity checks. No SQLite ingestion occurred.

Follow-up configuration and checks later on 2026-11-29:

- The Work Chrome `--user-data-dir` and `--profile-directory` were verified from the live process arguments and saved in ignored `.env.local` with mode `0600`; no profile path or credential was committed.
- `probe-cdp` connected to `127.0.0.1:9224` and reported one Avito tab. At this check the tab was on `/profile/pro/items`, not Messenger. A live `once` attempt stopped with the safe “open the Avito messenger inbox” guard and made no database ingestion.
- `open-messenger` then reused the running Chrome (`launched_chrome=false`), navigated that existing Avito tab to `/profile/messenger`, and reported one Avito tab. It did not click any conversation. The visible account name was matched in-process and stored only in ignored `.env.local` for the account guard.
- The messenger view showed three known checkbox filters (`Непрочитанные`, `Важные`, `Все объявления`), all unchecked. The adapter now recognizes this unfiltered state. A subsequent live `once` passed account and filter checks, then stopped at incomplete conversation coverage with no partial ingestion.
- Chrome's stopped-browser launch path was covered with a mocked process/CDP test because the authorized Work profile was already running. The live process-launch branch was not exercised against the signed-in profile. The live Work process was confirmed to own both the configured profile and CDP port, so the flow will not launch a duplicate profile.
- Humanizer Framework was pinned as an optional dependency and its synthetic `MockProvider` dry-run returned `status=ok`, one provider call, zero validation issues and `sent=false`. The aggregate Telegram preview returned zero pending tasks and `sent=0`; no Telegram transport or send was attempted.
- Final offline checks after autonomous browser-session changes: Avito Worker unit tests — 25 passed; Listing Harness — 15 passed; Humanizer Framework test suite — passed; Ruff check/format and package validator — passed. A CLI bootstrap with a synthetic fixture created zero review tasks even with the private CDP environment loaded.

## Second live pass: title association and passive socket window

- Reused the existing Work Chrome on CDP port `9224`; the tab remained at `/profile/messenger`. No conversation row was clicked and no page reload was performed.
- The inbox rendered 10 visible conversation rows. All 10 exposed a `/profile/messenger/channel/<id>` route. Nine contained the Avito DOM marker `channels/item-title`; the same rows also exposed `channels/user-title` and `channels/item-price`. Only marker names and counts were retained, not titles, prices, previews, chat IDs or buyer names. This supports a row-level link between a chat and its advertised item title, but does not prove the title is present for every conversation or identify message-level context.
- The live adapter does not currently copy `channels/item-title` or a listing ID into `Chat`; it only reports row identity evidence and still returns no live conversations. The existing `title` and `listing_id` fields are used by synthetic fixtures, not live parsing. No per-listing allowlist or reply persona router exists.
- Attached Chrome DevTools Protocol `Network` listeners after the page's socket connections were already established and observed for 25 seconds without reload. One inbound JSON-RPC-shaped frame was received; its sanitized schema keys were `jsonrpc`, `id`, `result`, `ok`. It exposed no `method`, `event`, or `topic` name. No `webSocketCreated` event occurred in this attach window, which is expected for sockets opened earlier and does not mean the sockets were absent. This window did not demonstrate a new-message push event.
- No raw frames, frame values, endpoint query strings or message bodies were printed or stored. Earlier page-load reconnaissance observed two Avito WebSocket connections and subscription/request methods, but it did not establish a stable incoming-message event or message identity contract.
- Code review confirms there is no live reply path: `guarded_send()` always raises `OperationBlocked`; Humanizer only runs a synthetic local `MockProvider` fixture; Telegram only has an aggregate dry-run preview with transport disabled. No buyer reply or Telegram message was sent.

## Next evidence needed

1. Establish complete conversation-list coverage, including pagination/virtualization and refresh behavior.
2. Identify stable message IDs, timestamps and explicit direction in the UI or a documented browser event without replaying private requests.
3. Establish whether opening unread chats changes their state, using a safe owner-approved test conversation and before/after unread evidence.
4. Test two identical messages, grouped messages, ordering changes, refresh and pagination with synthetic fixtures.
5. Only after those gates pass, perform one authorized read-only bootstrap and two repeated `once` runs. Do not send messages or run Listing Harness simultaneously with the Messenger worker.

## Read-only list pass — 2026-11-29 (no dialog navigation)

This pass reattached to the same Work Chrome and inspected only the rendered list DOM.
It did not refresh the page, focus a row, or open a conversation.

- Ten visible `channels/channelLink` rows each had a stable channel route and a
  `data-id` on `channels/channel`; all 10 route IDs matched their row `data-id`.
- Nine rows had `channels/last-message`, `channels/user-title`, `channels/item-title`
  and `channels/channel-datetime`. One visible row had only the channel marker and
  route. The preview is a single DOM container with nested content; body text is not
  retained by the observer.
- `channels/channel` had `data-read=false` on one row, `true` on eight rows, and no
  value on one row. This establishes that the attribute exists but not its exact
  Avito semantics or whether `false` always means unread incoming. The implementation
  preserves the boolean as metadata and does not classify a message from it.
- The `icon/messenger-statusRead` and `icon/messenger-statusDelivered` markers occurred
  on some preview rows and semantically indicate seller-side message status. Rows
  without either marker remain `last_sender=unknown`; absence is not treated as proof
  of an incoming message. Preview text, row order, and timestamps are never used as
  message IDs.
- A passive 18-second CDP Network observation after the sockets were already open
  received zero WebSocket frames. No reload, private request replay, auth data access,
  or raw frame persistence occurred. Together with the earlier sampled JSON-RPC
  response, this still does not prove a usable new-message event. No WebSocket wake-up
  consumer is enabled.

## List-only implementation decision

Added `ConversationListReader` and `list-bootstrap` / `list-once`. They read the
currently visible list without opening rows, require a matching visible account,
known unfiltered state, and exact agreement between route ID and row `data-id`.
SQLite stores only channel IDs and metadata flags/timestamps, not preview body text.
`newly_observed_channels` means an ID was not in the local ledger; it is deliberately
not called a new conversation because pagination/virtualization and full-list
coverage remain unknown. A first explicit bootstrap seeds current rows without
emitting new-channel counts. Database writes are transactional and deduplicated by
stable channel ID.

This is useful for safe periodic list observation, but it is not a reliable incoming
message monitor yet: no stable message ID is exposed in list previews, unread
semantics are unverified, some preview rows lack item metadata, and the visible list
may be partial. The legacy message ingestion remains fail-closed. Systemd templates
now read `.env.local` for CDP/profile/account settings and run only `list-once`; they
remain templates and were not enabled.

## CI repair

The latest failing GitHub Actions run failed two Humanizer tests because the workflow
installed only the base package. CI now installs both optional extras. Playwright is
pinned to `1.60.0`; Humanizer remains pinned to an immutable Git commit. The workflow
checks both imports and the Playwright version before running offline Python and
Listing Harness tests. No account data or real message text is used.

## Unread preview indicators — 2026-11-29 (passive DOM only)

The rendered list had grown to 40 DOM rows after normal page activity. Comparing
row metadata showed:

| `data-read` | rows | unread preview class | bold timestamp | strong item title | seller receipt marker |
| --- | ---: | ---: | ---: | ---: | ---: |
| `false` | 9 | 9 | 9 | 9 | 0 |
| `true` | 30 | 0 | 0 | 0 | 12 |
| missing | 1 | 0 | 0 | 0 | 0 |

The consistent Avito `message_unread` class inside the last-preview container plus
`data-read=false` is stronger evidence of an unread incoming-preview state than
either signal alone. The adapter now marks an `incoming_unread` candidate only when
both are present, a preview exists, and no explicit seller receipt marker is present.
It does not read or store preview text. Rows with a seller `Read`/`Delivered` marker
are excluded; rows with only one unread indicator remain unclassified.

After a safe page scroll to the bottom, Avito lazily appended rows in batches: unique
channel routes rose from 40 to 70, then 100, and eventually to 305 while scrolling
continued. The original scroll position was restored. All 70 rows present before
the longer sweep retained the same `data-read` values; no dialog was opened. This
proves the first DOM slice is incomplete and the scanner must not claim global
coverage. At the current inspection point the DOM contained 305 unique rows, 22
unread candidates and 282 rows with `data-read=true`; those values are transient
observations, not a saved customer dataset.

The list tracker now reports `unread_activity_signals` without creating messages or
reply tasks. It emits on an unread candidate first appearing (after explicit
bootstrap), or when that unread channel's Avito preview timestamp changes. Repeated
polls with the same channel/timestamp deduplicate across restart. Equal timestamps
do not distinguish multiple messages, so the counter means unread-activity signals,
not a count of incoming messages. A new stable message ID is still unavailable.

`ConversationListReader` now performs a bounded normal page-scroll sweep to let Avito
append older rows. It merges rows by stable channel ID in memory, requires two
successive bottom passes with no new IDs, and restores the original window scroll
position. It never clicks, focuses or opens a row. This establishes a stable end for
the currently reachable DOM list, not proof against server-side pagination or other
hidden channels. In the observed pass, previous rows kept their exact `data-read`
state throughout scroll loading.

Passive WebSocket observation remains non-authoritative: no new event contract was
established. The DOM signal is the only candidate wake-up source; no socket payload
is replayed or persisted.

## Bounded scroll-sweep implementation check

The adapter now uses normal page scrolling to let Avito append older conversation
rows. It merges by channel ID in memory, waits for two bottom passes with no new
IDs, then restores the user's original scroll position. It never focuses or opens
a row. A live run took about 24 seconds, swept 597 unique channel rows and restored
the window to the top. Of those rows, 22 met the combined unread-candidate rule,
596 exposed a preview, and 283 displayed an explicit seller receipt marker. No
preview text or channel IDs were printed or saved. This is a stable sweep of the
currently reachable list, not proof that Avito has no server-side hidden pages.

CI and synthetic tests now cover unread candidate gating, same-timestamp duplicate
polls, timestamp changes while still unread, new unread channels, grouping by
channel ID, order changes, bootstrap, SQLite restart and a failed snapshot leaving
stored state unchanged. They intentionally create no message IDs for list signals.

A further 12-second passive socket attach observed four inbound frames with only
`id`, `jsonrpc` and `result` envelope keys. There was no `method`, `event` or `topic`
key. No frame bodies were persisted. WebSocket remains unsuitable as a new-message
wake-up signal based on this evidence.

To reproduce the current live guard without exposing credentials:

```bash
avito-worker --db .avito-local/worker.sqlite3 once --cdp http://127.0.0.1:9224 --expected-account-name "VISIBLE_PROFILE_NAME"
```

Without a matching profile name the expected result is `HumanRequired`; after a match, the current non-empty inbox remains blocked by `ReconRequired`. The database is not advanced on either error.

## Reconnection and restart check

A directly launched Chrome disappeared after the short-lived command exited in the
current execution environment. Starting the same configured Chrome profile in a
user systemd transient service kept it alive; CDP was reachable and the existing
profile/account checks passed. This is an operational workaround, not a permanent
fix to the launcher. The service was left running for the owner.

A separate local list bootstrap observed 129 rows. A subsequent sweep observed 597
rows, including 468 IDs absent from that bootstrap and seven unread-activity
signals. These are newly observed rows, not proof of new conversations or new
messages: the first snapshot was incomplete. No conversation was opened. A live
message-ingestion attempt correctly stopped with `ReconRequired` because complete
coverage was not established, and ingested no partial message snapshot. No send
was attempted. Further evidence is still needed for stable message IDs, listing
IDs, direction and complete history before automation can safely operate.

## Passive attribute check after reconnection

The configured Chrome process/profile and visible account were checked before
inspecting the already-rendered Messenger list. Without opening a row, the page
contained 597 channel rows; 22 had `data-read=false`. None of the sampled rows
contained a descendant with an unread-related `data-marker`, `data-testid`,
`aria-label` or `title` matching the tested Russian/English terms. This is a
bounded check of those attributes, not proof that no accessibility signal exists.
The existing combined indicator remains a candidate, not a verified message ID
or count. No before/after read-state change was tested in this pass.

590 item-title nodes were nested in links, but all checked links pointed to the
messenger channel route. None of those item-title nodes or their descendants had
`data-id`. Thus this sample does not establish a stable listing ID or routing
contract. No page content, identifiers, frame data or customer messages were
logged or committed. A local private screencast was made for the passive pass;
no chat was opened and no message was sent.

## Owner-requested Slovak chat inspection

The owner requested examination of a specific Slovak conversation and authorized
an outbound test. The matching visible row was unique and `data-read=true` before
opening. The inspected thread exposed eight message roots, eight `messageText`
nodes, eight `time[datetime]` nodes and a `header/itemLink` listing link. None of
the message roots exposed `id`, `data-id`, or `data-message-id`. A separate
already-read Slovak thread had five message roots and five time nodes; in that
sample all five datetime strings were parseable but lacked an explicit timezone.
These observations do not prove complete history or stable message identities.
An outgoing test was not performed: the required single-use outbox, manual
per-message approval and unknown-outcome reconciliation are not implemented.

After returning to the list, a bounded authenticated sweep observed 597 rows:
21 combined unread candidates, 575 `data-read=true`, and one unknown. A separate
pass identified 23 rows by a Slovak-title text match, including three unread
candidates. The title match is only an exploratory count, not verified listing-ID
routing; neither count is a number of individual messages. A 15-second passive
CDP attach observed zero WebSocket creation, frames, and closure events; existing
sockets may predate attachment. No payloads or private identifiers were logged.
The project currently does not offer persistent WebSocket diagnostics, rotation,
retention or wake-up handling. The message reader continued to fail closed on
incomplete coverage and did not ingest the inspected thread.

## Owner-shown unread system event

The owner showed a row with a red unread dot and opened its review-reminder
thread. A passive DOM inspection of the open thread found three
`platformMessage/text` nodes. All four matching reminder-containing nodes in the
inspection were associated with `platformMessage/text`, and none had a
`messageText` descendant. This confirms the sampled reminder is a platform event,
not proof that every system message uses the same marker. Consequently an unread
row candidate must never by itself trigger a client reply. Humanizer request
construction excludes explicitly classified `system` events; unknown roles fail
closed. Live per-message classification remains unimplemented.

## Opt-in socket diagnostic check

A later 15-second passive CDP attachment recorded five received and four sent
frames, without retaining payload values. Only allowlisted top-level field
names (`id`, `jsonrpc`, `method`, `params`, `result`) were recorded. Endpoints
were unknown because the connections predated attachment. This demonstrates
frame observation, not a new-message event or DOM correlation; socket wake-ups
remain disabled. The private opt-in diagnostic output is limited to ten 256 KiB
files; expiry is enforced on the next diagnostic run, not continuously.

## Read/unread DOM comparison — 2026-11-29

A fresh passive CDP snapshot of the already-open, account-verified Messenger list
returned aggregate counts only; no chat IDs, preview text, titles or message content
were printed or saved. The 597 rendered rows grouped as follows:

| `data-read` | unread preview class | seller receipt marker | rows |
| --- | --- | --- | ---: |
| `false` | present | absent | 20 |
| `true` | absent | absent | 293 |
| `true` | absent | present (`Read`/`Delivered`) | 283 |
| missing | absent | absent | 1 |

The observer classified the 20 `false` + unread-class + preview + no-seller-receipt
rows as `incoming_unread` candidates. It did not classify the other 577 rows as
candidates. This snapshot supports that `data-read=false` and the unread preview
class agree in this current DOM. It does not prove that an unread row represents a
new customer message: platform system events can also be unread. The code does not
create a message ID or count messages from these rows. No conversation was opened,
so the possible read-state side effect of opening a dialog remains untested.

This was a single live snapshot, not a controlled before/after experiment. Stable
message IDs, per-message authors/order, complete history and a stable listing ID
remain unverified; the next evidence still requires one owner-designated test
dialog and a controlled new incoming event.

## Synthetic real-provider check

The pinned Humanizer Framework's OpenCode provider was tested with the host's
existing proxy environment preserved. It generated a valid synthetic follow-up;
the same command with its default proxy stripping had previously failed with
provider authorization. A separate synthetic price question produced a valid
framework result but asserted a per-lesson unit not present in the approved
facts. Framework validation therefore does not establish factual grounding, and
the result must stay subject to human review. No real chat text was supplied and
no Avito message was sent.
