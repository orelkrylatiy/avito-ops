"""Load private listing routes and external persona profiles."""
from __future__ import annotations

import json
import os
import re
import unicodedata
from dataclasses import dataclass, field, replace
from datetime import time
from pathlib import Path
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError


@dataclass(frozen=True)
class Offer:
    """Explicit, approved commercial facts for one persona."""

    price_rub: int | None = None
    price_unit: str | None = None
    price_policy: str = "on_request"
    counteroffer_price_rub: int | None = None
    pair_price_rub: int | None = None
    pair_price_unit: str | None = None
    trial_available: bool | None = None
    trial_free: bool | None = None
    trial_format: str | None = None
    trial_duration_minutes: int | None = None
    platform: str | None = None
    contact_policy: str = "none"
    contact_channel: str | None = None
    contact_handle: str | None = None
    share_on_request_channel: str | None = None
    share_on_request_handle: str | None = None


@dataclass(frozen=True)
class TrialSchedule:
    """Owner-approved local-time windows and preferred trial start times."""

    timezone: str
    weekdays_start: time
    weekdays_end: time
    weekends_start: time
    weekends_end: time
    weekdays_proposals: tuple[time, ...]
    weekends_proposals: tuple[time, ...]


@dataclass(frozen=True)
class Listing:
    """Resolved listing route combined with its external persona profile."""

    id: str
    name: str
    language: str
    humanizer_profile: str
    enabled: bool
    timezone: str
    domain: str = "tutoring"
    aliases: tuple[str, ...] = ()
    playbook: str = ""
    facts: dict = field(default_factory=dict)
    business_rules: tuple[str, ...] = ()
    voice_examples: tuple[str, ...] = ()
    pair_price_followup_template: str | None = None
    trial_invitation_template: str | None = None
    follow_up_enabled: bool = False
    follow_up_delay_minutes: int = 1440
    follow_up_max_attempts: int = 1
    quiet_hours_enabled: bool = True
    quiet_hours_start: time = time(22)
    quiet_hours_end: time = time(9)
    quiet_hours_timezone: str = "Europe/Moscow"
    offer: Offer = field(default_factory=Offer)
    voice_description: str = ""
    voice_prefer: tuple[str, ...] = ()
    voice_avoid: tuple[str, ...] = ()
    persona_id: str = ""
    persona_instructions: str = ""
    chat_created_welcome: str | None = None
    next_day_availability: str | None = None
    trial_schedule: TrialSchedule | None = None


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


def _string_list(value, field_name: str) -> tuple[str, ...]:
    if not isinstance(value, list) or any(
        not isinstance(item, str) or not item.strip() for item in value
    ):
        raise ValueError(f"invalid {field_name}")
    return tuple(item.strip() for item in value)


def _parse_offer(raw, facts: dict) -> Offer:
    if not isinstance(raw, dict):
        raise ValueError("invalid offer")
    allowed = {
        "price_rub", "price_unit", "price_policy", "counteroffer_price_rub",
        "pair_price_rub", "pair_price_unit",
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
    pair_price = _optional_positive_int(raw.get("pair_price_rub"), "pair price")
    pair_unit = _optional_text(raw.get("pair_price_unit"), "pair price unit")
    known_price = price
    if known_price is None and type(facts.get("price_rub")) is int:
        known_price = facts["price_rub"]
    if counteroffer is not None and (
        known_price is None or counteroffer >= known_price
    ):
        raise ValueError("counteroffer must be lower than a configured price")
    if (pair_price is None) != (pair_unit is None):
        raise ValueError("pair price and unit must be configured together")
    if pair_price is not None and (
        known_price is None or pair_price >= known_price
    ):
        raise ValueError("pair price must be lower than a configured individual price")

    trial = raw.get("trial", {})
    if not isinstance(trial, dict) or set(trial) - {"available", "free", "format", "duration_minutes"}:
        raise ValueError("invalid trial offer")
    trial_available = trial.get("available")
    trial_free = trial.get("free")
    if trial_available is not None and type(trial_available) is not bool:
        raise ValueError("invalid trial availability")
    if trial_free is not None and type(trial_free) is not bool:
        raise ValueError("invalid trial price")
    if trial_free is True and trial_available is not True:
        raise ValueError("a free trial must be explicitly available")
    trial_format = trial.get("format")
    if trial_format is not None and (
        not isinstance(trial_format, str)
        or trial_format not in {"individual", "pair", "group"}
    ):
        raise ValueError("invalid trial format")
    trial_duration = _optional_positive_int(
        trial.get("duration_minutes"), "trial duration"
    )

    platform = _optional_text(raw.get("platform"), "offer platform")
    contact = raw.get("contact", {})
    if not isinstance(contact, dict) or set(contact) - {"policy", "channel", "handle", "share_on_request"}:
        raise ValueError("invalid contact policy")
    contact_policy = contact.get("policy", "none")
    if not isinstance(contact_policy, str) or contact_policy not in {"none", "ask_client", "share_configured"}:
        raise ValueError("invalid contact policy")
    contact_channel = _optional_text(contact.get("channel"), "contact channel")
    contact_handle = _optional_text(contact.get("handle"), "contact handle")
    share = contact.get("share_on_request", {})
    if not isinstance(share, dict) or set(share) - {"channel", "handle"}:
        raise ValueError("invalid share-on-request contact")
    share_channel = _optional_text(share.get("channel"), "share-on-request channel")
    share_handle = _optional_text(share.get("handle"), "share-on-request handle")
    if bool(share_channel) != bool(share_handle):
        raise ValueError("share-on-request contact requires both channel and handle")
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
        pair_price_rub=pair_price,
        pair_price_unit=pair_unit,
        trial_available=trial_available,
        trial_free=trial_free,
        trial_format=trial_format,
        trial_duration_minutes=trial_duration,
        platform=platform,
        contact_policy=contact_policy,
        contact_channel=contact_channel,
        contact_handle=contact_handle,
        share_on_request_channel=share_channel,
        share_on_request_handle=share_handle,
    )


def _parse_voice(raw) -> tuple[str, tuple[str, ...], tuple[str, ...]]:
    if not isinstance(raw, dict) or set(raw) - {"description", "prefer", "avoid"}:
        raise ValueError("invalid voice profile")
    description = raw.get("description", "")
    if not isinstance(description, str):
        raise ValueError("invalid voice description")
    prefer = _string_list(raw.get("prefer", []), "voice preferences")
    avoid = _string_list(raw.get("avoid", []), "voice preferences")
    return description.strip(), prefer, avoid


def _parse_automation(raw) -> tuple[bool, int, int, bool, time, time, str]:
    if not isinstance(raw, dict) or set(raw) - {"follow_up"}:
        raise ValueError("invalid automation settings")
    follow = raw.get("follow_up", {})
    if not isinstance(follow, dict) or set(follow) - {
        "enabled", "delay_minutes", "max_attempts", "quiet_hours"
    }:
        raise ValueError("invalid follow-up settings")
    enabled = follow.get("enabled", False)
    delay = follow.get("delay_minutes", 1440)
    if type(enabled) is not bool or type(delay) is not int or delay < 0:
        raise ValueError("invalid follow-up settings")
    max_attempts = follow.get("max_attempts", 5)
    if type(max_attempts) is not int or not 1 <= max_attempts <= 5:
        raise ValueError("follow-up max_attempts must be between 1 and 5")
    quiet = follow.get("quiet_hours", {})
    if not isinstance(quiet, dict) or set(quiet) - {"enabled", "start", "end", "timezone"}:
        raise ValueError("invalid quiet hours")
    quiet_enabled = quiet.get("enabled", True)
    if type(quiet_enabled) is not bool:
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
    return enabled, delay, max_attempts, quiet_enabled, quiet_start, quiet_end, quiet_timezone


def _load_shared_playbook(path: str | Path | None) -> str:
    configured = path or os.environ.get(
        "AVITO_SALES_PLAYBOOK_PATH", ".avito-local/sales-playbook.md"
    )
    playbook_path = Path(configured)
    try:
        return playbook_path.read_text(encoding="utf-8").strip()
    except FileNotFoundError:
        return ""


def _parse_persona(raw: dict, expected_id: str, *, timezone: str,
                   route: dict, shared_playbook: str) -> Listing:
    allowed = {
        "schema_version", "id", "language", "humanizer_profile", "domain",
        "facts", "offer", "business_rules", "persona_instructions", "voice",
        "voice_examples", "automation", "pair_price_followup_template",
        "trial_invitation_template",
        "chat_created_welcome",
        "next_day_availability",
        "trial_schedule",
    }
    if (
        not isinstance(raw, dict)
        or raw.get("schema_version") != 1
        or set(raw) - allowed
        or raw.get("id") != expected_id
    ):
        raise ValueError(f"invalid persona profile: {expected_id}")
    for key in ("language", "humanizer_profile"):
        if not isinstance(raw.get(key), str) or not raw[key].strip():
            raise ValueError(f"invalid persona {key}: {expected_id}")
    domain = raw.get("domain", "tutoring")
    facts = raw.get("facts", {})
    if not isinstance(domain, str) or not domain.strip() or not isinstance(facts, dict):
        raise ValueError(f"invalid persona facts: {expected_id}")
    rules = _string_list(raw.get("business_rules", []), "persona business_rules")
    examples = _string_list(raw.get("voice_examples", []), "persona voice_examples")
    instructions = raw.get("persona_instructions", "")
    if not isinstance(instructions, str):
        raise ValueError(f"invalid persona instructions: {expected_id}")
    pair_template = raw.get("pair_price_followup_template")
    if pair_template is not None and (
        not isinstance(pair_template, str)
        or not pair_template.strip()
        or set(re.findall(r"\{([^{}]+)\}", pair_template))
        - {"pair_price_rub", "pair_price_unit", "trial_slot"}
    ):
        raise ValueError(f"invalid pair price follow-up template: {expected_id}")
    if pair_template is not None and (
        re.search(r"\{pair_price_rub\}", pair_template) is None
        or re.search(r"\{pair_price_unit\}", pair_template) is None
    ):
        raise ValueError(f"pair price placeholders are required: {expected_id}")
    voice_description, voice_prefer, voice_avoid = _parse_voice(raw.get("voice", {}))
    offer = _parse_offer(raw.get("offer", {}), facts)
    if pair_template is not None and (
        offer.pair_price_rub is None or offer.pair_price_unit is None
    ):
        raise ValueError(f"pair price follow-up requires a configured pair offer: {expected_id}")
    trial_template = _optional_text(
        raw.get("trial_invitation_template"), "trial invitation template",
    )
    if trial_template is not None:
        placeholders = set(re.findall(r"\{([^{}]+)\}", trial_template))
        try:
            trial_template.format(
                trial_slot="завтра, 8 декабря в 16:00 по мск",
                trial_wording="бесплатное пробное занятие",
            )
        except (IndexError, KeyError, ValueError) as exc:
            raise ValueError(f"invalid trial invitation template: {expected_id}") from exc
        if placeholders != {"trial_slot", "trial_wording"}:
            raise ValueError(f"invalid trial invitation template: {expected_id}")
    chat_created_welcome = raw.get("chat_created_welcome")
    if chat_created_welcome is not None and (
        not isinstance(chat_created_welcome, str) or not chat_created_welcome.strip()
    ):
        raise ValueError(f"invalid chat-created welcome: {expected_id}")
    next_day_availability = raw.get("next_day_availability")
    if next_day_availability is not None and (
        not isinstance(next_day_availability, str)
        or not re.fullmatch(r"\d{2}:\d{2}-\d{2}:\d{2} Europe/Moscow", next_day_availability)
    ):
        raise ValueError(f"invalid next-day availability: {expected_id}")
    if next_day_availability is not None:
        try:
            start_text, end_text = next_day_availability.removesuffix(" Europe/Moscow").split("-")
            if time.fromisoformat(start_text) >= time.fromisoformat(end_text):
                raise ValueError
        except ValueError as exc:
            raise ValueError(f"invalid next-day availability: {expected_id}") from exc
    raw_schedule = raw.get("trial_schedule")
    trial_schedule = None
    if raw_schedule is not None:
        required_schedule_keys = {
            "timezone", "weekdays", "weekends", "weekdays_proposals", "weekends_proposals",
        }
        if not isinstance(raw_schedule, dict) or set(raw_schedule) != required_schedule_keys:
            raise ValueError(f"invalid trial schedule: {expected_id}")
        schedule_tz = raw_schedule["timezone"]
        if schedule_tz != "Europe/Moscow":
            raise ValueError(f"invalid trial schedule timezone: {expected_id}")
        try:
            ZoneInfo(schedule_tz)
            windows = {}
            for key in ("weekdays", "weekends"):
                value = raw_schedule[key]
                if not isinstance(value, dict) or set(value) != {"start", "end"}:
                    raise ValueError
                start, end = time.fromisoformat(value["start"]), time.fromisoformat(value["end"])
                if start.tzinfo or end.tzinfo or start >= end:
                    raise ValueError
                windows[key] = (start, end)
            proposals = {}
            for key, window_key in (("weekdays_proposals", "weekdays"),
                                    ("weekends_proposals", "weekends")):
                values = raw_schedule[key]
                if not isinstance(values, list) or not values:
                    raise ValueError
                parsed = tuple(time.fromisoformat(item) for item in values)
                start, end = windows[window_key]
                if any(item.tzinfo or not start <= item < end for item in parsed):
                    raise ValueError
                if len(set(parsed)) != len(parsed):
                    raise ValueError
                proposals[key] = parsed
            trial_schedule = TrialSchedule(
                timezone=schedule_tz,
                weekdays_start=windows["weekdays"][0], weekdays_end=windows["weekdays"][1],
                weekends_start=windows["weekends"][0], weekends_end=windows["weekends"][1],
                weekdays_proposals=proposals["weekdays_proposals"],
                weekends_proposals=proposals["weekends_proposals"],
            )
        except (TypeError, ValueError, ZoneInfoNotFoundError) as exc:
            raise ValueError(f"invalid trial schedule: {expected_id}") from exc
    follow_enabled, follow_delay, follow_max_attempts, quiet_enabled, quiet_start, quiet_end, quiet_timezone = (
        _parse_automation(raw.get("automation", {}))
    )
    return Listing(
        id=route["id"],
        name=route["name"],
        language=raw["language"].strip(),
        humanizer_profile=raw["humanizer_profile"].strip(),
        enabled=route["enabled"],
        timezone=timezone,
        domain=domain.strip(),
        aliases=tuple(route.get("aliases", [])),
        playbook=shared_playbook,
        facts=facts,
        business_rules=rules,
        voice_examples=examples,
        pair_price_followup_template=(pair_template.strip() if pair_template else None),
        trial_invitation_template=trial_template,
        follow_up_enabled=follow_enabled,
        follow_up_delay_minutes=follow_delay,
        follow_up_max_attempts=follow_max_attempts,
        quiet_hours_enabled=quiet_enabled,
        quiet_hours_start=quiet_start,
        quiet_hours_end=quiet_end,
        quiet_hours_timezone=quiet_timezone,
        offer=offer,
        voice_description=voice_description,
        voice_prefer=voice_prefer,
        voice_avoid=voice_avoid,
        persona_id=expected_id,
        persona_instructions=instructions.strip(),
        chat_created_welcome=chat_created_welcome.strip() if chat_created_welcome else None,
        next_day_availability=next_day_availability,
        trial_schedule=trial_schedule,
    )


def _load_v2(data: dict, config_path: Path, *, persona_dir: str | Path | None,
             shared_playbook: str) -> dict[str, Listing]:
    if set(data) != {"schema_version", "listings"} or not isinstance(data["listings"], list):
        raise ValueError("invalid listing routing configuration")
    configured_persona_dir = persona_dir or os.environ.get("AVITO_PERSONA_DIR")
    directory = Path(configured_persona_dir) if configured_persona_dir else config_path.parent / "personas"
    result: dict[str, Listing] = {}
    allowed_route_fields = {"id", "name", "aliases", "persona_id", "enabled", "timezone"}
    for route in data["listings"]:
        if not isinstance(route, dict) or set(route) - allowed_route_fields:
            raise ValueError("invalid listing route fields")
        required = ("id", "name", "persona_id", "timezone")
        if any(not isinstance(route.get(key), str) or not route[key].strip() for key in required):
            raise ValueError("invalid listing route")
        if type(route.get("enabled")) is not bool:
            raise ValueError("invalid listing enabled flag")
        aliases = route.get("aliases", [])
        if not isinstance(aliases, list) or any(not isinstance(x, str) or not x.strip() for x in aliases):
            raise ValueError("invalid listing title aliases")
        persona_id = route["persona_id"].strip()
        if not re.fullmatch(r"[A-Za-z0-9_-]{1,80}", persona_id):
            raise ValueError("invalid persona ID")
        try:
            ZoneInfo(route["timezone"])
        except (ZoneInfoNotFoundError, ValueError) as exc:
            raise ValueError("invalid listing timezone") from exc
        persona_path = directory / f"{persona_id}.json"
        try:
            persona = json.loads(persona_path.read_text(encoding="utf-8"))
        except OSError as exc:
            raise ValueError(f"persona profile not found: {persona_path}") from exc
        except json.JSONDecodeError as exc:
            raise ValueError(f"invalid persona JSON: {persona_path}") from exc
        listing = _parse_persona(
            persona, persona_id, timezone=route["timezone"], route=route,
            shared_playbook=shared_playbook,
        )
        if listing.id in result:
            raise ValueError("duplicate listing ID")
        result[listing.id] = listing
    return result


def _load_legacy_v1(data: dict, *, shared_playbook: str) -> dict[str, Listing]:
    """Read old private inline configs during migration; never load repo playbooks."""
    if not isinstance(data.get("listings"), list):
        raise ValueError("invalid listing configuration schema")
    result: dict[str, Listing] = {}
    for item in data["listings"]:
        if not isinstance(item, dict):
            raise ValueError("invalid listing")
        if item.get("playbook_id"):
            raise ValueError(
                "playbook_id is no longer loaded from the repository; migrate to "
                "schema_version 2 with a private persona file"
            )
        fields = ("id", "name", "language", "humanizer_profile", "timezone")
        if any(not isinstance(item.get(k), str) or not item[k].strip() for k in fields) or type(item.get("enabled")) is not bool:
            raise ValueError("invalid listing fields")
        try:
            ZoneInfo(item["timezone"])
        except (ZoneInfoNotFoundError, ValueError) as exc:
            raise ValueError("invalid listing timezone") from exc
        facts = item.get("facts", {})
        rules = _string_list(item.get("business_rules", []), "business_rules")
        examples = _string_list(item.get("voice_examples", []), "voice_examples")
        aliases = item.get("aliases", [])
        if not isinstance(facts, dict):
            raise ValueError("invalid persona facts")
        if not isinstance(aliases, list) or any(not isinstance(x, str) or not x.strip() for x in aliases):
            raise ValueError("invalid listing title aliases")
        domain = item.get("domain", "tutoring")
        instructions = item.get("persona_instructions", "")
        if not isinstance(domain, str) or not domain.strip() or not isinstance(instructions, str):
            raise ValueError("invalid persona context")
        voice_description, voice_prefer, voice_avoid = _parse_voice(item.get("voice", {}))
        offer = _parse_offer(item.get("offer", {}), facts)
        follow_enabled, follow_delay, follow_max_attempts, quiet_enabled, quiet_start, quiet_end, quiet_timezone = (
            _parse_automation(item.get("automation", {}))
        )
        listing = Listing(
            **{key: item[key] for key in fields[:5]},
            enabled=item["enabled"],
            domain=domain,
            aliases=tuple(aliases),
            playbook=shared_playbook,
            facts=facts,
            business_rules=rules,
            voice_examples=examples,
            offer=offer,
            voice_description=voice_description,
            voice_prefer=voice_prefer,
            voice_avoid=voice_avoid,
            persona_id=item.get("persona_id", item["humanizer_profile"]),
            persona_instructions=instructions.strip(),
            follow_up_enabled=follow_enabled,
            follow_up_delay_minutes=follow_delay,
            follow_up_max_attempts=follow_max_attempts,
            quiet_hours_enabled=quiet_enabled,
            quiet_hours_start=quiet_start,
            quiet_hours_end=quiet_end,
            quiet_hours_timezone=quiet_timezone,
        )
        if listing.id in result:
            raise ValueError("duplicate listing ID")
        result[listing.id] = listing
    return result


def load_listings(
    path: str | Path,
    *,
    persona_dir: str | Path | None = None,
    sales_playbook_path: str | Path | None = None,
) -> dict[str, Listing]:
    """Load listing routes and private persona data; code contains no account facts."""
    config_path = Path(path)
    try:
        data = json.loads(config_path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise ValueError(f"invalid listing configuration JSON: {config_path}") from exc
    if not isinstance(data, dict):
        raise ValueError("invalid listing configuration schema")
    shared_playbook = _load_shared_playbook(sales_playbook_path)
    version = data.get("schema_version")
    if version == 2:
        return _load_v2(
            data, config_path, persona_dir=persona_dir,
            shared_playbook=shared_playbook,
        )
    if version == 1:
        return _load_legacy_v1(data, shared_playbook=shared_playbook)
    raise ValueError("unsupported listing configuration schema_version")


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


def match_effective_listing_title(
    listings: dict[str, Listing], title: str | None,
) -> Listing | None:
    """Resolve duplicate exact titles only when their effective settings match."""
    matches = matching_listings_for_title(listings, title)
    if not matches:
        return None
    canonical = replace(matches[0], id="", name="", aliases=())
    if any(replace(item, id="", name="", aliases=()) != canonical for item in matches[1:]):
        return None
    return min(matches, key=lambda item: item.id)


def route_listing_by_title(listings: dict[str, Listing], title: str | None) -> Listing | None:
    """Route a unique or behavior-identical exact-title match if enabled."""
    listing = match_effective_listing_title(listings, title)
    return listing if listing and listing.enabled else None
