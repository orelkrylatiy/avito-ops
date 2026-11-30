# Live Slovak thread DOM check — 2026-12-01

## Result

The passive list observer ran against the configured, authenticated Work Chrome
and saved only list metadata. One already-read thread titled `Словацкий язык`
was opened for structural DOM inspection. Live message ingestion remains
**blocked**: the sampled thread exposed no stable message identity, no explicit
timezone on timestamps, and no evidence that the loaded history was complete.
No message or follow-up was sent.

## Environment and actions

- Ubuntu, Chrome `157.0.8103.78`, loopback CDP on the configured Work profile.
- The visible account name matched the private configured account check; no name
  or channel identifier was retained here.
- `open-messenger` was exercised after stopping the manually started transient
  Chrome service. It launched the configured profile as a user-systemd
  transient service; CDP stayed reachable after the command exited and exactly
  one Avito Messenger tab was reported.
- `list-once` completed a bounded list sweep: 605 rows, 8 newly observed stable
  channel IDs, 0 unread activity signals and 20 unread candidates. Newly
  observed IDs are not confirmed new chats or messages.
- A separate exact-name/alias check found 17 Slovak-title rows in that rendered
  list; 16 had `data-read=true`, one had `data-read=false`. The selected sample
  was one of the `true` rows with a route ID matching its row ID. Opening may
  still affect read state; no before/after comparison was made.
- The thread was returned to the Messenger list after inspection. No message
  body, buyer name, channel ID, screenshot or socket payload was saved in the
  repository. A private local visual recording exists outside the repository.

## Sanitized DOM evidence

- The open thread contained 16 `[data-marker="message"]` roots and 16
  `messageText` nodes. Root attributes were `class` and `data-marker`; no root
  or descendant exposed an ID/UUID-like attribute in this sample.
- Each root had a `time[datetime]` node, but none had an explicit timezone.
- Sample direction clues were 11 `left-*`/beige roots with avatar markers and
  5 `right-*`/blue roots with seller read-receipt markers. The class suffix is
  a generated style hash and the sample does not establish a stable direction
  contract.
- The history list was scrollable (`scrollHeight=1014`, `clientHeight=695`). A
  bounded scroll to the top left the root count at 16; this does not prove that
  all server-side history was loaded.
- This sample had no `platformMessage/text` nodes. Earlier samples showed that
  system events can be unread, so list unread candidates still cannot trigger a
  client reply.

## Implementation changes

- `browser_session.py` now starts Chrome as a transient user-systemd service
  when available and forwards only display/session variables to the browser
  process. It no longer passes the inbox URL at Chrome startup, avoiding an
  extra tab on restored sessions.
- Duplicate Messenger-list tabs are collapsed only when every tab is on the
  inbox route, all match the configured seller account and their filter states
  agree. Open conversation tabs are not closed.
- `scripts/run-worker.sh` starts or reuses the configured Chrome before
  monitoring. Default monitoring remains passive. `routes` is explicit and may
  open chats. Added an opt-in persistent user-service template.
- The ignored local Ilya profile had `language=ru`; it is now `language=sk`.
  The profile and follow-up remain disabled. No private persona facts were
  added to the repository.

## Checks

- `python -m unittest discover -s tests -p 'test_*.py'` — 93 passed.
- `node --test harness/*.test.mjs` — 15 passed.
- `bash -n scripts/run-worker.sh`, `systemd-analyze verify
  deploy/systemd/avito-worker.service`, Python compile check and `git diff
  --check` — passed.
- Live `list-once` — completed with the aggregate counts above.
- Live `once --cdp` — correctly raised `ReconRequired` for incomplete inbox
  coverage and reported that no partial snapshot was ingested.
- Live `open-messenger` restart — launched the same profile persistently;
  follow-up `probe-cdp` reached one Avito tab.

## Remaining release gates

1. Establish stable message IDs and prove they survive identical messages,
   refresh, reorder, edits/removal, grouping, restart and history pagination.
2. Verify direction across incoming/outgoing/grouped/system messages and prove
   complete history, including attachments and timezone semantics.
3. Keep the Ilya profile disabled until approved facts and a verified listing
   route are checked. The language is set to Slovak, but the live route has not
   been tied to a stable listing ID.
4. Build and test a production approval/outbox path with single-use attempts,
   fresh UI evidence and unknown-outcome recovery before any real-client send.
5. Test follow-up eligibility, opt-out/refusal, cancellation on new client
   messages, quiet hours and restart deduplication against verified message
   identities before scheduling any follow-up.
