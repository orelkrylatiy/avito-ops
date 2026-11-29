"""Strict, local listing routing; no title-based fallback."""
from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError


@dataclass(frozen=True)
class Listing:
    id: str
    name: str
    language: str
    humanizer_profile: str
    enabled: bool
    timezone: str


def load_listings(path: str | Path) -> dict[str, Listing]:
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    if not isinstance(data, dict) or data.get("schema_version") != 1 or not isinstance(data.get("listings"), list):
        raise ValueError("invalid listing configuration schema")
    result = {}
    for item in data["listings"]:
        if not isinstance(item, dict):
            raise ValueError("invalid listing")
        fields = ("id", "name", "language", "humanizer_profile", "timezone")
        if any(not isinstance(item.get(k), str) or not item[k].strip() for k in fields) or type(item.get("enabled")) is not bool:
            raise ValueError("invalid listing fields")
        try:
            ZoneInfo(item["timezone"])
        except (ZoneInfoNotFoundError, ValueError) as exc:
            raise ValueError("invalid listing timezone") from exc
        listing = Listing(**{k: item[k] for k in (*fields, "enabled")})
        if listing.id in result:
            raise ValueError("duplicate listing ID")
        result[listing.id] = listing
    return result


def route_listing(listings: dict[str, Listing], listing_id: str | None) -> Listing | None:
    listing = listings.get(listing_id) if listing_id is not None else None
    return listing if listing and listing.enabled else None
