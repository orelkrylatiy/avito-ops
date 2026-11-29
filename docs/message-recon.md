# Avito message reconnaissance and test-send runbook

## Current facts

The live conversation-list observer has stable channel IDs and can record list
metadata. It does not ingest preview text as messages. A passive snapshot of 597
rendered rows found 20 rows with both `data-read=false` and the unread preview
class; this supports a list-level unread candidate, not proof of a new customer
message. A platform event can also be unread.

The inspected thread DOM exposed `messagesHistory/list`, message roots and
`messageText` nodes, but stable per-message IDs, explicit direction for every
message, reliable per-message timestamps and complete history coverage have not
been established. The visible list also does not yet provide a stable listing ID
for strict persona routing. Therefore the production `CDPReader` intentionally
raises `ReconRequired` for a non-empty inbox and creates no partial ingestion.

## Passive WebSocket diagnostics

When `list-watch` runs, passive WebSocket diagnostics run alongside it by
default. They observe five-minute windows and reattach between windows. Logs are
bounded and private. They may include direction, payload size, top-level JSON
field names, validated static-looking `method`/`event` labels and sanitized
host/path labels. They do not contain frame values, request IDs, `params`,
`result`, URL query strings, tokens or message text.

A method/event label is only a safe diagnostic identifier. It is not proof that
the frame represents a new customer message. Do not build a message reader from
the label alone, and do not replay undocumented requests or WebSocket frames.

## Controlled read-only test

Use one owner-controlled test conversation. Opening it can change its unread
state, so do not use a live customer conversation for this experiment.

1. Configure the private environment with the expected seller name, Chrome
   profile and CDP endpoint.
2. Set `AVITO_TEST_CHAT_ID` to the exact channel ID of the owner-controlled
   test conversation. This setting is an allowlist for the manual test sender.
3. Start list monitoring and note the test channel's current unread/read state.
4. Stop list monitoring with Ctrl+C before running another Worker command. The
   watcher holds the same SQLite single-instance lock used by `inspect-send-ui`
   and `send-test`; do not run them concurrently.
5. Open the test conversation and compare the read state before/after.
6. Send one test message from the other account at a known time. Observe the DOM
   and passive socket diagnostics during the same time window.
7. Record only selector/attribute names, safe event labels, counts and timing.
   Do not commit names, message text, channel IDs, raw payloads or screenshots.
8. Repeat with identical message text to determine whether stable message IDs
   and ordering are available. Text, timestamp and DOM position are not IDs.
9. Check history loading, navigation and refresh behavior. Confirm whether the
   conversation is associated with a stable listing ID.

## Manual UI test sender

The repository includes `inspect-send-ui` and `send-test` as a separate,
owner-operated smoke test. These commands do not depend on the production reader
and do not process lead tasks or call Humanizer.

- `inspect-send-ui` navigates to the allowlisted channel and reports only
  candidate composer/button metadata. Opening a chat may mark it read.
- `send-test` accepts a message typed by the owner in the terminal and requires
  typing `SEND <full-channel-id>`. It sends once, stores a body digest and
  attempt state before the click, and never retries.
- A successful result requires the exact text to appear as a new message node
  and the composer to clear. If the result is ambiguous, the attempt is
  `unknown`; check the visible thread manually before any new test.
- The test sender does not send AI drafts, does not reply to new leads, and does
  not run automatically. It is not a production sender.

If the live UI does not expose exactly one composer and one recognizable send
button, the sender stops. Do not broaden selectors blindly. Run
`inspect-send-ui` and update the selector contract only from fresh, redacted
browser evidence.

## Production acceptance gate

Do not enable automated replies until a controlled test proves:

- stable conversation and per-message IDs;
- explicit author/direction for every customer and seller message;
- deterministic ordering, including grouped and identical messages;
- trustworthy timestamps and timezone handling;
- sufficient history coverage for the generated reply context;
- stable listing ID association, or a strict unrouted outcome;
- cancellation on a new inbound message, refusal, opt-out or manual handling;
- durable single-use approval and visible outbound confirmation.

Until these conditions are met, keep the production reader, Humanizer reply path
and follow-up sender disconnected. The manual test sender is not a substitute
for these guarantees.
