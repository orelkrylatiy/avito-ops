"""Deterministic CLI: offline fixture run or safe CDP connectivity probe.

Live inbox parsing and sending intentionally require local reconnaissance.
"""
import argparse
import asyncio
import json
import os
import sys
from pathlib import Path

from .adapters import CDPReader, FixtureReader
from .core import run_once
from .store import Store


def parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="avito-worker")
    p.add_argument("--db", default=os.environ.get("AVITO_DB_PATH", ".avito-local/worker.sqlite3"))
    commands = p.add_subparsers(dest="action", required=True)
    for name in ("bootstrap", "once", "watch"):
        cmd = commands.add_parser(name)
        cmd.add_argument("--fixture", help="Offline normalized fixture; no real browser")
        cmd.add_argument("--cdp", help="Local Chrome CDP endpoint; currently inspection-only")
        if name == "watch":
            cmd.add_argument("--interval", type=int, default=900)
    probe = commands.add_parser("probe-cdp")
    probe.add_argument("--cdp", default="http://127.0.0.1:9222")
    commands.add_parser("tasks")
    return p


async def execute(args: argparse.Namespace) -> None:
    if args.action == "probe-cdp":
        print(json.dumps(await CDPReader(args.cdp).probe(), ensure_ascii=False))
        return
    store = Store(Path(args.db))
    try:
        if args.action == "tasks":
            # Prints identifiers only; never dump private message text.
            print(json.dumps(store.tasks(), ensure_ascii=False))
            return
        if bool(args.fixture) == bool(args.cdp):
            raise ValueError("Choose exactly one source: --fixture or --cdp")
        reader = FixtureReader(args.fixture) if args.fixture else CDPReader(args.cdp)
        if args.action == "watch" and args.interval < 60:
            raise ValueError("Watch interval must be >=60 seconds")
        while True:
            result = await run_once(reader, store, bootstrap=args.action == "bootstrap")
            print(json.dumps(result, ensure_ascii=False), flush=True)
            if args.action != "watch":
                return
            await asyncio.sleep(args.interval)
    finally:
        store.close()


def main() -> None:
    try:
        asyncio.run(execute(parser().parse_args()))
    except (RuntimeError, ValueError, OSError) as exc:
        # Keep errors concise; never print stack traces with browser/session data.
        print(f"avito-worker: {exc}", file=sys.stderr)
        raise SystemExit(2) from None


if __name__ == "__main__":
    main()

