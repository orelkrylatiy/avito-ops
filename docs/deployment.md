# Linux and VPS operating plan (NOT a tested deployment recipe)

## Principle

Keep one persistent dedicated Chrome profile **on the machine that runs Chrome**, do not copy signed-in cookies between local Linux and VPS if it can be avoided. Authenticate manually on VPS using a secured visible browser (e.g. SSH-protected VNC/noVNC); then reuse the same profile across periodic jobs.

Do not run two Chrome processes using the same profile. A profile holds credential-equivalent state: restrict permissions and backup safely. Avito can expire or challenge sessions regardless of persistence.

## Modes

- `once` — one bounded poll and exit (future live adapter); use a systemd user timer, cron or a manual invocation, not both.
- `watch --interval 900` — one process repeats polls; use only after verified live adapter. Interval >=60s. Avoid overlapping scheduling.
- `probe-cdp` — connection check only, no inbox access. Useful while the live reader is still unimplemented.
- `bootstrap` — one-time seed of historical messages **after** confirming authenticated inbox. Never run again after production has begun.

## Safety and remote access

Chrome CDP at `127.0.0.1:<configured-port>` only. The current Work browser uses `9224`, recorded in the ignored local `.env.local`; the generic example uses `9222`. If worker and browser run on separate hosts, use a tunnel that exposes the remote endpoint at local loopback; **do not** bind CDP to `0.0.0.0`. Remote Chrome MCP is an optional isolated Chrome host with noVNC handoff, **not installed or required by this project**; review its own security assumptions before deploying.

When Avito requests login/MFA/CAPTCHA, stop; owner handles it manually in the same visible session. Resume only after fresh account-state verification. No captcha-solving module and no anti-bot circumvention.

## Draft systemd templates

Templates are in `deploy/systemd/` and **must not be enabled until the verified live adapter and a single-process lock exist**. Update the path, user, environment and browser ownership for your host; test `once` manually first. The CLI can start Chrome when it is stopped, using the configured persistent profile; it refuses to start a second instance if that same profile is already in use without CDP.

Do not claim automatic recovery from a CAPTCHA or login expiration. Send a human-action alert instead once Telegram exists.

## Privacy and observability

SQLite contains customer message text. Keep it outside Git under a protected local directory; never include it in debug bundles. Prefer encrypted disk on VPS, a minimal retention policy, and redacted operational logs. Do not export private HTML dumps to the repository.

