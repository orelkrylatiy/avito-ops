"""Strict, local listing routing and approved persona context."""
from __future__ import annotations

import json
import re
import unicodedata
from dataclasses import dataclass, field
from datetime import time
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
    domain: str = "tutoring"
    aliases: tuple[str, ...] = ()
    playbook_id: str = ""
    playbook: str = ""
    facts: dict = field(default_factory=dict)
    business_rules: tuple[str, ...] = ()
    voice_examples: tuple[str, ...] = ()
    follow_up_enabled: bool = False
    follow_up_delay_minutes: int = 10
    quiet_hours_enabled: bool = True
    quiet_hours_start: time = time(22)
    quiet_hours_end: time = time(9)
    quiet_hours_timezone: str = "Europe/Moscow"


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
        facts = item.get("facts", {})
        rules = item.get("business_rules", [])
        examples = item.get("voice_examples", [])
        aliases = item.get("aliases", [])
        playbook_id = item.get("playbook_id", "")
        domain = item.get("domain", "tutoring")
        automation = item.get("automation", {})
        if not isinstance(facts, dict) or not isinstance(domain, str) or not domain.strip() or not isinstance(automation, dict):
            raise ValueError("invalid persona context")
        if any(not isinstance(x, list) or any(not isinstance(s, str) or not s.strip() for s in x) for x in (rules, examples)):
            raise ValueError("invalid persona rules or examples")
        if not isinstance(aliases, list) or any(not isinstance(x, str) or not x.strip() for x in aliases):
            raise ValueError("invalid listing title aliases")
        if not isinstance(playbook_id, str) or (playbook_id and not re.fullmatch(r"[A-Za-z0-9_-]{1,80}", playbook_id)):
            raise ValueError("invalid playbook ID")
        playbook = ""
        if playbook_id:
            path = Path(__file__).resolve().parents[2] / "docs" / "playbooks" / f"{playbook_id}.md"
            try:
                playbook = path.read_text(encoding="utf-8")
            except OSError as exc:
                raise ValueError("configured playbook was not found") from exc
        follow = automation.get("follow_up", {})
        if not isinstance(follow, dict) or type(follow.get("enabled", False)) is not bool or type(follow.get("delay_minutes", 10)) is not int or follow.get("delay_minutes", 10) < 0:
            raise ValueError("invalid follow-up settings")
        if type(follow.get("max_attempts", 1)) is not int or follow.get("max_attempts", 1) != 1:
            raise ValueError("only one follow-up attempt is currently supported")
        quiet = follow.get("quiet_hours", {})
        if not isinstance(quiet, dict) or type(quiet.get("enabled", True)) is not bool:
            raise ValueError("invalid quiet hours")
        try:
            quiet_start = time.fromisoformat(quiet.get("start", "22:00"))
            quiet_end = time.fromisoformat(quiet.get("end", "09:00"))
            quiet_timezone = quiet.get("timezone", "Europe/Moscow")
            ZoneInfo(quiet_timezone)
        except (TypeError, ValueError, ZoneInfoNotFoundError) as exc:
            raise ValueError("invalid quiet hours") from exc
        if quiet_start.tzinfo or quiet_end.tzinfo or quiet_start == quiet_end:
            raise ValueError("invalid quiet hours")
        listing = Listing(**{k: item[k] for k in (*fields, "enabled")}, domain=domain,
                          aliases=tuple(aliases),
                          playbook_id=playbook_id, playbook=playbook,
                          facts=facts, business_rules=tuple(rules), voice_examples=tuple(examples),
                          follow_up_enabled=follow.get("enabled", False), follow_up_delay_minutes=follow.get("delay_minutes", 10),
                          quiet_hours_enabled=quiet.get("enabled", True), quiet_hours_start=quiet_start,
                          quiet_hours_end=quiet_end, quiet_hours_timezone=quiet_timezone)
        if listing.id in result:
            raise ValueError("duplicate listing ID")
        result[listing.id] = listing
    return result


def route_listing(listings: dict[str, Listing], listing_id: str | None) -> Listing | None:
    listing = listings.get(listing_id) if listing_id is not None else None
    return listing if listing and listing.enabled else None


def normalize_listing_title(title: str | None) -> str:
    """Normalize display titles for conservative, exact alias matching."""
    if not isinstance(title, str):
        return ""
    value = unicodedata.normalize("NFKC", title).casefold().replace("ё", "е")
    return " ".join(re.findall(r"\w+", value, flags=re.UNICODE))


def matching_listings_for_title(listings: dict[str, Listing], title: str | None) -> list[Listing]:
    """Return exact normalized title matches, including disabled listings."""
    normalized = normalize_listing_title(title)
    if not normalized:
        return []
    matches = []
    for listing in listings.values():
        names = (listing.name, *listing.aliases)
        if any(normalize_listing_title(name) == normalized for name in names):
            matches.append(listing)
    return matches


def match_listing_title(listings: dict[str, Listing], title: str | None) -> Listing | None:
    """Return one unique title match, including disabled listings."""
    matches = matching_listings_for_title(listings, title)
    return matches[0] if len(matches) == 1 else None


def route_listing_by_title(listings: dict[str, Listing], title: str | None) -> Listing | None:
    """Route only a unique title match whose listing is enabled."""
    listing = match_listing_title(listings, title)
    return listing if listing and listing.enabled else None
