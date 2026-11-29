"""Run a single bounded ingestion pass. Browser control is isolated in adapters."""

from .adapters import ChatReader
from .store import Store


async def run_once(
    reader: ChatReader, store: Store, *, bootstrap: bool = False
) -> dict[str, int]:
    snapshots = await reader.read_chats()
    # Do not silently interpret an empty list as normal until the live adapter
    # explicitly verifies that the page loaded and the inbox really is empty.
    return store.ingest(snapshots, bootstrap=bootstrap)
