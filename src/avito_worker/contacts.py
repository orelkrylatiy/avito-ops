"""Conservative extraction of customer contact details for owner alerts."""

from __future__ import annotations

import re

_HANDLE = re.compile(r"(?<![\w@])@([A-Za-z][A-Za-z0-9_]{4,31})(?![A-Za-z0-9_])")
_TELEGRAM_LINK = re.compile(
    r"(?:(?:https?://)?(?:t\.me|telegram\.me)/)([A-Za-z][A-Za-z0-9_]{4,31})(?![A-Za-z0-9_])",
    re.IGNORECASE,
)
_CONTACT_LABEL = re.compile(
    r"\b(?:telegram|телеграм(?:м)?)(?:\s+(?:username|юзернейм|ник))?"
    r"\s*[:=—-]\s*@?([A-Za-z][A-Za-z0-9_]{4,31})(?![A-Za-z0-9_])"
    r"|\b(?:username|юзернейм|ник)\s*[:=—-]\s*@?"
    r"([A-Za-z][A-Za-z0-9_]{4,31})(?![A-Za-z0-9_])",
    re.IGNORECASE,
)
_PHONE_CANDIDATE = re.compile(r"(?<![\w+])\+?\d(?:[\d\s().-]{7,}\d)?(?!\w)")


def extract_contacts(text: str) -> list[tuple[str, str]]:
    """Return unique username/phone contacts, preserving their order in the text."""
    if not isinstance(text, str) or not text:
        return []
    found: list[tuple[int, str, str]] = []
    seen_usernames: set[str] = set()
    for pattern in (_HANDLE, _TELEGRAM_LINK, _CONTACT_LABEL):
        for match in pattern.finditer(text):
            handle = match.group(1) or match.group(2)
            value = "@" + handle
            key = value.casefold()
            if key not in seen_usernames:
                seen_usernames.add(key)
                found.append((match.start(), "username", value))

    seen_phones: set[str] = set()
    for match in _PHONE_CANDIDATE.finditer(text):
        raw = " ".join(match.group(0).split())
        digits = "".join(char for char in raw if char.isdigit())
        if not 9 <= len(digits) <= 15:
            continue
        has_separator = bool(re.search(r"[\s().-]", raw))
        explicit_plus = raw.startswith("+")
        likely_phone = (
            (len(digits) == 9 and digits[0] in "09")
            or (len(digits) == 10 and (has_separator or digits[0] in "1-9"))
            or (len(digits) == 11 and (has_separator or digits.startswith(("7", "8"))))
            or (12 <= len(digits) <= 15 and (has_separator or explicit_plus))
        )
        if not likely_phone or digits in seen_phones:
            continue
        seen_phones.add(digits)
        found.append((match.start(), "phone", raw))
    found.sort(key=lambda item: item[0])
    return [(kind, value) for _, kind, value in found]
