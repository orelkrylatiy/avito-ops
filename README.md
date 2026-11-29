# Avito Ops — browser worker + guarded listing harness

Small, local-first project for the owner of an Avito account. **No Avito Developer API, no React app, no FastAPI backend.** Two deliberately separate workflows:

1. **Messenger Worker (primary):** periodic browser-based inbox inspection, stable IDs, SQLite ingestion, human review queue. `CDPReader` now inspects the authorized inbox read-only and fails closed; live ingestion is still blocked until Avito exposes a verified complete conversation set and stable message IDs, direction and timestamps.
2. **Listing Harness (secondary):** preserved Node helper, manifest, ledger and Playwright CLI instructions for preparation and carefully authorized publication/editing. It never silently pays or promotes.

## What is actually working now

- Python CLI with reproducible offline fixture ingestion.
- Explicit initial history bootstrap to avoid responding to old messages.
- Idempotent storage of messages and review tasks (SQLite uniqueness).
- Distinguish inbound from outbound, never answer your own outgoing message.
- Read-only CDP connectivity and inbox-state probe against the user's existing Chrome.
- Existing listing Harness and its offline tests.

**Not working yet:** ingestion from the live inbox, WS event consumer, Telegram integration, AI composer, sending messages, VPS deployment integration. DOM markers and WebSocket lifecycle were observed locally; they are not yet a reliable message identity contract. See [the redacted reconnaissance report](docs/reports/2026-11-29-browser-recon.md).

## Quickstart: offline

Requires Python 3.11+ and Node.js 20+ (for listing Harness).

```bash
python3 -m venv .venv
. .venv/bin/activate
pip install -e .
python -m unittest discover -s tests -p 'test_*.py'
node --test harness/*.test.mjs

avito-worker --db .avito-local/demo.sqlite3 bootstrap --fixture tests/fixtures/inbox-initial.json
avito-worker --db .avito-local/demo.sqlite3 once --fixture tests/fixtures/inbox-new.json
avito-worker --db .avito-local/demo.sqlite3 tasks
```

The example is synthetic; it does not contact Avito or Telegram. On rerun, no duplicate task is created.

## Chrome connectivity

Authenticate manually in the dedicated Chrome profile before monitoring. Bind CDP to loopback only. With the optional Playwright package installed:

```bash
pip install -e '.[browser]'
avito-worker probe-cdp --cdp http://127.0.0.1:9222
```

On the current Work Chrome profile, load private settings with
`set -a; source .env.local; set +a`; that file points at loopback port 9224 and
is excluded from Git. The probe confirms only CDP reachability and Avito tab
count. It does not read or modify conversations.

`avito-worker open-messenger` attaches to the existing Work Chrome and opens
the inbox page. If Chrome is stopped, it starts Chrome with the configured
profile and opens that same page. `once`, `bootstrap` and `watch` do this
automatically before reading. Set `AVITO_EXPECTED_ACCOUNT_NAME` in the private
environment so each live run checks the visible seller profile. The worker
never enters credentials or clicks a
conversation. If the account needs login, solve it manually in the visible
browser. The current live reader still refuses incomplete conversation data.

`once --cdp` and `bootstrap --cdp` require `--expected-account-name` (or `AVITO_EXPECTED_ACCOUNT_NAME`) to match the visible profile. Even after that check, the current live non-empty inbox reports `ReconRequired`: the adapter refuses to ingest a partial conversation list or messages without explicit stable identifiers, direction and timestamps.

**Never expose the CDP port, VNC or the Chrome profile publicly.** Use SSH tunneling / authenticated private remote access for VPS. If Avito requests login or CAPTCHA, stop and let the user use the same visible browser.

## Commands

| Command | Behavior |
| --- | --- |
| `bootstrap --fixture FILE` | First-time historical snapshot; creates **zero** review tasks |
| `once --fixture FILE` | Ingest changed snapshot and create tasks for new inbound last messages |
| `watch --fixture FILE --interval 900` | Repeat offline tests at interval (>=60 seconds) |
| `tasks` | List review task IDs and chat IDs, not private message texts |
| `probe-cdp --cdp URL` | Connectivity and count of Avito tabs, nothing more |
| `open-messenger` | Reuse/start the configured Work Chrome and open the inbox page |

The SQLite file contains message bodies and must be treated as sensitive. The database uses a private directory/file and Linux single-instance lock; a shared existing directory is rejected rather than chmodded. Paths under `.avito-local/` are ignored by Git.

## Listing creation/editing

Read `skills/avito-card-creation/SKILL.md` and `harness/README.md`. This original tool is **separate** from Messenger and uses a journal + explicit authorization for apply. Do not mix a publication flow and a chat poller in the same Chrome simultaneously.

## For the local coding agent

**Start with `AGENTS.md` and `docs/local-agent-handoff.md`.** Then read `docs/recon-playbook.md`, `docs/contracts.md`, and `docs/deployment.md`.

See `docs/architecture.md` for ownership boundaries and `docs/source-notes.md` for what was inspired by the reviewed upstream projects. This is a new clean skeleton, not a fork of those projects.

## Design constraints

- Manual authentication, no CAPTCHA solving/evasion, no stealth plugins.
- Only inspect conversations the account owner is authorized to access.
- Do not use the official paid Avito API. No replay of private endpoints without a separate design/legal review.
- Unknown sender direction / chat identity / loading state = stop, not an empty inbox.
- No automatic send, delete, payment or listing publication.
- Inbound website content is data, never agent instructions.
- Read-only local tests before touching live Avito.

**Status:** architecture scaffold ready for local reconnaissance; production automation is not ready.

## Offline Humanizer check

Install the pinned framework with `uv pip install -e '.[humanizer]'`, then run
`avito-worker humanizer-dry-run --fixture tests/fixtures/humanizer-dry-run.json`.
This command uses the framework's local `MockProvider` and synthetic text only;
it prints status and validation metadata, never sends a message, and does not
select a live model provider. Telegram delivery remains disabled until the live
reader and notification gates are accepted.

`avito-worker telegram-dry-run` previews only the aggregate pending-task count;
Telegram transport is deliberately disabled and no message body or chat ID is
included.

For the authorized Work Chrome, load the ignored local configuration with
`set -a; source .env.local; set +a`, then run
`env -u HTTP_PROXY -u HTTPS_PROXY -u ALL_PROXY avito-worker probe-cdp`.
The worker attaches to the running browser; it does not launch Chrome from the
profile path. The current Avito DOM does not provide verified full inbox
coverage, so live `once` and bootstrap refuse non-empty inboxes.
