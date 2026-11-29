"""Conservative follow-up scheduling primitives; no generation or sending."""
from datetime import UTC, datetime, time, timedelta
from zoneinfo import ZoneInfo


def schedule_followup(sent_at: datetime, delay_minutes: int = 10, *,
                      quiet_start: time = time(22), quiet_end: time = time(9),
                      timezone: str = "Europe/Moscow") -> datetime:
    """Calculate UTC due time from a confirmed, timezone-aware outbound time."""
    if sent_at.tzinfo is None or sent_at.utcoffset() is None:
        raise ValueError("confirmed outbound time must include a timezone")
    if type(delay_minutes) is not int or delay_minutes < 0:
        raise ValueError("delay must be a non-negative integer")
    if quiet_start.tzinfo or quiet_end.tzinfo or quiet_start == quiet_end:
        raise ValueError("invalid quiet hours")
    zone = ZoneInfo(timezone)
    due = (sent_at.astimezone(UTC) + timedelta(minutes=delay_minutes)).astimezone(zone)
    local_time = due.time().replace(tzinfo=None)
    overnight = quiet_start > quiet_end
    quiet = (local_time >= quiet_start or local_time < quiet_end) if overnight else quiet_start <= local_time < quiet_end
    if quiet:
        end_date = due.date() + timedelta(days=1 if overnight and local_time >= quiet_start else 0)
        local_end = datetime.combine(end_date, quiet_end, tzinfo=zone)
        # Refuse nonexistent or ambiguous local end times rather than guessing.
        alternate = local_end.replace(fold=1)
        if local_end.utcoffset() != alternate.utcoffset() or local_end.astimezone(UTC).astimezone(zone).replace(tzinfo=None) != local_end.replace(tzinfo=None):
            raise ValueError("quiet-hours end is ambiguous or nonexistent")
        due = local_end
    return due.astimezone(UTC)
