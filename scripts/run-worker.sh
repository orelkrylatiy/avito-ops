#!/usr/bin/env bash
# Foreground list monitor or explicitly authorized Slovak autonomous worker.
set -euo pipefail
root_dir="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$root_dir"
mode="${1:-monitor}"
if [[ "$mode" != "monitor" && "$mode" != "routes" ]]; then
  if [[ "$mode" != "full" ]]; then
    printf '%s\n' 'Usage: ./scripts/run-worker.sh [monitor|routes|full]' >&2
    exit 2
  fi
fi
if [[ ! -f .env.local ]]; then
  printf '%s\n' 'Missing .env.local: configure the existing Chrome profile and expected account first.' >&2
  exit 2
fi
set -a
# shellcheck disable=SC1091
source .env.local
set +a
if [[ "$mode" == "full" && -n "${HUMANIZER_ENV_FILE:-}" ]]; then
  if [[ ! -f "$HUMANIZER_ENV_FILE" ]]; then
    printf '%s\n' 'Configured HUMANIZER_ENV_FILE does not exist.' >&2
    exit 2
  fi
  set -a
  # shellcheck disable=SC1090
  source "$HUMANIZER_ENV_FILE"
  set +a
fi
# local_cdp_playwright temporarily removes proxy variables only while connecting
# to loopback Chrome. Keep them available to the outbound Humanizer providers.
if [[ "$mode" == "full" && -z "${AVITO_CDP_URL:-}" ]]; then
  printf '%s\n' 'Missing AVITO_CDP_URL in .env.local.' >&2
  exit 2
fi
if [[ -z "${AVITO_EXPECTED_ACCOUNT_NAME:-}" ]]; then
  printf '%s\n' 'Missing AVITO_EXPECTED_ACCOUNT_NAME in .env.local; refusing to run without the account guard.' >&2
  exit 2
fi
db_path="${AVITO_DB_PATH:-.avito-local/worker.sqlite3}"
if [[ "${AVITO_CHROME_ISOLATED_DISPLAY:-false}" == "true" ]]; then
  printf '%s\n' 'Starting or reusing the Work Chrome in a private Xvfb display; desktop windows are not targeted.' >&2
else
  printf '%s\n' 'Starting or reusing the configured visible Work Chrome on the Messenger inbox.' >&2
fi
.venv/bin/avito-worker --db "$db_path" open-messenger
poll_interval="${AVITO_POLL_INTERVAL_SECONDS:-60}"
if [[ ! "$poll_interval" =~ ^[0-9]+$ || "$poll_interval" -lt 60 ]]; then
  printf '%s\n' 'AVITO_POLL_INTERVAL_SECONDS must be an integer >=60.' >&2
  exit 2
fi
if [[ "$mode" == "full" ]]; then
  printf '%s\n' 'Starting autonomous Slovak replies and one-shot follow-ups for exact enabled routes within the first 50 inbox dialogs. Opened chats may be marked read. Unknown send outcomes are never retried. Press Ctrl+C to stop.' >&2
  worker=(.venv/bin/avito-worker --db "$db_path" autonomous \
    --cdp "$AVITO_CDP_URL" \
    --expected-account-name "$AVITO_EXPECTED_ACCOUNT_NAME" \
    --listing-config "${AVITO_LISTING_CONFIG_PATH:-.avito-local/listings.json}" \
    --interval "$poll_interval")
  if [[ "${AVITO_PROCESS_EXISTING_UNANSWERED:-false}" == "true" ]]; then
    worker+=(--process-existing-unanswered)
  fi
  exec "${worker[@]}"
fi
worker=(.venv/bin/avito-worker --db "$db_path" list-watch --interval "$poll_interval")
if [[ "$mode" == "routes" ]]; then
  printf '%s\n' 'Starting list monitoring with bounded ad-title routing. It will open up to 25 unmapped or stale dialogs per poll, which may mark them read. No messages will be sent. Press Ctrl+C to stop.' >&2
  worker+=(--route-dialogs)
else
  printf '%s\n' 'Starting passive list monitoring. It will not open conversation rows and will not send messages. Press Ctrl+C to stop.' >&2
fi
exec "${worker[@]}"
