"""Browser transport boundary; no Dev API, undocumented request replay or stealth."""
import json
from pathlib import Path
from typing import Protocol

from .models import Chat, Message
from .guards import ReconRequired, cdp_endpoint


class ChatReader(Protocol):
    async def read_chats(self) -> list[Chat]: ...


class FixtureReader:
    """Offline-only adapter to develop the pipeline without a real Avito account."""

    def __init__(self, path: str | Path):
        self.path = Path(path)

    async def read_chats(self) -> list[Chat]:
        payload = json.loads(self.path.read_text(encoding="utf-8"))
        if set(payload) != {"chats"} or not isinstance(payload["chats"], list):
            raise ValueError("Fixture expects only a chats array")
        result = []
        for raw in payload["chats"]:
            items = tuple(
                Message(
                    message_id=str(m["id"]),
                    direction=m["direction"],
                    text=m["text"],
                    at=str(m.get("at", "")),
                ) for m in raw["messages"]
            )
            result.append(Chat(
                chat_id=str(raw["id"]),
                title=str(raw.get("title", "")),
                listing_id=str(raw.get("listing_id", "")),
                messages=items,
            ))
        return result


class CDPReader:
    """Probe live Chrome only. DOM and WebSocket mapping must be done locally."""

    def __init__(self, url: str):
        self.url = cdp_endpoint(url)

    async def probe(self) -> dict[str, object]:
        try:
            from playwright.async_api import async_playwright
        except ImportError as exc:
            raise RuntimeError("Install optional browser dependency: pip install -e '.[browser]'") from exc
        async with async_playwright() as pw:
            browser = await pw.chromium.connect_over_cdp(self.url, timeout=10000)
            try:
                pages = [p for c in browser.contexts for p in c.pages]
                # Never dump page content, cookies, headers, or private messages.
                from urllib.parse import urlparse
                count = sum(urlparse(p.url).hostname in ("avito.ru", "www.avito.ru") for p in pages)
                return {"cdp_reachable": True, "avito_tabs": count}
            finally:
                await browser.close()

    async def read_chats(self) -> list[Chat]:
        raise ReconRequired(
            "Live chat selectors/identity/direction are NOT verified. Follow docs/recon-playbook.md; do not treat empty data as success."
        )

