"""Deterministic CLI for fixtures, read-only observation and allowlisted test sends.

Production inbox parsing and automated sends remain gated on live reconnaissance.
"""

import argparse
import asyncio
import json
import logging
from logging.handlers import RotatingFileHandler
import os
import stat
import sys
import time
from datetime import UTC, datetime
from pathlib import Path

from .adapters import CDPReader, FixtureReader
from .browser_session import ensure_messenger_open, verify_configured_chrome_profile
from .core import run_once
from .conversation_list import ConversationListReader
from .store import Store

LOGGER = logging.getLogger("avito_worker")


def parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="avito-worker")
    p.add_argument(
        "--db", default=os.environ.get("AVITO_DB_PATH", ".avito-local/worker.sqlite3")
    )
    commands = p.add_subparsers(dest="action", required=True)
    for name in ("bootstrap", "once", "watch"):
        cmd = commands.add_parser(name)
        cmd.add_argument(
            "--fixture", help="Offline normalized fixture; no real browser"
        )
        cmd.add_argument(
            "--cdp", help="Local Chrome CDP endpoint for read-only inbox inspection"
        )
        cmd.add_argument(
            "--expected-account-name",
            default=os.environ.get("AVITO_EXPECTED_ACCOUNT_NAME"),
            help="Exact visible seller/profile name; required for live inbox verification",
        )
        cmd.add_argument(
            "--listing-config",
            default=os.environ.get("AVITO_LISTING_CONFIG_PATH", ".avito-local/listings.json"),
            help="Private listing/persona routing used for follow-up eligibility",
        )
        if name == "watch":
            cmd.add_argument("--interval", type=int, default=900)
    autonomous = commands.add_parser(
        "autonomous",
        help="Run the owner-authorized Russian-language reply and follow-up worker",
    )
    autonomous.add_argument("--cdp", help="Local Chrome CDP endpoint")
    autonomous.add_argument("--interval", type=int, default=60)
    autonomous.add_argument(
        "--process-existing-unanswered", action="store_true",
        help="Reply to the latest verified inbound in routed chats, even if it predates bootstrap",
    )
    autonomous.add_argument(
        "--expected-account-name",
        default=os.environ.get("AVITO_EXPECTED_ACCOUNT_NAME"),
        help="Exact visible seller/profile name; required for live operation",
    )
    autonomous.add_argument(
        "--listing-config",
        default=os.environ.get("AVITO_LISTING_CONFIG_PATH", ".avito-local/listings.json"),
        help="Private listing/persona routing configuration",
    )
    for name in ("list-bootstrap", "list-once", "list-watch"):
        cmd = commands.add_parser(name)
        cmd.add_argument("--cdp", help="Loopback CDP endpoint for the already-open inbox")
        if name == "list-watch":
            cmd.add_argument("--interval", type=int, default=300, help="Seconds between completed scans (minimum 60)")
            cmd.add_argument("--adaptive", action="store_true", help="Check every minute for five minutes after an unread signal; otherwise 7–10 minutes")
            cmd.add_argument("--no-socket-diagnostics", action="store_true", help="Disable passive WebSocket metadata logging")
        cmd.add_argument(
            "--expected-account-name",
            default=os.environ.get("AVITO_EXPECTED_ACCOUNT_NAME"),
            help="Exact visible seller/profile name used as an account guard",
        )
        if name == "list-watch":
            cmd.add_argument(
                "--route-dialogs", action="store_true",
                help="Also open unmapped/stale dialogs to read their ad title; opening may mark them read",
            )
            cmd.add_argument("--route-limit", type=int, default=25, help="Maximum dialogs to open per poll")
            cmd.add_argument("--listing-config", default=os.environ.get("AVITO_LISTING_CONFIG_PATH", ".avito-local/listings.json"))
    route_scan = commands.add_parser(
        "route-scan", help="Resolve dialog-to-listing routes by opening dialogs; may mark them read"
    )
    route_scan.add_argument("--cdp", help="Loopback CDP endpoint for the configured Work Chrome")
    route_scan.add_argument("--expected-account-name", default=os.environ.get("AVITO_EXPECTED_ACCOUNT_NAME"))
    route_scan.add_argument("--listing-config", default=os.environ.get("AVITO_LISTING_CONFIG_PATH", ".avito-local/listings.json"))
    route_scan.add_argument("--limit", type=int, default=25, help="Maximum dialogs to open this run (1..100)")
    route_scan.add_argument("--max-age-days", type=int, default=30, help="Recheck unchanged routes after this many days")
    route_scan.add_argument("--recheck-all", action="store_true", help="Reopen every visible channel and refresh its title")
    probe = commands.add_parser("probe-cdp")
    probe.add_argument(
        "--cdp", default=os.environ.get("AVITO_CDP_URL", "http://127.0.0.1:9222")
    )
    humanizer = commands.add_parser("humanizer-dry-run")
    humanizer.add_argument(
        "--fixture", required=True, help="Synthetic conversation fixture"
    )
    chat_synthetic = commands.add_parser(
        "chat-synthetic", help="Build and validate a synthetic reply with MockProvider only"
    )
    chat_synthetic.add_argument("--fixture", required=True, help="Synthetic listing, runtime and conversation fixture")
    followup = commands.add_parser("followup-synthetic")
    followup.add_argument("--fixture", required=True, help="Synthetic data only; may be sent to a model provider")
    followup.add_argument("--opencode-model", help="Explicit OpenCode provider/model; omit for mock")
    followup.add_argument("--use-existing-proxy", action="store_true", help="Keep existing proxy environment for model provider")
    commands.add_parser("telegram-dry-run")
    commands.add_parser("open-messenger")
    sockets = commands.add_parser("socket-diagnostics", help="Opt-in passive metadata-only WebSocket observation")
    sockets.add_argument("--duration", type=int, default=30, help="Observation seconds, 1..300")
    sockets.add_argument("--retention-hours", type=int, default=24, help="Retention, 1..168 hours")
    sockets.add_argument("--cdp", help="Loopback Chrome CDP endpoint")
    sockets.add_argument("--expected-account-name", default=os.environ.get("AVITO_EXPECTED_ACCOUNT_NAME"))
    for name in ("inspect-send-ui", "send-test"):
        send_cmd = commands.add_parser(
            name,
            help="Inspect or send one manually confirmed message to AVITO_TEST_CHAT_ID only",
        )
        send_cmd.add_argument("--chat-id", required=True, help="Exact channel ID of the allowlisted test conversation")
        send_cmd.add_argument("--cdp", help="Loopback CDP endpoint for the configured Work Chrome")
        send_cmd.add_argument(
            "--expected-account-name",
            default=os.environ.get("AVITO_EXPECTED_ACCOUNT_NAME"),
            help="Exact visible seller/profile name used as an account guard",
        )
    commands.add_parser("tasks")
    routes = commands.add_parser("listing-routes", help="Show cached listing routes and the manual-review queue")
    routes.add_argument("--all", action="store_true", help="Include uniquely matched enabled routes")
    commands.add_parser("followups", help="Show follow-up plan metadata without message text")
    due = commands.add_parser("followups-due", help="Show due candidates; fresh chat verification still required")
    due.add_argument("--config", default=os.environ.get("AVITO_LISTING_CONFIG_PATH", ".avito-local/listings.json"))
    followup_draft = commands.add_parser("followup-draft", help="Show one explicitly selected active review draft")
    followup_draft.add_argument("--chat-id", required=True)
    followup_draft.add_argument("--outbound-message-id", required=True)
    return p


async def execute(args: argparse.Namespace) -> None:
    if args.action == "chat-synthetic":
        from .humanizer import run_chat_synthetic

        print(json.dumps(run_chat_synthetic(args.fixture), ensure_ascii=False))
        return
    if args.action == "followup-synthetic":
        from .humanizer import run_followup_synthetic

        print(json.dumps(run_followup_synthetic(args.fixture, model=args.opencode_model,
                                                use_existing_proxy=args.use_existing_proxy), ensure_ascii=False))
        return
    if args.action == "humanizer-dry-run":
        from .humanizer import run_fixture_dry_run

        print(json.dumps(run_fixture_dry_run(args.fixture), ensure_ascii=False))
        return
    if args.action == "probe-cdp":
        result = await CDPReader(args.cdp).probe()
        LOGGER.info(
            "cdp_probe reachable=%s avito_tabs=%s",
            result.get("cdp_reachable", False),
            result.get("avito_tabs", 0),
        )
        print(json.dumps(result, ensure_ascii=False))
        return
    if args.action == "open-messenger":
        cdp_url = os.environ.get("AVITO_CDP_URL", "http://127.0.0.1:9222")
        store = Store(Path(args.db))
        try:
            result = await ensure_messenger_open(
                cdp_url,
                os.environ.get("AVITO_CHROME_USER_DATA_DIR"),
                os.environ.get("AVITO_CHROME_PROFILE_DIRECTORY", "Default"),
                os.environ.get("AVITO_EXPECTED_ACCOUNT_NAME"),
            )
            LOGGER.info(
                "browser_session status=%s launched_chrome=%s avito_tabs=%d",
                result["status"],
                result["launched_chrome"],
                result["avito_tabs"],
            )
            print(json.dumps(result, ensure_ascii=False))
        finally:
            store.close()
        return
    store = Store(Path(args.db))
    try:
        if args.action == "autonomous":
            from .autonomous import create_provider, make_chat_handler
            from .guards import HumanRequired, ReconRequired
            from .listing_config import load_listings
            from playwright.async_api import Error as PlaywrightError
            from .notifications import send_pending_telegram_notifications

            cdp_url = args.cdp or os.environ.get("AVITO_CDP_URL")
            if not cdp_url:
                raise ValueError("Set AVITO_CDP_URL or pass --cdp")
            if not args.expected_account_name:
                raise ValueError("Set AVITO_EXPECTED_ACCOUNT_NAME before autonomous operation")
            if args.interval < 60:
                raise ValueError("Autonomous interval must be >=60 seconds")
            listings = load_listings(args.listing_config)
            enabled_listings = [
                listing for listing in listings.values()
                if listing.enabled and listing.language == "ru"
            ]
            if not enabled_listings or any(
                listing.enabled and listing.language != "ru" for listing in listings.values()
            ):
                raise ValueError("Every enabled autonomous route must use Russian (language=ru).")
            bot_status: dict[str, object] = {
                "browser_ok": False, "last_pass": None,
                "started_monotonic": time.monotonic(),
            }

            async def with_telegram(awaitable):
                task = asyncio.create_task(awaitable)
                while not task.done():
                    await asyncio.wait({task}, timeout=5)
                    send_pending_telegram_notifications(store, status=bot_status)
                return task.result()

            async def telegram_aware_sleep(seconds: int) -> None:
                deadline = asyncio.get_running_loop().time() + seconds
                while True:
                    remaining = deadline - asyncio.get_running_loop().time()
                    if remaining <= 0:
                        return
                    await asyncio.sleep(min(5, remaining))
                    send_pending_telegram_notifications(store, status=bot_status)

            async def recover_browser() -> None:
                while True:
                    try:
                        await ensure_messenger_open(
                            cdp_url,
                            os.environ.get("AVITO_CHROME_USER_DATA_DIR"),
                            os.environ.get("AVITO_CHROME_PROFILE_DIRECTORY", "Default"),
                            args.expected_account_name,
                        )
                        return
                    except (HumanRequired, ReconRequired, PlaywrightError, TimeoutError) as exc:
                        reason = str(exc) if isinstance(exc, (HumanRequired, ReconRequired)) else ""
                        LOGGER.warning(
                            "browser_recovery_retry error_type=%s reason=%s",
                            type(exc).__name__, reason,
                        )
                        await asyncio.sleep(args.interval)

            await with_telegram(recover_browser())

            reader = CDPReader(
                cdp_url,
                expected_account_name=args.expected_account_name,
                listings=listings,
                watch_top_rows=int(os.environ.get("AVITO_WATCH_TOP_ROWS", "10")),
            )

            if not store.bootstrapped:
                while True:
                    reader.scan_all_routes = True
                    try:
                        baseline = await with_telegram(reader.read_chats())
                        break
                    except (HumanRequired, ReconRequired, PlaywrightError, TimeoutError) as exc:
                        reason = str(exc) if isinstance(exc, (HumanRequired, ReconRequired)) else ""
                        LOGGER.warning(
                            "autonomous_bootstrap_retry error_type=%s reason=%s",
                            type(exc).__name__, reason,
                        )
                        await with_telegram(recover_browser())
                        await telegram_aware_sleep(args.interval)
                    finally:
                        reader.scan_all_routes = False
                imported = store.ingest(baseline, bootstrap=True)
                LOGGER.info(
                    "autonomous_bootstrap chats=%d messages=%d tasks=%d",
                    imported["chats"], imported["new_messages"], imported["review_tasks"],
                )

            provider = create_provider()
            while True:
                handler, counts = make_chat_handler(
                    store=store,
                    listings=listings,
                    provider=provider,
                    expected_account_name=args.expected_account_name,
                    process_existing_unanswered=args.process_existing_unanswered,
                )
                reader.chat_handler = handler
                due_followups = store.due_followup_candidates(
                    now=datetime.now(UTC), listings=listings
                )
                unknown_followups = store.unknown_followup_candidates(
                    now=datetime.now(UTC), listings=listings
                )
                generation_retries = store.due_autonomous_generation_retries(
                    now=datetime.now(UTC), listings=listings
                )
                unanswered_inbounds = store.unanswered_inbound_candidates(
                    now=datetime.now(UTC), listings=listings
                )
                forced_followups = [*due_followups, *unknown_followups]
                forced_chats = [*forced_followups, *generation_retries, *unanswered_inbounds]
                reader.force_chat_ids = {str(item["chat_id"]) for item in forced_chats}
                reader.force_chat_listing_ids = {
                    str(item["chat_id"]): str(item["listing_id"])
                    for item in forced_chats
                }
                # Telegram commands and acknowledgements must keep working even
                # when no Avito conversation currently matches an enabled route.
                try:
                    await with_telegram(reader.read_chats())
                except (HumanRequired, ReconRequired, PlaywrightError, TimeoutError) as exc:
                    bot_status["browser_ok"] = False
                    reason = str(exc) if isinstance(exc, (HumanRequired, ReconRequired)) else ""
                    LOGGER.warning(
                        "autonomous_scan_retry error_type=%s reason=%s",
                        type(exc).__name__, reason,
                    )
                    send_pending_telegram_notifications(store, status=bot_status)
                    await with_telegram(recover_browser())
                    await telegram_aware_sleep(args.interval)
                    continue
                bot_status.update(browser_ok=True, last_pass=datetime.now(UTC).strftime("%H:%M UTC"))
                send_pending_telegram_notifications(store, status=bot_status)
                LOGGER.info(
                    "autonomous_pass chats=%d replies=%d followups=%d manual_review=%d skipped=%d errors=%d dialogs_opened=%d unread_signals=%d changed_signals=%d unchanged_rows_skipped=%d",
                    counts["chats_seen"], counts["replies_sent"],
                    counts["followups_sent"], counts["manual_review"],
                    counts["skipped"], counts["errors"],
                    reader.last_scan_stats.get("dialogs_attempted", 0),
                    reader.last_scan_stats.get("unread_signals", 0),
                    reader.last_scan_stats.get("changed_signals", 0),
                    reader.last_scan_stats.get("unchanged_rows_skipped", 0),
                )
                print(json.dumps(counts, ensure_ascii=False), flush=True)
                try:
                    # Keep Telegram responsive during browser reads, recovery and
                    # the observer wait without rescanning the inbox.
                    wake_reason = await with_telegram(reader.wait_for_inbox_change(args.interval))
                except (HumanRequired, ReconRequired, PlaywrightError, TimeoutError) as exc:
                    bot_status["browser_ok"] = False
                    LOGGER.warning("inbox_observer_retry error_type=%s", type(exc).__name__)
                    await telegram_aware_sleep(args.interval)
                    continue
                LOGGER.info(
                    "inbox_watch wake=%s top_rows=%d timeout_fallback_seconds=%d",
                    wake_reason, reader.watch_top_rows, args.interval,
                )
        if args.action == "listing-routes":
            print(json.dumps(store.channel_listing_routes(unresolved_only=not args.all), ensure_ascii=False))
            return
        if args.action == "route-scan":
            from .dialog_routing import DialogListingTitleReader, scan_dialog_listing_routes
            from .listing_config import load_listings

            cdp_url = args.cdp or os.environ.get("AVITO_CDP_URL")
            if not cdp_url:
                raise ValueError("Set AVITO_CDP_URL or pass --cdp")
            if not args.expected_account_name:
                raise ValueError("Set AVITO_EXPECTED_ACCOUNT_NAME before live dialog routing")
            verify_configured_chrome_profile(
                os.environ.get("AVITO_CHROME_USER_DATA_DIR"),
                os.environ.get("AVITO_CHROME_PROFILE_DIRECTORY"),
                cdp_url,
            )
            listings = load_listings(args.listing_config)
            rows = await ConversationListReader(
                cdp_url, expected_account_name=args.expected_account_name
            ).read_rows()
            title_reader = DialogListingTitleReader(
                cdp_url, args.expected_account_name,
                os.environ.get("AVITO_CHROME_USER_DATA_DIR"),
                os.environ.get("AVITO_CHROME_PROFILE_DIRECTORY", "Default"),
            )
            result = await scan_dialog_listing_routes(
                store=store, rows=rows, listings=listings, title_reader=title_reader,
                limit=args.limit, max_age_days=args.max_age_days,
                recheck_all=args.recheck_all,
            )
            print(json.dumps(result, ensure_ascii=False))
            return
        if args.action == "followups-due":
            from .listing_config import load_listings

            result = store.due_followup_candidates(now=datetime.now(UTC), listings=load_listings(args.config))
            print(json.dumps(result, ensure_ascii=False))
            return
        if args.action == "socket-diagnostics":
            from .socket_diagnostics import observe_sockets

            cdp_url = args.cdp or os.environ.get("AVITO_CDP_URL")
            if not cdp_url:
                raise ValueError("Set AVITO_CDP_URL or pass --cdp")
            verify_configured_chrome_profile(
                os.environ.get("AVITO_CHROME_USER_DATA_DIR"),
                os.environ.get("AVITO_CHROME_PROFILE_DIRECTORY"), cdp_url,
            )
            result = await observe_sockets(cdp_url, args.expected_account_name or "",
                                           Path(args.db).absolute().parent / "socket-diagnostics",
                                           args.duration, args.retention_hours)
            print(json.dumps(result, ensure_ascii=False))
            return
        if args.action in ("inspect-send-ui", "send-test"):
            from .guards import HumanRequired
            from .sender import inspect_send_ui, send_one_test_message

            configured_test_chat = os.environ.get("AVITO_TEST_CHAT_ID", "")
            if not configured_test_chat or configured_test_chat != args.chat_id:
                raise HumanRequired(
                    "Set AVITO_TEST_CHAT_ID to this exact owner-verified test conversation before using the test sender."
                )
            cdp_url = args.cdp or os.environ.get("AVITO_CDP_URL")
            if not cdp_url:
                raise HumanRequired("Set AVITO_CDP_URL in the private environment.")
            if args.action == "inspect-send-ui":
                result = await inspect_send_ui(
                    cdp_url, args.chat_id, args.expected_account_name or "",
                    os.environ.get("AVITO_CHROME_USER_DATA_DIR"),
                    os.environ.get("AVITO_CHROME_PROFILE_DIRECTORY", "Default"),
                )
                print(json.dumps(result, ensure_ascii=False))
                return
            if not sys.stdin.isatty():
                raise HumanRequired("send-test requires an interactive terminal; piped input is not accepted.")
            body = input("Enter the exact test message to send: ")
            print("Review the exact text above in this terminal. This will send once to the allowlisted test chat.")
            confirmation = input(f"Type SEND {args.chat_id} to confirm: ")
            result = await send_one_test_message(
                store=store,
                cdp_url=cdp_url,
                chat_id=args.chat_id,
                allowlisted_chat_id=configured_test_chat,
                expected_account_name=args.expected_account_name or "",
                user_data_dir=os.environ.get("AVITO_CHROME_USER_DATA_DIR"),
                profile_directory=os.environ.get("AVITO_CHROME_PROFILE_DIRECTORY", "Default"),
                body=body,
                confirmation=confirmation,
            )
            print(json.dumps(result, ensure_ascii=False))
            return
        if args.action == "followups":
            print(json.dumps(store.followup_plans(), ensure_ascii=False))
            return
        if args.action == "followup-draft":
            result = store.followup_draft(args.chat_id, args.outbound_message_id)
            if result is None:
                raise ValueError("Active follow-up draft not found")
            print(json.dumps(result, ensure_ascii=False))
            return
        if args.action in ("list-bootstrap", "list-once", "list-watch"):
            cdp_url = args.cdp or os.environ.get("AVITO_CDP_URL")
            if not cdp_url:
                raise ValueError("Set AVITO_CDP_URL or pass --cdp")
            if args.action == "list-watch" and args.interval < 60:
                raise ValueError("Watch interval must be >=60 seconds")
            if args.action == "list-watch" and args.route_dialogs and not args.expected_account_name:
                raise ValueError("Set AVITO_EXPECTED_ACCOUNT_NAME before opening dialog rows")
            if args.action == "list-watch" and not 1 <= args.route_limit <= 100:
                raise ValueError("Routing limit must be between 1 and 100")
            reader = ConversationListReader(cdp_url, expected_account_name=args.expected_account_name)
            route_title_reader = None
            listings = None
            if args.action == "list-watch" and args.route_dialogs:
                from .dialog_routing import DialogListingTitleReader
                from .listing_config import load_listings

                listings = load_listings(args.listing_config)
                route_title_reader = DialogListingTitleReader(
                    cdp_url, args.expected_account_name or "",
                    os.environ.get("AVITO_CHROME_USER_DATA_DIR"),
                    os.environ.get("AVITO_CHROME_PROFILE_DIRECTORY", "Default"),
                )
            cadence = None
            if args.action == "list-watch" and args.adaptive:
                from .cadence import AdaptiveListCadence
                cadence = AdaptiveListCadence()
            socket_task = None
            if args.action == "list-watch" and not args.no_socket_diagnostics:
                socket_task = asyncio.create_task(
                    _socket_diagnostics_loop(cdp_url, args.expected_account_name or "",
                                             Path(args.db).absolute().parent / "socket-diagnostics"),
                    name="avito-socket-diagnostics",
                )
            try:
                while True:
                    scan_started = time.monotonic()
                    verify_configured_chrome_profile(
                        os.environ.get("AVITO_CHROME_USER_DATA_DIR"),
                        os.environ.get("AVITO_CHROME_PROFILE_DIRECTORY"),
                        cdp_url,
                    )
                    rows = await reader.read_rows()
                    result = store.observe_channels(rows, bootstrap=args.action == "list-bootstrap")
                    result["unread_candidates"] = sum(row.incoming_unread for row in rows)
                    if route_title_reader is not None:
                        from .dialog_routing import scan_dialog_listing_routes

                        result["listing_routes"] = await scan_dialog_listing_routes(
                            store=store, rows=rows, listings=listings,
                            title_reader=route_title_reader, limit=args.route_limit,
                        )
                    LOGGER.info(
                        "channel_list_scan visible_rows=%d newly_observed_channels=%d "
                        "unread_activity_signals=%d unread_candidates=%d scope=visible_rows_only",
                        result["visible_rows"], result["newly_observed_channels"],
                        result["unread_activity_signals"], result["unread_candidates"],
                    )
                    print(json.dumps(result, ensure_ascii=False), flush=True)
                    if args.action != "list-watch":
                        return
                    delay = cadence.next_delay(new_signal=result["unread_activity_signals"] > 0) if cadence else args.interval
                    wait = max(1.0, delay - (time.monotonic() - scan_started))
                    LOGGER.info("next_list_scan_in_seconds=%.1f cycle_seconds=%d mode=%s", wait, delay, "adaptive" if cadence else "fixed")
                    await asyncio.sleep(wait)
            finally:
                if socket_task is not None:
                    socket_task.cancel()
                    try:
                        await socket_task
                    except asyncio.CancelledError:
                        pass
        if args.action == "telegram-dry-run":
            from .notifications import telegram_dry_run

            summary = telegram_dry_run(store.tasks())
            LOGGER.info(
                "telegram_preview pending_review_tasks=%d sent=0",
                summary["pending_review_tasks"],
            )
            print(json.dumps(summary, ensure_ascii=False))
            return
        if args.action == "tasks":
            # Prints identifiers only; never dump private message text.
            print(json.dumps(store.tasks(), ensure_ascii=False))
            return
        if args.fixture and args.cdp:
            raise ValueError("Choose exactly one source: --fixture or --cdp")
        cdp_url = None if args.fixture else args.cdp or os.environ.get("AVITO_CDP_URL")
        if not args.fixture and not cdp_url:
            raise ValueError("Set AVITO_CDP_URL or pass --cdp for live inspection")
        listing_config_path = Path(args.listing_config)
        if listing_config_path.exists():
            from .listing_config import load_listings

            listings = load_listings(listing_config_path)
        else:
            listings = {}
        reader = (
            FixtureReader(args.fixture)
            if args.fixture
            else CDPReader(
                cdp_url,
                expected_account_name=args.expected_account_name,
                listings=listings,
            )
        )
        if cdp_url:
            session = await ensure_messenger_open(
                cdp_url,
                os.environ.get("AVITO_CHROME_USER_DATA_DIR"),
                os.environ.get("AVITO_CHROME_PROFILE_DIRECTORY", "Default"),
                args.expected_account_name,
            )
            LOGGER.info(
                "browser_session status=%s launched_chrome=%s avito_tabs=%d",
                session["status"],
                session["launched_chrome"],
                session["avito_tabs"],
            )
        if args.action == "watch" and args.interval < 60:
            raise ValueError("Watch interval must be >=60 seconds")
        while True:
            result = await run_once(
                reader,
                store,
                bootstrap=args.action == "bootstrap",
                listings=listings,
            )
            LOGGER.info(
                "worker_pass action=%s chats=%d new_messages=%d review_tasks=%d followup_plans_created=%d",
                args.action,
                result["chats"],
                result["new_messages"],
                result["review_tasks"],
                result["followup_plans_created"],
            )
            print(json.dumps(result, ensure_ascii=False), flush=True)
            if args.action != "watch":
                return
            await asyncio.sleep(args.interval)
    finally:
        store.close()


async def _socket_diagnostics_loop(cdp_url: str, expected_account_name: str,
                                  directory: Path) -> None:
    """Keep passive, metadata-only socket observation running alongside list-watch."""
    from .socket_diagnostics import observe_sockets

    while True:
        try:
            result = await observe_sockets(cdp_url, expected_account_name, directory,
                                           duration=300, retention_hours=24)
            counts = result["counts"]
            LOGGER.info(
                "socket_diagnostics status=ok received=%d sent=%d created=%d closed=%d "
                "dropped=%d log=%s wakeups_enabled=false",
                counts["received"], counts["sent"], counts["created"], counts["closed"],
                result["dropped_records"], result["log_file"],
            )
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            # Exception details may contain endpoint or page data; log only the type.
            LOGGER.warning("socket_diagnostics status=unavailable error_type=%s retry_seconds=30",
                           type(exc).__name__)
            await asyncio.sleep(30)


def main() -> None:
    args = parser().parse_args()
    logging.basicConfig(
        level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s"
    )
    # Keep a private, bounded log beside the private worker database. Journald
    # is still used by systemd; the file preserves diagnostics when its journal
    # is rotated or unavailable. Never create logs in a shared directory.
    log_path = Path(args.db).expanduser().resolve().with_name("worker.log")
    try:
        parent_mode = stat.S_IMODE(log_path.parent.stat().st_mode)
        if parent_mode & 0o077:
            raise PermissionError("worker log directory is not private")
        flags = os.O_WRONLY | os.O_CREAT | os.O_APPEND
        if hasattr(os, "O_NOFOLLOW"):
            flags |= os.O_NOFOLLOW
        fd = os.open(log_path, flags, 0o600)
        try:
            file_stat = os.fstat(fd)
            if not stat.S_ISREG(file_stat.st_mode):
                raise PermissionError("worker log must be a regular file")
            os.fchmod(fd, 0o600)
        finally:
            os.close(fd)
        file_handler = RotatingFileHandler(
            log_path, maxBytes=5 * 1024 * 1024, backupCount=3, encoding="utf-8"
        )
        file_handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
        logging.getLogger().addHandler(file_handler)
        LOGGER.info("worker_file_log path=%s max_bytes=%d backups=%d",
                    log_path, 5 * 1024 * 1024, 3)
    except (OSError, PermissionError) as exc:
        LOGGER.warning("worker_file_log unavailable error_type=%s", type(exc).__name__)
    try:
        asyncio.run(execute(args))
    except KeyboardInterrupt:
        print("avito-worker: stopped", file=sys.stderr)
    except (RuntimeError, ValueError, OSError) as exc:
        # Keep errors concise; never print stack traces with browser/session data.
        print(f"avito-worker: {exc}", file=sys.stderr)
        raise SystemExit(2) from None


if __name__ == "__main__":
    main()
