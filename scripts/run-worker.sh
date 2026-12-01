#!/usr/bin/env bash
# Foreground list-only monitor. Full message automation is not available yet.
set -euo pipefail
root_dir="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$root_dir"
mode="${1:-monitor}"
if [[ "$mode" == "full" ]]; then
  printf '%s\n' 'Full automation is unavailable: live message identity, complete history, listing routing and automatic sending remain unverified. For an owner-controlled test chat only, use avito-worker inspect-send-ui and send-test.' >&2
  exit 2
fi
if [[ "$mode" != "monitor" && "$mode" != "routes" ]]; then
  printf '%s\n' 'Usage: ./scripts/run-worker.sh [monitor|routes|full]' >&2
  exit 2
fi
if [[ ! -f .env.local ]]; then
  printf '%s\n' 'Missing .env.local: configure the existing Chrome profile and expected account first.' >&2
  exit 2
fi
set -a
# shellcheck disable=SC1091
source .env.local
set +a
unset HTTP_PROXY HTTPS_PROXY ALL_PROXY http_proxy https_proxy all_proxy
if [[ -z "${AVITO_EXPECTED_ACCOUNT_NAME:-}" ]]; then
  printf '%s\n' 'Missing AVITO_EXPECTED_ACCOUNT_NAME in .env.local; refusing to run without the account guard.' >&2
  exit 2
fi
db_path="${AVITO_DB_PATH:-.avito-local/worker.sqlite3}"
printf '%s\n' 'Starting or reusing the configured Work Chrome on the Messenger inbox.' >&2
.venv/bin/avito-worker --db "$db_path" open-messenger
poll_interval="${AVITO_POLL_INTERVAL_SECONDS:-60}"
worker=(.venv/bin/avito-worker --db "$db_path" list-watch --interval "$poll_interval")
if [[ "$mode" == "routes" ]]; then
  printf '%s\n' 'Starting list monitoring with bounded ad-title routing. It will open up to 25 unmapped or stale dialogs per poll, which may mark them read. No messages will be sent. Press Ctrl+C to stop.' >&2
  worker+=(--route-dialogs)
else
  printf '%s\n' 'Starting passive list monitoring. It will not open conversation rows and will not send messages. Press Ctrl+C to stop.' >&2
fi
exec "${worker[@]}"
