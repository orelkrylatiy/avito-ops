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
if [[ "$mode" != "monitor" ]]; then
  printf '%s\n' 'Usage: ./scripts/run-worker.sh [monitor|full]' >&2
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
printf '%s\n' 'Starting foreground list monitoring with bounded ad-title routing; opening an unmapped chat may mark it read. No messages will be sent. Press Ctrl+C to stop.' >&2
exec .venv/bin/avito-worker --db "${AVITO_DB_PATH:-.avito-local/worker.sqlite3}" list-watch --adaptive --route-dialogs
