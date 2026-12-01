"""Run a single bounded ingestion pass. Browser control is isolated in adapters."""

from .adapters import ChatReader
from .store import Store


async def run_once(
    reader: ChatReader,
    store: Store,
    *,
    bootstrap: bool = False,
    listings: dict | None = None,
) -> dict[str, int]:
    snapshots = await reader.read_chats()
    # Do not silently interpret an empty list as normal until the live adapter
    # explicitly verifies that the page loaded and the inbox really is empty.
    result = store.ingest(snapshots, bootstrap=bootstrap)
    if not bootstrap:
        from .notifications import send_pending_telegram_notifications

        send_pending_telegram_notifications(store)
    result["followup_plans_created"] = (
        0
        if bootstrap or not listings
        else store.plan_observed_followups(snapshots, listings)
    )
    return result
