"""Conservative follow-up scheduling primitives; no generation or sending."""
from datetime import UTC, datetime, time, timedelta
from zoneinfo import ZoneInfo


def schedule_followup(sent_at: datetime, delay_minutes: int = 10, *,
                      quiet_start: time = time(22), quiet_end: time = time(9),
                      timezone: str = "Europe/Moscow", quiet_enabled: bool = True) -> datetime:
    """Calculate UTC due time from a confirmed, timezone-aware outbound time."""
    if sent_at.tzinfo is None or sent_at.utcoffset() is None:
        raise ValueError("confirmed outbound time must include a timezone")
    if type(delay_minutes) is not int or delay_minutes < 0:
        raise ValueError("delay must be a non-negative integer")
    if type(quiet_enabled) is not bool:
        raise ValueError("quiet_enabled must be boolean")
    if not quiet_enabled:
        return sent_at.astimezone(UTC) + timedelta(minutes=delay_minutes)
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


def prepare_due_draft(store, listing, chat, provider, *, now: datetime,
                      history_complete: bool, eligible: bool) -> bool:
    """Generate once for a due plan after caller verifies a fresh complete snapshot.

    The caller must verify opt-out, refusal, routing and manual-review state.
    This function neither sends nor approves a draft.
    """
    if now.tzinfo is None or now.utcoffset() is None:
        raise ValueError("now must be timezone-aware")
    if (history_complete is not True or eligible is not True or not listing.enabled
            or not listing.follow_up_enabled or chat.listing_id != listing.id
            or not chat.messages or chat.messages[-1].direction != 'out'):
        return False
    outbound = chat.messages[-1].message_id
    due = store.db.execute(
        "SELECT 1 FROM followup_plans p WHERE p.chat_id=? AND p.outbound_message_id=? "
        "AND p.listing_id=? AND p.status='pending' AND p.scheduled_at_utc<=? "
        "AND EXISTS (SELECT 1 FROM chats c WHERE c.chat_id=p.chat_id AND c.listing_id=p.listing_id "
        "AND c.last_observed_message_id=p.outbound_message_id) "
        "AND NOT EXISTS (SELECT 1 FROM followup_drafts d WHERE d.chat_id=p.chat_id AND d.outbound_message_id=p.outbound_message_id)",
        (chat.chat_id, outbound, listing.id, now.astimezone(UTC).isoformat()),
    ).fetchone()
    if not due:
        return False
    from .humanizer import generate_followup
    conversation = [('user' if msg.direction == 'in' else 'assistant', msg.text) for msg in chat.messages]
    text = generate_followup(listing, conversation, provider)
    return store.save_followup_draft(chat_id=chat.chat_id, outbound_message_id=outbound,
                                     listing_id=listing.id, now=now, text=text)
