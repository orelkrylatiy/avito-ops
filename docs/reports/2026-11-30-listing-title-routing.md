# Live listing-title routing check — 2026-11-30

## Result

**Routing discovery works for the sampled titles, but automatic reply preparation
is not ready.** The existing authenticated Chrome session was reused through
loopback CDP. The configured seller account matched in-process. No message was
sent and no follow-up was created.

## Browser evidence

- The messenger list exposed 597 rendered channel rows after its normal lazy-load
  sweep. Rows exposed stable channel routes and an ad-title marker on most rows;
  some titles were absent or represented an unavailable ad.
- Three already-read conversations were opened manually for reconnaissance. The
  displayed dialog header matched the row ad title in the two non-empty titled
  samples. Sampled title categories included Slovak and German tutoring; the
  thread header is more useful than the list preview when present.
- One non-empty thread contained five message roots. In this sample, left/avatar
  roots and right/seller-receipt roots distinguished the observed parties. The
  roots had no stable message-ID attribute and no explicit timezone-bearing
  `time[datetime]`. This is sample evidence only; history completeness and a
  stable direction contract remain unproven.
- The new `route-scan --limit 3` opened three channels. Two exact Slovak aliases
  matched the sole local Slovak profile, which is disabled. One dialog had no
  listing title in its header and was saved as `manual_review`. Aggregate route
  state in the local Worker database: two `disabled`, one `manual_review`.
- One scanned row had unknown/unread list state; opening may have marked it read.
  The other sampled dialogs were read before opening. The browser returned to the
  messenger list after the bounded scan.
- No channel IDs, buyer names, message text, screenshots or WebSocket payloads are
  included in this report or the source changes.

## Routing changes

- The current configuration contract uses a route-only schema v2 manifest with
  exact title aliases and a `persona_id`. The selected private persona JSON is
  loaded outside Git; one shared private sales strategy file is loaded separately.
- Title normalization handles Unicode compatibility forms, case, whitespace,
  punctuation and Russian `ё`/`е`. Matching must identify exactly one listing.
- The route scanner opens only unmapped, changed or stale channels, reads only the
  visible dialog ad title, verifies it against the list row, and persists
  `channel_id -> internal listing_id` plus title/status metadata. Unknown,
  ambiguous, conflicting, unavailable-title and disabled routes are exposed via
  the `listing-routes` manual-review queue.
- `list-watch --route-dialogs` and `scripts/run-worker.sh` use bounded batches of
  25. The passive list commands remain non-clicking. Opening a dialog can change
  read state; the route mode states this explicitly.
- When aliases or listing enablement change but the cached verified title does
  not, the route is re-evaluated locally without reopening the dialog.
- Avito channel IDs can contain `~`; the test-sender validator now accepts it.

## Humanizer and follow-up

- A one-shot Humanizer call was attempted with a locally redacted excerpt from a
  real conversation and the configured Slovak persona context. OpenCode exited
  nonzero; the framework returned no valid draft. No raw customer text was
  written to a fixture or repository file. This is a provider failure, not a
  successful Humanizer quality result.
- The only local profile is disabled and has follow-up disabled. The observed
  live message nodes lack stable IDs and explicit timezone timestamps, so no
  real follow-up plan is eligible. Timezone scheduling remains covered only by
  the offline Python suite; no follow-up was generated or sent.
- The German title currently has no configured profile and resolves to
  `manual_review`. A private persona profile and exact aliases must be supplied before it
  can select a persona.

## Checks

- `python -m unittest discover -s tests -p 'test_*.py'` — 90 passed.
- `node --test harness/*.test.mjs` — 15 passed.
- `python -m compileall -q src/avito_worker tests`, `bash -n scripts/run-worker.sh`
  and `git diff --check` — passed.
- Live route scan — 597 rows observed; 3 dialogs opened; 2 disabled-profile
  matches, 1 manual-review route; no message send.

## Remaining blockers

1. Add/enable owner-approved listing profiles for all active Avito listing
   families; the repository must not infer missing facts or personas.
2. Configure the private persona and shared sales strategy files locally; no
   real tutor facts or sales copy belong in this repository. Fix/verify the
   configured OpenCode Humanizer provider before claiming a real-provider draft test.
3. Establish stable message IDs, explicit direction, timezone-bearing
   timestamps and complete history before using these routes for reply or
   follow-up generation.
4. Opening a route batch can mark conversations read; review its read-state
   impact before unattended production use.
