# Message reconnaissance: safe next step

## Why live ingestion is blocked

The current live reader intentionally does not ingest non-empty conversations.
The list exposes stable **conversation/channel IDs**, but that is not the same as
a stable ID for each message. The inspected thread DOM showed message containers,
but the reconnaissance did not establish a reliable per-message contract for:

- stable message ID;
- explicit author/direction (client vs seller) for every message;
- per-message timestamp and timezone;
- complete and correctly ordered history, including grouped messages and lazy-loaded history;
- stable association from the conversation to the advertised listing ID.

Without these facts, the Worker cannot distinguish a genuinely new inbound message
from an old message, our own outbound message, a platform notice, or a duplicate.
Failing closed is correct; guessing could produce an incorrect reply or a duplicate.

## What is already available

- The list reader can observe visible conversation rows by stable channel ID.
- It records metadata such as preview timestamp, read-state markers and a conservative
  unread candidate; it does not ingest preview text as a message.
- The list can lazily append older rows during ordinary scrolling. A stable end of
  the currently reachable DOM does not prove server-side completeness.
- Some rows expose the `channels/item-title` marker, but the live adapter does not
  yet extract a verified listing ID and route conversations to configured personas.
- Passive WebSocket diagnostics run by default with `list-watch`. They run in
  five-minute windows, reattach between windows and retry after 30 seconds on errors.
  They store bounded metadata only: direction, payload length, JSON field names,
  sanitized host/path labels. They do not store frame values or message text.
- The diagnostics are not a WebSocket event consumer. The presence of JSON-RPC
  fields such as `id`, `method`, `params` or `result` proves only that a frame
  has a JSON-RPC-shaped envelope. No event has yet been correlated with a specific
  new customer message.

## Controlled test protocol

Run this only in an owner-approved test conversation where opening the thread and
changing its read state is acceptable. Keep the existing browser profile and account
guard. Do not replay private requests, send raw WebSocket frames, export cookies,
or save raw message bodies to the repository.

1. Start the existing list-only Worker and record the local UTC timestamp.
2. Before opening the test thread, record only its channel ID (in a private local
   note), unread marker state and visible preview timestamp.
3. Open the approved test thread manually or through an explicitly approved
   read-only inspection step. Record before/after unread state to establish whether
   opening it marks the thread read.
4. Send one short test message from the other account at a known time. Record the
   sender-side timestamp and the recipient UI timestamp, including the displayed
   date label and timezone if available.
5. Observe the already-open Chrome for the matching WebSocket frame and DOM change.
   Correlate by a narrow time window and the same channel, not by text alone.
6. Inspect message DOM nodes for stable IDs, explicit sender markers, timestamp
   attributes and ordering. Record selector/attribute names and boolean evidence;
   redact message text, names, IDs and all payload values from committed artifacts.
7. Send a second message with identical text. Verify that the two messages can still
   be distinguished by stable IDs and ordered correctly.
8. Verify behavior after ordinary thread navigation, scroll/history loading and a
   page refresh. Do not assume a DOM node position or text hash is a message ID.
9. Inspect the conversation's item link and determine whether it contains a stable
   listing ID. A title alone is not sufficient for strict routing.

## Acceptance gate

A live message reader may be implemented only when the test establishes:

- stable conversation ID;
- stable per-message ID (or another independently proven stable identity);
- explicit author/direction for each user message;
- deterministic ordering;
- trustworthy per-message timestamp or a clearly documented safe fallback;
- sufficient history coverage for the reply context;
- stable listing ID association, or a strict `unrouted` outcome.

Unknown/system/platform messages must remain outside the customer-message context.
If any required property is missing, keep that conversation in `unverified` and
do not create a reply or follow-up task.

## What to build after evidence is available

1. Add a dedicated read-only thread snapshot adapter, separate from the list reader.
2. Normalize only verified messages into the existing `Message` contract.
3. Add fixtures for identical text, grouped messages, platform notices, missing
   direction, missing timestamp, duplicate IDs, partial history and reordered DOM.
4. Add listing-ID extraction and an allowlisted router. Unknown listings go to
   `unrouted`; never route by fuzzy title matching alone.
5. Connect list/socket signals to a targeted thread recheck. Keep periodic list
   reconciliation as a fallback; do not reload the page on a timer.
6. Only after repeated read-only runs are stable, connect Humanizer in dry-run.
   Sending remains blocked until a separate reviewed implementation and explicit
   owner-approved live test.

