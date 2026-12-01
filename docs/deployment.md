# Linux and VPS operating plan (list observer only; VPS not yet validated)

## Current readiness

The repository can run a **visible-list observer** on a Linux machine with the
owner's manually authenticated Chrome profile. This is not a production message
worker:

- `list-bootstrap`, `list-once` and `list-watch` observe visible conversation
  rows and metadata. They do not ingest message bodies or create verified
  per-message lead events.
- `route-scan` and `list-watch --route-dialogs` open a bounded set of dialogs
  to inspect the displayed ad title. Opening a dialog may mark it read.
- `./scripts/run-worker.sh` starts or reuses the configured Chrome, then runs
  one-minute passive `list-watch`. It does not open conversations. The explicit
  `./scripts/run-worker.sh routes` mode opts into title routing and may open up
  to 25 unmapped/stale dialogs per scan.
- `CDPReader.read_chats()` still fails closed on the current non-empty inbox.
  No live AI drafts, Telegram notifications, follow-ups or automatic replies
  are connected.
- A VPS deployment has not been installed or tested. The Systemd files are
  templates for list-only observation, are disabled, and are not a production
  service.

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

The list commands require the configured Chrome process and CDP endpoint to be
available; `./scripts/run-worker.sh` calls `open-messenger` first and starts
Chrome with the configured profile if it is stopped. The older `once`/`bootstrap`/`watch`
message-reader commands also prepare the browser session, but live ingestion
remains blocked and must not be used as a production service.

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
runs the passive foreground monitor, which starts/reuses Chrome and requires a
bootstrapped visible-list ledger. It does not read client messages or send
replies. Do not enable a timer for production message processing until G2 is
accepted and a separate deployment test has passed.

## Security and recovery

When Avito requests login, MFA, CAPTCHA or another security check, stop and let
the owner resolve it in the same visible browser. Resume only after fresh
account/profile verification. No CAPTCHA solver, stealth, proxy rotation or
anti-bot bypass is part of this project.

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

## Persistent passive monitor

`deploy/systemd/avito-worker.service` is the current user-service template. It
starts `scripts/run-worker.sh monitor`, which starts or reuses the configured
Work Chrome and then runs passive list monitoring. Chrome is started as a
transient user service when needed, with only display/session variables passed
to the Chrome process. The persistent monitor is opt-in; enabling it does not
enable message ingestion, AI replies or follow-ups.
