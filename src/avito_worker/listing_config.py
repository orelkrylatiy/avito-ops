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
class Offer:
    """Explicit, approved commercial facts for one listing."""

    price_rub: int | None = None
    price_unit: str | None = None
    price_policy: str = "on_request"
    counteroffer_price_rub: int | None = None
    trial_available: bool | None = None
    trial_free: bool | None = None
    trial_duration_minutes: int | None = None
    platform: str | None = None
    contact_policy: str = "none"
    contact_channel: str | None = None
    contact_handle: str | None = None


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
    offer: Offer = field(default_factory=Offer)
    voice_description: str = ""
    voice_prefer: tuple[str, ...] = ()
    voice_avoid: tuple[str, ...] = ()


def _optional_text(value, field_name: str) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"invalid {field_name}")
    return value.strip()


def _optional_positive_int(value, field_name: str) -> int | None:
    if value is None:
        return None
    if type(value) is not int or value <= 0:
        raise ValueError(f"invalid {field_name}")
    return value


def _parse_offer(raw, facts: dict) -> Offer:
    if not isinstance(raw, dict):
        raise ValueError("invalid offer")
    allowed = {
        "price_rub", "price_unit", "price_policy", "counteroffer_price_rub",
        "trial", "platform", "contact",
    }
    if set(raw) - allowed:
        raise ValueError("unknown offer fields")
    price = _optional_positive_int(raw.get("price_rub"), "offer price")
    unit = _optional_text(raw.get("price_unit"), "offer price unit")
    policy = raw.get("price_policy", "on_request")
    if not isinstance(policy, str) or policy not in {"on_request", "after_qualification", "always"}:
        raise ValueError("invalid offer price policy")
    counteroffer = _optional_positive_int(
        raw.get("counteroffer_price_rub"), "counteroffer price"
    )
    known_price = price
    if known_price is None and type(facts.get("price_rub")) is int:
        known_price = facts["price_rub"]
    if counteroffer is not None and (
        known_price is None or counteroffer >= known_price
    ):
        raise ValueError("counteroffer must be lower than a configured price")

    trial = raw.get("trial", {})
    if not isinstance(trial, dict) or set(trial) - {"available", "free", "duration_minutes"}:
        raise ValueError("invalid trial offer")
    trial_available = trial.get("available")
    trial_free = trial.get("free")
    if trial_available is not None and type(trial_available) is not bool:
        raise ValueError("invalid trial availability")
    if trial_free is not None and type(trial_free) is not bool:
        raise ValueError("invalid trial price")
    if trial_free is True and trial_available is not True:
        raise ValueError("a free trial must be explicitly available")
    trial_duration = _optional_positive_int(
        trial.get("duration_minutes"), "trial duration"
    )

    platform = _optional_text(raw.get("platform"), "offer platform")
    contact = raw.get("contact", {})
    if not isinstance(contact, dict) or set(contact) - {"policy", "channel", "handle"}:
        raise ValueError("invalid contact policy")
    contact_policy = contact.get("policy", "none")
    if not isinstance(contact_policy, str) or contact_policy not in {"none", "ask_client", "share_configured"}:
        raise ValueError("invalid contact policy")
    contact_channel = _optional_text(contact.get("channel"), "contact channel")
    contact_handle = _optional_text(contact.get("handle"), "contact handle")
    if contact_policy == "ask_client" and not contact_channel:
        raise ValueError("ask_client contact policy requires a channel")
    if contact_policy == "share_configured" and not (contact_channel and contact_handle):
        raise ValueError("share_configured contact policy requires channel and handle")
    if contact_policy != "share_configured" and contact_handle:
        raise ValueError("contact handle requires share_configured policy")

    return Offer(
        price_rub=price,
        price_unit=unit,
        price_policy=policy,
        counteroffer_price_rub=counteroffer,
        trial_available=trial_available,
        trial_free=trial_free,
        trial_duration_minutes=trial_duration,
        platform=platform,
        contact_policy=contact_policy,
        contact_channel=contact_channel,
        contact_handle=contact_handle,
    )


def _parse_voice(raw) -> tuple[str, tuple[str, ...], tuple[str, ...]]:
    if not isinstance(raw, dict) or set(raw) - {"description", "prefer", "avoid"}:
        raise ValueError("invalid voice profile")
    description = raw.get("description", "")
    if not isinstance(description, str):
        raise ValueError("invalid voice description")
    prefer = raw.get("prefer", [])
    avoid = raw.get("avoid", [])
    if any(
        not isinstance(items, list)
        or any(not isinstance(item, str) or not item.strip() for item in items)
        for items in (prefer, avoid)
    ):
        raise ValueError("invalid voice preferences")
    return description.strip(), tuple(x.strip() for x in prefer), tuple(x.strip() for x in avoid)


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
        offer = _parse_offer(item.get("offer", {}), facts) if isinstance(facts, dict) else None
        voice_description, voice_prefer, voice_avoid = _parse_voice(item.get("voice", {}))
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
                          offer=offer, voice_description=voice_description,
                          voice_prefer=voice_prefer, voice_avoid=voice_avoid,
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
