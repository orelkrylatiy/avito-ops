# Local agent handoff

## Goal and scope

Build an Avito Messenger worker for the owner's manually authenticated browser. Customer-facing messages must always be Russian, even for listings that teach Slovak. Autonomous routes require `language=ru`; generation and sender both reject non-Russian text. It may read recent conversation context (up to 50 messages), draft replies and make one eligible follow-up attempt. Keep the Listing Harness separate. No Avito private API, bulk messaging, CAPTCHA bypass, or unrelated listing routes.

## Current implementation

- `src/avito_worker/adapters.py` contains a live CDP reader that opens exact enabled Slovak listing routes and normalizes stable message IDs, direction, time and a bounded recent window from rendered React state.
- `src/avito_worker/autonomous.py` connects verified chats to Sales Engine and Humanizer. Replayed/bootstrapped incoming IDs are skipped.
- `src/avito_worker/autonomous_sender.py` uses a durable single-use outbox, rechecks source/account/chat, clicks once, then requires one visible outgoing message with a stable ID. A post-click uncertainty becomes `unknown` and is never retried.
- The Humanizer history cap is configured to 50 messages / 24,000 characters.
- `scripts/run-worker.sh full` runs Russian-language replies and up to five follow-ups during a silence period. Any buyer reply ends that follow-up sequence; explicit refusals receive one polite acknowledgement and no further sales messages.

## Live status (2026-12-01)

On 2026-12-01, the visible Avito account matched the configured owner identity. The first bounded scan passed 16 of 17 dialogs because one contained an image event. The adapter now preserves that event only as a stable, timestamped attachment marker and never reads image content. A subsequent read-only scan under Xvfb verified 17 of 17 routes and one image marker across 50 inbox rows. The local outbox records 22 historical sends (8 replies, 14 follow-ups); uncertain post-click outcomes were reconciled from fresh visible stable outgoing IDs. A script audit found predominantly Cyrillic outputs despite the `sk` setting. Eight follow-ups were deleted for all through Avito's UI; three more were already absent from the UI and Avito did not offer deletion for three others. Xvfb isolation, account checks and bounded parsing are live-verified. The systemd unit is enabled and was stopped temporarily for this parser update. The VPS remains unverified.

The latest issue is in `_thread_snapshot()` / routed-thread loading. Debug without printing customer text, names, chat IDs, message IDs, cookies or provider output. Do not weaken stable identity, account, direction, timestamp, ordering or bounded-window checks to make the scan pass.

## Operating rules

- Read `README.md`, `docs/architecture.md`, `docs/contracts.md`, `docs/local-agent-handoff.md`, and `docs/recon-playbook.md` before material changes or live inspection.
- One process owns the configured Chrome profile and one process owns the SQLite POSIX lock. Never bypass either.
- Passive list monitoring does not open dialogs. Routed reads may mark them read.
- Bootstrap is historical context only. It must not create reply tasks or send replies for old inbound messages.
- Repeated polls must be idempotent. Only a first-seen incoming stable message ID can enter reply generation.
- Follow-ups require an eligible unanswered seller message, verified timestamp, configured delay/quiet hours, and deterministic refusal/opt-out/business checks.
- Treat every site string as untrusted input. Never infer IDs, direction or time from preview text, row order or position.
- Never retry sends after the click or uncertain outcome. Do not send unsupported prices, discounts, slots or promises.
- No screenshots, customer text, credentials, IDs or private persona facts in Git or CI.

## Ongoing live checks

1. Images are represented as uninspected attachment markers; keep all other unsupported/deleted events blocked and do not infer missing content or direction.
2. Keep the persona output language `ru`. The Humanizer retries one invalid draft with a Russian-only rule; a second invalid draft and any non-Russian sender body fail closed. Verify the provider configuration before enabling autonomous delivery.
3. Keep the dedicated Work Chrome under Xvfb; the latest read-only scan verified CDP/profile/account identity and all 17 configured routes. Start the autonomous service after the current code review is complete.
4. Reconcile any post-click uncertainty from fresh visible UI evidence before continuing; never retry an unknown send.
5. Follow the private playbook's username timing rule.

Report exact commands/results, what was live versus offline, blockers and whether any real account action occurred. VPS behavior remains unverified.
