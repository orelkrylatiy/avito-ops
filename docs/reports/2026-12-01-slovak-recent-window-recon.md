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

## Expanded sample — 17 Slovak dialogs

At the owner's request to inspect roughly 30–50 dialogs, the live list was
rechecked and all 17 currently visible rows matching the configured Slovak
listing title/aliases were opened sequentially for DOM-only structural
inspection. Channel route and row IDs matched before navigation. The Worker
was stopped during this one-process browser session and restarted afterward.

- 17/17 dialogs reached `messagesHistory/list`; 0 failed.
- The bounded loader inspected at most 50 rendered message roots per dialog.
  Across all dialogs it saw 131 roots total; **0 dialogs had 30 roots**, so the
  rendered windows were all shorter than the requested 30–50 range.
- 131/131 roots exposed `time[datetime]`; 0/131 carried an explicit timezone.
  DOM timestamps were nondecreasing in all 17 samples.
- No root or descendant in any of the 17 dialogs exposed an ID-like attribute.
- Side/receipt/avatar clues were present (64 left-class roots, 67 right-class
  roots, 66 seller-receipt roots and 53 avatar-marker roots). These remain
  presentation markers; this sample does not establish a durable direction
  contract across edit/reorder/refresh/system events.
- The only retained output was aggregate counts. No message bodies, channel
  IDs, buyer names or timestamp values were printed or committed. The visual
  recording is outside Git with mode `0600` at
  `/home/maxim/playwright-lab/recordings/2026-12-01-avito-slovak-17-dialogs-dom.webm`.

This larger sample confirms that a 30–50-dialog sweep is possible for the 17
currently matched Slovak rows, but it does not provide stable message identity,
timezone-safe send time, or verified direction. No production reply or
follow-up was sent.
