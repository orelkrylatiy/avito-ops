# Slovak recent-message window reconnaissance — 2026-12-01

## Result

Inspected the one visible unread candidate routed to the Slovak listing in the
owner-authorized Work Chrome. This was a structural, read-only inspection; no
reply or follow-up was sent. The DOM contained six messages in the thread, so
the available sample was smaller than the requested 30–50-message window.

## Sanitized evidence

- The list sweep contained 605 rows. Seventeen matched the configured Slovak
  listing by exact title/alias; one row met the conservative unread-candidate
  rule (`data-read=false`, unread preview marker, no seller receipt marker).
- The selected row was opened once for DOM inspection. The list still showed
  one Slovak unread candidate in a later aggregate sweep; the exact before/after
  row state was not correlated, so no read-state conclusion is claimed.
- The conversation DOM had six message roots and six `messageText` nodes.
  Scrolling the history container to its top, then observing two stable passes,
  did not load older nodes. The thread therefore had six rendered messages,
  not a 30–50-message history window.
- All six roots had a `time[datetime]` value. Values were parseable and in
  nondecreasing DOM order, but none contained an explicit timezone. These are
  insufficient for a timezone-safe follow-up deadline.
- No root or descendant exposed an ID-like attribute. The DOM therefore does
  not supply durable message IDs for deduplication, refresh comparison, or
  binding a follow-up to a specific seller message.
- Four roots had left-side/avatar clues and two had right-side seller receipt
  markers. These are visual clues only; the six-message sample does not prove a
  stable direction contract across grouped, edited, or system messages.
- Raw message text, names, channel IDs, timestamps, screenshots, and socket
  payloads were not saved in this report or repository. A private, mode-0600
  visual recording is stored outside the repository at
  `/home/maxim/playwright-lab/recordings/2026-12-01-avito-slovak-recent-messages.webm`.

## Why no reply or follow-up was created

- The running worker reads list metadata only; it does not ingest message
  bodies or invoke live Humanizer generation.
- The local Slovak Ilya listing and its follow-up setting are both disabled.
- The local database has no review tasks, follow-up plans, drafts, or outbox
  rows. `Store.plan_followup` is not called by live list monitoring.
- Follow-up timing is defined relative to a verified seller outbound message.
  It is not a timer that starts merely because a buyer has not replied. A new
  verified inbound message must cancel the pending plan.

## Decision

Accepting a bounded recent window avoids requiring old conversation history,
but it does not fix message identity, direction, or timezone. The current live
DOM cannot safely feed a reply/follow-up pipeline that deduplicates messages
and knows which seller message the customer ignored. The live reader remains
fail-closed; no message was sent.
