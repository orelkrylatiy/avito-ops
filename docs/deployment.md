# Linux and VPS operating plan

## Current readiness

On 2026-12-01, VPS `/home/ubuntu/avito-ops` was fast-forwarded to `5dc5b46`; `avito-worker.service` is enabled and running in `autonomous` mode. Chromium is configured from the private environment and launched under Xvfb as the unprivileged `ubuntu` user; CDP is loopback-only. A live probe reported one Avito tab. Four autonomous passes completed for six chats each with zero errors and zero replies; two eligible follow-ups were sent in the first pass. Telegram `getMe` succeeded, the worker acknowledged one queued update, and one Telegram subscriber is active. Service restart count was zero at verification. A Telegram acknowledgement confirms polling and bot send capability, not delivery of an Avito lead notification to every intended recipient. Image contents remain uninspected metadata.

- `list-bootstrap`, `list-once` and `list-watch` observe visible conversation
  rows and metadata. They do not ingest message bodies or create verified
  per-message lead events.
- `route-scan` and `list-watch --route-dialogs` open a bounded set of dialogs
  to inspect the displayed ad title. Opening a dialog may mark it read.
- `./scripts/run-worker.sh monitor` remains a passive list observer; `routes`
  opens bounded dialogs to resolve ad titles; `full` sends autonomously on
  explicitly enabled routes whose persona language is `ru`. Opening dialogs may mark them read.
- Stable React message IDs, author and timestamps were verified across all 17
  routed dialogs. Image contents remain unread and other unsupported events fail closed.
- The autonomous path has a durable one-click outbox and unknown-outcome
  recovery. The VPS systemd unit is enabled and runs full mode; generation and Telegram delivery still need live confirmation.

## Principle

Keep one persistent dedicated Chrome profile **on the machine that runs Chrome**.
Prefer manual login on the VPS through a secured visible browser (for example,
SSH-protected VNC/noVNC); do not copy signed-in cookies or browser storage from
the local machine. Avito may expire or challenge sessions regardless of
persistence.

Do not run two Chrome processes using the same profile. A browser profile holds
credential-equivalent state: restrict permissions, keep backups private and
never place it in Git or a shared directory.

## Requirements for a list-only Linux host

- A dedicated Linux user and a private home directory.
- Python 3.11+ and the project installed in a virtual environment.
- Google Chrome/Chromium installed for that user.
- Playwright browser dependency installed with `pip install -e '.[browser]'`.
- A dedicated Chrome user-data directory owned by that user.
- Chrome remote debugging bound only to `127.0.0.1`.
- A manually authenticated Avito session and a verified visible seller name.
- A private SQLite directory (mode 0700) and database (mode 0600).
- Secure, authenticated remote desktop access if manual login or CAPTCHA
  handling is needed. Never expose VNC/noVNC or CDP publicly.

The Humanizer extra is not required for list observation. Installing it does not
enable live generation.

## Private environment

Copy `.env.example` to an ignored local `.env.local` and fill in the
machine-specific values. Never commit `.env.local`, browser profile files,
message text, cookies, OTPs, tokens or screenshots.

At minimum configure:

- AVITO_DB_PATH: private database path outside the repository.
- AVITO_CDP_URL: loopback endpoint, for example http://127.0.0.1:9222.
- AVITO_CHROME_USER_DATA_DIR and AVITO_CHROME_PROFILE_DIRECTORY: the profile
  used by the running Chrome.
- AVITO_CHROME_EXECUTABLE: optional absolute path to Chrome/Chromium when it is
  not available on PATH (for example, a managed Playwright Chromium binary).
- AVITO_CHROME_NO_SANDBOX: opt in only when the host prevents Chromium's user
  namespace sandbox; run the browser as a dedicated unprivileged user.
- AVITO_CHROME_PROXY_SERVER: optional loopback SOCKS5 endpoint for Chrome,
  such as `socks5://127.0.0.1:10922`; credentials and non-loopback endpoints
  are rejected.
- AVITO_EXPECTED_ACCOUNT_NAME: exact visible seller/profile name.
- AVITO_LISTING_CONFIG_PATH: private listing-to-persona route manifest.
- AVITO_PERSONA_DIR: private directory containing one JSON file per persona.
- AVITO_SALES_PLAYBOOK_PATH: private shared sales strategy file.
- AVITO_TEST_CHAT_ID: leave empty unless preparing a separate owner-controlled
  manual test-send experiment.

### Private sales configuration

Create the ignored local configuration from sanitized templates:

~~~bash
mkdir -p .avito-local/personas
cp docs/examples/listings.example.json .avito-local/listings.json
cp docs/examples/persona.example.json .avito-local/personas/example-tutor.json
cp docs/examples/sales-playbook.example.md .avito-local/sales-playbook.md
~~~

Fill the placeholders locally and keep the sample listing disabled until its
ID, title and persona facts are verified. The listing manifest contains only
Avito IDs, visible titles/aliases, persona IDs, enabled flags and timezones.
The persona JSON contains approved facts, offer, positioning, voice and
follow-up settings. The shared playbook contains the common sales strategy.
Customer-specific progress stays in SQLite.

For another Avito account, use a separate listing manifest and persona
directory, then point AVITO_LISTING_CONFIG_PATH and AVITO_PERSONA_DIR at them.
AVITO_SALES_PLAYBOOK_PATH can remain shared. Never put real names, prices,
contact handles, tutor biographies, sales copy, customer messages or account
IDs in tracked files, tests, screenshots or pull requests. The whole
.avito-local/ directory is excluded by Git.

If upgrading an older inline schema_version 1 config that contains playbook_id,
migrate it before starting the Worker: create the route-only schema_version 2
manifest, move approved facts/offer/voice/positioning into the matching persona
JSON, and put the shared strategy in sales-playbook.md. The old repository
playbook lookup is intentionally no longer supported.

When deploying to a VPS, transfer the private config files separately through
an authenticated file-transfer channel and restrict their filesystem
permissions. Do not rely on Git to move them, and do not bundle browser
credentials or the Chrome profile with persona files.

The commands require the configured Chrome process and CDP endpoint to be
available; `./scripts/run-worker.sh` calls `open-messenger` first and starts
Chrome with the configured profile if it is stopped. The `full` mode uses the
verified bounded reader and autonomous outbox on enabled Slovak routes. The
older `once`/`bootstrap`/`watch` commands remain fixture-oriented; use the
dedicated autonomous command for live replies and follow-ups.

## Safe list-only smoke test

1. Install the project and optional browser dependency.
2. Run `open-messenger` or `./scripts/run-worker.sh` to start/reuse Chrome with
   the dedicated profile and loopback CDP port.
3. Log in to Avito manually and confirm the visible seller account.
4. Load `.env.local` into the shell.
5. Probe CDP and the configured profile.
6. Run `list-bootstrap` once against the intended database; this seeds the
   currently visible channel ledger and creates no message tasks.
7. For passive monitoring, run `list-watch --interval 60 --no-socket-diagnostics`.
   This does not open conversation rows.
8. Use `route-scan` or `list-watch --route-dialogs` only when explicitly
   willing to open the selected dialogs and accept the possible read-state
   side effect.
9. Stop the Worker before running another command against the same profile or
   database. The Store enforces a POSIX single-instance DB lock.

Do not treat an unread candidate as a confirmed incoming message. Platform
system events can also be unread, and list previews do not provide stable
message IDs.

## Modes and Systemd templates

- `probe-cdp`: connectivity/account-profile preflight only.
- `list-bootstrap`: seed visible channel metadata; no message history.
- `list-once`: one visible-list scan.
- `list-watch`: foreground visible-list polling; the launch script uses a one-minute interval.
- `route-scan`: explicitly open a bounded set of dialogs and read ad titles.
- `once` / `bootstrap` / `watch`: message-reader commands; the current live
  reader blocks on the non-empty inbox and these are not production-ready.

The `deploy/systemd/avito-worker.service` template is not enabled by Git. It
runs the autonomous Slovak worker and uses the private `.env.local` and SQLite
database. The local user unit is disabled; a VPS installation has not been
tested. Do not run it alongside another Worker on the same Chrome profile.

## Security and recovery

When Avito requests login, MFA, CAPTCHA or another security check, stop and let
the owner resolve it manually. The isolated Xvfb display has no public VNC
endpoint; switch to a visible owner-controlled session only for manual recovery.
Resume only after fresh account/profile verification. No CAPTCHA solver,
stealth, proxy rotation or anti-bot bypass is part of this project.

Keep CDP at loopback. If the Worker and browser must be on different hosts, use
an authenticated tunnel that exposes the remote endpoint locally; never bind
CDP to `0.0.0.0`. Remote browser hosting is optional infrastructure, not a
business-logic dependency.

SQLite contains customer message text once message ingestion is enabled. Keep
the DB outside Git, use encrypted storage on a VPS where possible, define a
retention policy before production and keep logs redacted. Do not export raw
HTML, message bodies or browser payloads into debug bundles.

## Owner workstation note

The local user units `avito-observer.service` and
`avito-observer.timer` were disabled on 2026-11-29 at the owner's request for
foreground execution. The user-specific environment, browser profile and
SQLite database are outside Git. This note describes the previous workstation
setup, not a verified VPS deployment.

## Persistent Slovak worker

`deploy/systemd/avito-worker.service` is the current user-service template. It
starts `scripts/run-worker.sh full`, which starts or reuses the configured
Work Chrome and runs the autonomous Slovak worker. When
`AVITO_CHROME_ISOLATED_DISPLAY=true`, Chrome starts under `xvfb-run` using the
same owner profile; the launcher drops `WAYLAND_DISPLAY` and tags the Chrome
process so the Worker refuses to attach to a desktop-visible instance. CDP
remains loopback-only. This isolation has not yet been live-verified. The worker
opens exact enabled routes and may mark them read. Keep only one Worker process
per Chrome profile and SQLite DB.
