# Passive worker launch hardening — 2026-11-30

## Result

The foreground launcher now defaults to passive conversation-list monitoring.
Bounded dialog opening for listing-title routing is an explicit `routes` mode.
Live Avito reconnaissance was blocked in this execution environment, so no
current DOM or account behavior was asserted.

## Live inspection attempt

- The Playwright browser-session inventory returned no available browser session.
- The configured loopback CDP probe reported Chrome unavailable.
- No second Chrome profile was launched and no account data was read or changed.
- No message was sent; no inbox data was ingested.

## Changes

- `scripts/run-worker.sh` defaults to passive `list-watch --adaptive` without
  `--route-dialogs`.
- `scripts/run-worker.sh routes` explicitly enables bounded ad-title routing;
  its startup message says that up to 25 unmapped/stale dialogs may be opened
  per poll and that opening may mark them read.
- `README.md` documents both modes and their effects.

The passive list observer records stable channel IDs and preview metadata only.
Its unread activity signal is not a verified incoming message. Live message
ingestion remains blocked pending stable message IDs, explicit direction,
timestamps and proven conversation-history coverage.

## Checks

- `python -m unittest discover -s tests -p 'test_*.py'` — 91 passed.
- `node --test harness/*.test.mjs` — 15 passed.
- `bash -n scripts/run-worker.sh` — passed.
- `git diff --check` — passed.
- `avito-worker probe-cdp` — blocked: configured Chrome CDP endpoint unavailable.

## Run

After manually starting the dedicated authenticated Chrome profile, configure
`.env.local`, bootstrap the intended database once with `list-bootstrap`, then
run `./scripts/run-worker.sh` in the foreground. Stop it with Ctrl+C. Do not
start another worker or the Listing Harness against the same profile/database.
Use `./scripts/run-worker.sh routes` only for explicit title-route discovery.
The full message-processing mode is not available.

## Next milestone

Restore access to the already authenticated browser and repeat passive
reconnaissance. To unblock live ingestion, establish stable message identity,
per-message direction and timestamps, and complete history coverage on an
owner-designated test conversation without persisting private chat content.
