"""Local durable inbox, draft queue and audit. No automatic outbound sends."""

import hashlib
import json
import logging
import os
import sqlite3
import stat
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path

from .contacts import extract_contacts
from .models import Chat

LOGGER = logging.getLogger("avito_worker.store")


def utc_now() -> str:
    return datetime.now(UTC).isoformat()


SCHEMA = """
CREATE TABLE IF NOT EXISTS meta (
    key TEXT PRIMARY KEY, value TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS chats (
    chat_id TEXT PRIMARY KEY,
    title TEXT NOT NULL,
    listing_id TEXT NOT NULL,
    observed_at TEXT NOT NULL,
    peer_name TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS conversation_sales_state (
    chat_id TEXT PRIMARY KEY REFERENCES chats(chat_id),
    listing_id TEXT NOT NULL,
    state_json TEXT NOT NULL,
    updated_at_utc TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS messages (
    chat_id TEXT NOT NULL REFERENCES chats(chat_id),
    message_id TEXT NOT NULL,
    direction TEXT NOT NULL CHECK(direction IN ('in', 'out')),
    text TEXT NOT NULL,
    sent_at TEXT NOT NULL,
    observed_at TEXT NOT NULL,
    PRIMARY KEY (chat_id, message_id)
);
CREATE TABLE IF NOT EXISTS drafts (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    chat_id TEXT NOT NULL,
    source_message_id TEXT NOT NULL,
    text TEXT,
    status TEXT NOT NULL CHECK(status IN ('needs_review','approved','sending','sent','unknown','rejected')),
    created_at TEXT NOT NULL,
    UNIQUE (chat_id, source_message_id),
    FOREIGN KEY(chat_id, source_message_id) REFERENCES messages(chat_id, message_id)
);
CREATE TABLE IF NOT EXISTS events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    at TEXT NOT NULL,
    kind TEXT NOT NULL,
    detail TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS observed_channels (
    channel_id TEXT PRIMARY KEY,
    first_seen_at TEXT NOT NULL,
    last_seen_at TEXT NOT NULL,
    peer_title_present INTEGER NOT NULL,
    item_title_present INTEGER NOT NULL,
    preview_present INTEGER NOT NULL,
    preview_at TEXT NOT NULL,
    read_state INTEGER,
    last_sender TEXT NOT NULL CHECK(last_sender IN ('seller','unknown')),
    incoming_unread INTEGER NOT NULL DEFAULT 0,
    item_title TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS channel_listing_routes (
    chat_id TEXT PRIMARY KEY,
    listing_id TEXT,
    display_title TEXT NOT NULL,
    normalized_title TEXT NOT NULL,
    status TEXT NOT NULL CHECK(status IN ('matched','disabled','manual_review','ambiguous')),
    observed_at_utc TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS followup_plans (
    chat_id TEXT NOT NULL,
    outbound_message_id TEXT NOT NULL,
    listing_id TEXT NOT NULL,
    scheduled_at_utc TEXT NOT NULL,
    status TEXT NOT NULL CHECK(status IN ('pending','cancelled')),
    PRIMARY KEY (chat_id, outbound_message_id),
    FOREIGN KEY (chat_id, outbound_message_id) REFERENCES messages(chat_id, message_id)
);
CREATE TABLE IF NOT EXISTS followup_drafts (
    chat_id TEXT NOT NULL,
    outbound_message_id TEXT NOT NULL,
    text TEXT NOT NULL,
    created_at_utc TEXT NOT NULL,
    PRIMARY KEY (chat_id, outbound_message_id),
    FOREIGN KEY (chat_id, outbound_message_id) REFERENCES followup_plans(chat_id, outbound_message_id)
);
CREATE TABLE IF NOT EXISTS followup_outbox (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    chat_id TEXT NOT NULL,
    outbound_message_id TEXT NOT NULL,
    body TEXT NOT NULL,
    body_sha256 TEXT NOT NULL,
    status TEXT NOT NULL CHECK(status IN ('needs_review','approved','sending','unknown','cancelled')),
    created_at_utc TEXT NOT NULL,
    approved_at_utc TEXT,
    attempted_at_utc TEXT,
    UNIQUE(chat_id,outbound_message_id),
    FOREIGN KEY(chat_id,outbound_message_id) REFERENCES followup_drafts(chat_id,outbound_message_id)
);
CREATE TRIGGER IF NOT EXISTS followup_outbox_immutable_body
BEFORE UPDATE OF body, body_sha256 ON followup_outbox
BEGIN SELECT RAISE(ABORT, 'outbox body is immutable'); END;
CREATE TABLE IF NOT EXISTS test_send_attempts (
    attempt_id TEXT PRIMARY KEY,
    chat_id TEXT NOT NULL,
    body_sha256 TEXT NOT NULL,
    status TEXT NOT NULL CHECK(status IN ('sending','sent','unknown')),
    created_at_utc TEXT NOT NULL,
    attempted_at_utc TEXT NOT NULL,
    confirmed_at_utc TEXT
);
CREATE TABLE IF NOT EXISTS autonomous_outbox (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    chat_id TEXT NOT NULL,
    source_message_id TEXT NOT NULL,
    kind TEXT NOT NULL CHECK(kind IN ('reply','followup')),
    body TEXT NOT NULL,
    body_sha256 TEXT NOT NULL,
    source_sha256 TEXT NOT NULL,
    status TEXT NOT NULL CHECK(status IN ('pending','sending','sent','unknown','cancelled')),
    created_at_utc TEXT NOT NULL,
    attempted_at_utc TEXT,
    confirmed_at_utc TEXT,
    sent_message_id TEXT,
    UNIQUE(chat_id,source_message_id,kind),
    FOREIGN KEY(chat_id,source_message_id) REFERENCES messages(chat_id,message_id)
);
CREATE TABLE IF NOT EXISTS autonomous_generation_retries (
    chat_id TEXT NOT NULL,
    source_message_id TEXT NOT NULL,
    listing_id TEXT NOT NULL,
    status TEXT NOT NULL CHECK(status IN ('pending','completed','cancelled','exhausted')),
    attempt_count INTEGER NOT NULL CHECK(attempt_count >= 1),
    created_at_utc TEXT NOT NULL,
    updated_at_utc TEXT NOT NULL,
    next_attempt_at_utc TEXT,
    expires_at_utc TEXT NOT NULL,
    last_error_type TEXT NOT NULL,
    PRIMARY KEY(chat_id,source_message_id),
    FOREIGN KEY(chat_id,source_message_id) REFERENCES messages(chat_id,message_id)
);
CREATE INDEX IF NOT EXISTS autonomous_generation_retries_due_idx
ON autonomous_generation_retries(status,next_attempt_at_utc,expires_at_utc);
CREATE TABLE IF NOT EXISTS chat_welcome_outbox (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    chat_id TEXT NOT NULL UNIQUE REFERENCES chats(chat_id),
    listing_id TEXT NOT NULL,
    trigger_kind TEXT NOT NULL CHECK(trigger_kind='empty_chat_created'),
    body TEXT NOT NULL,
    body_sha256 TEXT NOT NULL,
    status TEXT NOT NULL CHECK(status IN ('pending','sending','sent','unknown','cancelled')),
    created_at_utc TEXT NOT NULL,
    attempted_at_utc TEXT,
    confirmed_at_utc TEXT,
    sent_message_id TEXT
);
CREATE TRIGGER IF NOT EXISTS chat_welcome_outbox_immutable_body
BEFORE UPDATE OF body, body_sha256, trigger_kind ON chat_welcome_outbox
BEGIN SELECT RAISE(ABORT, 'welcome outbox body is immutable'); END;
CREATE TABLE IF NOT EXISTS conversation_followup_attempts (
    chat_id TEXT NOT NULL,
    source_message_id TEXT NOT NULL,
    status TEXT NOT NULL CHECK(status IN ('sending','sent','unknown','history_detected')),
    attempted_at_utc TEXT NOT NULL,
    confirmed_at_utc TEXT,
    sent_message_id TEXT,
    PRIMARY KEY(chat_id, source_message_id),
    FOREIGN KEY(chat_id,source_message_id) REFERENCES messages(chat_id,message_id)
);
CREATE TABLE IF NOT EXISTS telegram_notification_outbox (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    chat_id TEXT NOT NULL,
    source_message_id TEXT NOT NULL,
    idempotency_key TEXT NOT NULL UNIQUE,
    status TEXT NOT NULL CHECK(status IN ('pending','sending','sent','unknown')),
    created_at_utc TEXT NOT NULL,
    attempted_at_utc TEXT,
    sent_at_utc TEXT,
    UNIQUE(chat_id, source_message_id),
    FOREIGN KEY(chat_id, source_message_id) REFERENCES messages(chat_id, message_id)
);
CREATE TABLE IF NOT EXISTS telegram_manual_reviews (
    chat_id TEXT NOT NULL,
    source_message_id TEXT NOT NULL,
    reason TEXT NOT NULL,
    created_at_utc TEXT NOT NULL,
    PRIMARY KEY(chat_id, source_message_id),
    FOREIGN KEY(chat_id, source_message_id) REFERENCES messages(chat_id, message_id)
);
CREATE TABLE IF NOT EXISTS telegram_subscribers (
    telegram_chat_id TEXT PRIMARY KEY,
    active INTEGER NOT NULL CHECK(active IN (0,1)),
    updated_at_utc TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS telegram_ack_outbox (
    update_id INTEGER PRIMARY KEY,
    telegram_chat_id TEXT NOT NULL,
    body TEXT NOT NULL,
    status TEXT NOT NULL CHECK(status IN ('pending','sending','sent','unknown')),
    created_at_utc TEXT NOT NULL,
    attempted_at_utc TEXT,
    sent_at_utc TEXT
);
CREATE TABLE IF NOT EXISTS telegram_notification_deliveries (
    notification_id INTEGER NOT NULL REFERENCES telegram_notification_outbox(id),
    telegram_chat_id TEXT NOT NULL,
    status TEXT NOT NULL CHECK(status IN ('pending','sending','sent','unknown')),
    created_at_utc TEXT NOT NULL,
    attempted_at_utc TEXT,
    sent_at_utc TEXT,
    PRIMARY KEY(notification_id, telegram_chat_id)
);
CREATE TABLE IF NOT EXISTS telegram_reply_outbox (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    chat_id TEXT NOT NULL,
    source_message_id TEXT NOT NULL,
    kind TEXT NOT NULL CHECK(kind IN ('reply','followup')),
    body TEXT NOT NULL,
    status TEXT NOT NULL CHECK(status IN ('pending','done')),
    created_at_utc TEXT NOT NULL,
    UNIQUE(chat_id,source_message_id,kind),
    FOREIGN KEY(chat_id,source_message_id) REFERENCES messages(chat_id,message_id)
);
CREATE TABLE IF NOT EXISTS telegram_reply_deliveries (
    reply_id INTEGER NOT NULL REFERENCES telegram_reply_outbox(id),
    telegram_chat_id TEXT NOT NULL,
    status TEXT NOT NULL CHECK(status IN ('pending','sending','sent','unknown')),
    created_at_utc TEXT NOT NULL,
    attempted_at_utc TEXT,
    sent_at_utc TEXT,
    PRIMARY KEY(reply_id,telegram_chat_id)
);
CREATE TABLE IF NOT EXISTS telegram_contact_outbox (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    chat_id TEXT NOT NULL,
    source_message_id TEXT NOT NULL,
    contact_type TEXT NOT NULL CHECK(contact_type IN ('username','phone')),
    contact_value TEXT NOT NULL,
    status TEXT NOT NULL CHECK(status IN ('pending','done')),
    created_at_utc TEXT NOT NULL,
    UNIQUE(chat_id,source_message_id,contact_type,contact_value),
    FOREIGN KEY(chat_id,source_message_id) REFERENCES messages(chat_id,message_id)
);
CREATE TABLE IF NOT EXISTS telegram_contact_deliveries (
    contact_id INTEGER NOT NULL REFERENCES telegram_contact_outbox(id),
    telegram_chat_id TEXT NOT NULL,
    status TEXT NOT NULL CHECK(status IN ('pending','sending','sent','unknown')),
    created_at_utc TEXT NOT NULL,
    attempted_at_utc TEXT,
    sent_at_utc TEXT,
    PRIMARY KEY(contact_id,telegram_chat_id)
);
CREATE TRIGGER IF NOT EXISTS autonomous_outbox_immutable_body
BEFORE UPDATE OF body, body_sha256, source_sha256 ON autonomous_outbox
BEGIN SELECT RAISE(ABORT, 'autonomous outbox body is immutable'); END;
CREATE INDEX IF NOT EXISTS drafts_status_idx ON drafts(status, id);
"""


class Store:
    def __init__(self, path: str | Path):
        self.path = Path(path).absolute()
        self._lock_fd: int | None = None
        self.db: sqlite3.Connection | None = None

        # Do not chmod user-owned existing directories! In particular, changing
        # /tmp, home or an unrelated parent's permissions is destructive.
        self.path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        parent = self.path.parent.lstat()
        if not stat.S_ISDIR(parent.st_mode) or (
            os.name == "posix" and parent.st_mode & 0o077
        ):
            raise PermissionError(
                "Database directory must be a private directory (mode 0700)"
            )

        if self.path.is_symlink():
            raise PermissionError("Database symlinks are not allowed")
        if not self.path.exists():
            flags = os.O_CREAT | os.O_EXCL | os.O_WRONLY
            if hasattr(os, "O_NOFOLLOW"):
                flags |= os.O_NOFOLLOW
            fd = os.open(self.path, flags, 0o600)
            os.close(fd)
        info = self.path.stat()
        if not stat.S_ISREG(info.st_mode) or (
            os.name == "posix" and info.st_mode & 0o077
        ):
            raise PermissionError("Database must be a private regular file (mode 0600)")

        # Linux VPS: flock is process-scoped and automatically released after
        # a crash. Never remove lockfiles manually to bypass a live lock.
        if os.name == "posix":
            import fcntl

            lock_path = self.path.with_name(self.path.name + ".lock")
            if lock_path.is_symlink():
                raise PermissionError("Lockfile symlinks are not allowed")
            lock_flags = os.O_CREAT | os.O_RDWR
            if hasattr(os, "O_NOFOLLOW"):
                lock_flags |= os.O_NOFOLLOW
            fd = os.open(lock_path, lock_flags, 0o600)
            try:
                lock_info = os.fstat(fd)
                if not stat.S_ISREG(lock_info.st_mode) or lock_info.st_mode & 0o077:
                    raise PermissionError("Lockfile must be a private regular file")
                try:
                    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                except BlockingIOError as exc:
                    raise RuntimeError(
                        "Another Avito Worker already owns this database"
                    ) from exc
                self._lock_fd = fd
            finally:
                if self._lock_fd != fd:
                    os.close(fd)
        try:
            self.db = sqlite3.connect(str(self.path), timeout=10)
            self.db.execute("PRAGMA journal_mode=WAL")
            self.db.execute("PRAGMA foreign_keys=ON")
            self.db.execute("PRAGMA busy_timeout=10000")
            self.db.executescript(SCHEMA)
            followup_pk = [row[1] for row in self.db.execute(
                "PRAGMA table_info(conversation_followup_attempts)" ) if row[5]]
            if followup_pk == ["chat_id"]:
                self.db.executescript("""
                    ALTER TABLE conversation_followup_attempts RENAME TO followup_attempts_legacy;
                    CREATE TABLE conversation_followup_attempts (
                        chat_id TEXT NOT NULL, source_message_id TEXT NOT NULL,
                        status TEXT NOT NULL CHECK(status IN ('sending','sent','unknown','history_detected')),
                        attempted_at_utc TEXT NOT NULL, confirmed_at_utc TEXT, sent_message_id TEXT,
                        PRIMARY KEY(chat_id,source_message_id),
                        FOREIGN KEY(chat_id,source_message_id) REFERENCES messages(chat_id,message_id)
                    );
                    INSERT OR IGNORE INTO conversation_followup_attempts
                    SELECT chat_id,source_message_id,status,attempted_at_utc,confirmed_at_utc,sent_message_id
                    FROM followup_attempts_legacy;
                    DROP TABLE followup_attempts_legacy;
                """)
            chat_columns = {row[1] for row in self.db.execute("PRAGMA table_info(chats)")}
            if "last_observed_message_id" not in chat_columns:
                self.db.execute("ALTER TABLE chats ADD COLUMN last_observed_message_id TEXT")
            if "peer_name" not in chat_columns:
                self.db.execute("ALTER TABLE chats ADD COLUMN peer_name TEXT NOT NULL DEFAULT ''")
            channel_columns = {
                row[1] for row in self.db.execute("PRAGMA table_info(observed_channels)")
            }
            if "incoming_unread" not in channel_columns:
                self.db.execute(
                    "ALTER TABLE observed_channels ADD COLUMN incoming_unread INTEGER NOT NULL DEFAULT 0"
                )
            if "item_title" not in channel_columns:
                self.db.execute(
                    "ALTER TABLE observed_channels ADD COLUMN item_title TEXT NOT NULL DEFAULT ''"
                )
            # A claimed attempt from a previous owner might have clicked send.
            # Under the Store lock it is safe to conservatively mark it unknown.
            self.db.execute("UPDATE followup_outbox SET status='unknown' WHERE status='sending'")
            self.db.execute("UPDATE test_send_attempts SET status='unknown' WHERE status='sending'")
            self.db.execute("UPDATE autonomous_outbox SET status='unknown' WHERE status='sending'")
            self.db.execute("UPDATE chat_welcome_outbox SET status='unknown' WHERE status='sending'")
            self.db.execute(
                "UPDATE conversation_followup_attempts SET status='unknown' WHERE status='sending'"
            )
            autonomous_columns = {
                row[1] for row in self.db.execute("PRAGMA table_info(autonomous_outbox)")
            }
            if "sent_message_id" not in autonomous_columns:
                self.db.execute("ALTER TABLE autonomous_outbox ADD COLUMN sent_message_id TEXT")
            if "source_sha256" not in autonomous_columns:
                self.db.execute(
                    "ALTER TABLE autonomous_outbox ADD COLUMN source_sha256 TEXT NOT NULL DEFAULT ''"
                )
            # Migrate prior autonomous follow-up attempts into the conversation
            # ledger. This makes the one-attempt rule independent of source IDs.
            self.db.execute(
                "INSERT OR IGNORE INTO conversation_followup_attempts"
                "(chat_id,source_message_id,status,attempted_at_utc,confirmed_at_utc,sent_message_id) "
                "SELECT chat_id,source_message_id,status,COALESCE(attempted_at_utc,created_at_utc),"
                "confirmed_at_utc,sent_message_id FROM autonomous_outbox "
                "WHERE kind='followup' AND status IN ('sending','sent','unknown')"
            )
            self.db.commit()
        except BaseException:
            self.close()
            raise

    def save_sales_state(self, *, chat_id: str, listing_id: str, state) -> None:
        """Persist validated project-owned sales state for the chat's current listing."""
        from dataclasses import asdict
        from .sales_engine import SalesRuntimeContext

        if not isinstance(chat_id, str) or not chat_id.strip():
            raise ValueError("chat ID required")
        if not isinstance(listing_id, str) or not listing_id.strip():
            raise ValueError("listing ID required")
        if isinstance(state, dict):
            state = SalesRuntimeContext.from_mapping(state)
        if not isinstance(state, SalesRuntimeContext):
            raise ValueError("validated SalesRuntimeContext required")
        row = self.db.execute(
            "SELECT listing_id FROM chats WHERE chat_id=?", (chat_id,)
        ).fetchone()
        if row is None:
            raise ValueError("cannot save sales state before a verified chat is ingested")
        if row[0] != listing_id:
            raise ValueError("sales state listing does not match the chat's current listing")
        route = self.db.execute(
            "SELECT listing_id,status FROM channel_listing_routes WHERE chat_id=?",
            (chat_id,),
        ).fetchone()
        if route is not None and (route[0] != listing_id or route[1] != "matched"):
            raise ValueError("sales state blocked by unresolved or conflicting listing route")
        payload = json.dumps(asdict(state), ensure_ascii=False, sort_keys=True)
        with self.db:
            self.db.execute(
                "INSERT INTO conversation_sales_state(chat_id,listing_id,state_json,updated_at_utc) "
                "VALUES(?,?,?,?) ON CONFLICT(chat_id) DO UPDATE SET "
                "listing_id=excluded.listing_id,state_json=excluded.state_json,"
                "updated_at_utc=excluded.updated_at_utc",
                (chat_id, listing_id, payload, utc_now()),
            )

    def load_sales_state(self, *, chat_id: str, listing_id: str):
        """Load state only for the same verified listing; absent state means defaults."""
        from .sales_engine import SalesRuntimeContext

        row = self.db.execute(
            "SELECT listing_id,state_json FROM conversation_sales_state WHERE chat_id=?",
            (chat_id,),
        ).fetchone()
        if row is None:
            return None
        if row[0] != listing_id:
            raise ValueError("stored sales state belongs to a different listing")
        try:
            payload = json.loads(row[1])
            return SalesRuntimeContext.from_mapping(payload)
        except (TypeError, ValueError, json.JSONDecodeError) as exc:
            raise ValueError("stored sales state is invalid; manual review required") from exc

    def clear_sales_state(self, chat_id: str) -> bool:
        """Drop state when a chat's listing route is changed or no longer trusted."""
        with self.db:
            cursor = self.db.execute(
                "DELETE FROM conversation_sales_state WHERE chat_id=?", (chat_id,)
            )
            return cursor.rowcount == 1

    def record_historical_followup_attempt(
        self, *, chat_id: str, source_message_id: str,
    ) -> bool:
        """Remember an earlier seller follow-up found in verified chat history."""
        row = self.db.execute(
            "SELECT 1 FROM messages WHERE chat_id=? AND message_id=? AND direction='out'",
            (chat_id, source_message_id),
        ).fetchone()
        if not row:
            return False
        with self.db:
            cursor = self.db.execute(
                "INSERT OR IGNORE INTO conversation_followup_attempts"
                "(chat_id,source_message_id,status,attempted_at_utc) "
                "VALUES(?,?,'history_detected',?)",
                (chat_id, source_message_id, utc_now()),
            )
        return cursor.rowcount == 1

    def plan_followup(self, *, chat_id: str, listing, outbound_message_id: str,
                      history_complete: bool, latest_message_id: str,
                      eligible: bool, delay_minutes: int | None = None) -> bool:
        """Persist a plan after the caller verifies history, opt-out and eligibility."""
        from .followup import schedule_followup

        if not listing.enabled or not listing.follow_up_enabled or history_complete is not True or eligible is not True:
            return False
        if delay_minutes is None:
            delay_minutes = listing.follow_up_delay_minutes
        if type(delay_minutes) is not int or delay_minutes < 0:
            return False
        if not outbound_message_id or outbound_message_id != latest_message_id:
            return False
        with self.db:
            # One follow-up attempt per conversation, including an outcome
            # that is still uncertain after the one permitted UI click.
            # A later seller message must not reopen this cold-contact path.
            attempt_count = self.db.execute(
                "SELECT COUNT(*) FROM conversation_followup_attempts a "
                "JOIN messages m ON m.chat_id=a.chat_id AND m.message_id=a.source_message_id "
                "WHERE a.chat_id=? AND m.sent_at>COALESCE((SELECT MAX(sent_at) FROM messages "
                "WHERE chat_id=? AND direction='in'),'0001')", (chat_id, chat_id),
            ).fetchone()[0]
            if attempt_count >= listing.follow_up_max_attempts:
                return False
            if self.db.execute(
                "SELECT 1 FROM autonomous_outbox o JOIN messages m "
                "ON m.chat_id=o.chat_id AND m.message_id=o.source_message_id "
                "WHERE o.chat_id=? AND o.source_message_id=? AND o.kind='followup' "
                "AND o.status IN ('sending','sent','unknown') LIMIT 1",
                (chat_id, outbound_message_id),
            ).fetchone():
                return False
            # Only one active follow-up may exist for a conversation. Different
            # outgoing message IDs must not create parallel cold-lead plans.
            if self.db.execute(
                "SELECT 1 FROM followup_plans WHERE chat_id=? AND status='pending' LIMIT 1",
                (chat_id,),
            ).fetchone():
                return False
            row = self.db.execute(
                "SELECT m.sent_at, c.listing_id, c.last_observed_message_id FROM messages m JOIN chats c ON c.chat_id=m.chat_id "
                "WHERE m.chat_id=? AND m.message_id=? AND m.direction='out'",
                (chat_id, outbound_message_id),
            ).fetchone()
            if not row or row[1] != listing.id or row[2] != outbound_message_id:
                return False
            try:
                sent_at = datetime.fromisoformat(row[0])
                due = schedule_followup(sent_at, delay_minutes,
                                        timezone=listing.quiet_hours_timezone,
                                        quiet_start=listing.quiet_hours_start,
                                        quiet_end=listing.quiet_hours_end,
                                        quiet_enabled=listing.quiet_hours_enabled)
            except (ValueError, TypeError):
                return False
            cursor = self.db.execute(
                "INSERT OR IGNORE INTO followup_plans(chat_id,outbound_message_id,listing_id,scheduled_at_utc,status) "
                "VALUES(?,?,?,?, 'pending')",
                (chat_id, outbound_message_id, listing.id, due.isoformat()),
            )
            return cursor.rowcount == 1

    def plan_observed_followups(self, chats: list[Chat], listings: dict) -> int:
        """Schedule one follow-up for a verified seller message with no reply.

        The reader must supply stable message IDs, explicit direction and
        timezone-aware timestamps. A plan may cover an unanswered seller message
        already present at bootstrap; uniqueness and a later buyer message prevent
        duplicate or stale follow-ups. This only creates a due-time plan.
        """
        from .sales_engine import SalesEngine

        bootstrap_row = self.db.execute(
            "SELECT value FROM meta WHERE key='bootstrapped'"
        ).fetchone()
        if not bootstrap_row:
            return 0
        try:
            bootstrapped_at = datetime.fromisoformat(bootstrap_row[0])
            if bootstrapped_at.tzinfo is None or bootstrapped_at.utcoffset() is None:
                return 0
        except (TypeError, ValueError):
            return 0

        engine = SalesEngine()
        planned = 0
        for chat in chats:
            if not chat.messages or chat.messages[-1].direction != "out":
                continue
            listing = listings.get(chat.listing_id)
            if listing is None or listing.id != chat.listing_id:
                continue
            outbound = chat.messages[-1]
            if self.db.execute(
                "SELECT 1 FROM autonomous_outbox o JOIN messages m "
                "ON m.chat_id=o.chat_id AND m.message_id=o.source_message_id "
                "WHERE o.chat_id=? AND o.source_message_id=? AND o.kind='followup' "
                "AND o.status IN ('sending','sent','unknown') LIMIT 1",
                (chat.chat_id, outbound.message_id),
            ).fetchone():
                continue
            row = self.db.execute(
                "SELECT sent_at, observed_at FROM messages "
                "WHERE chat_id=? AND message_id=? AND direction='out'",
                (chat.chat_id, outbound.message_id),
            ).fetchone()
            if not row or not row[0] or not row[1]:
                continue
            try:
                sent_at = datetime.fromisoformat(row[0])
                observed_at = datetime.fromisoformat(row[1])
                if any(value.tzinfo is None or value.utcoffset() is None
                       for value in (sent_at, observed_at)):
                    continue
                # The owner explicitly enabled a one-time backlog sweep. Do not
                # require this outbound to postdate bootstrap; the conversation
                # attempt ledger below still permits only one follow-up per chat.
                if observed_at.astimezone(UTC) < bootstrapped_at.astimezone(UTC):
                    continue
            except (TypeError, ValueError):
                continue

            state = self.load_sales_state(
                chat_id=chat.chat_id, listing_id=listing.id
            )
            conversation = [
                ("user" if message.direction == "in" else "assistant", message.text)
                for message in chat.messages
            ]
            plan = engine.plan_followup(listing, state, conversation)
            if not plan.allowed:
                consecutive_seller_messages = 0
                prior_followup = False
                for role, _ in conversation:
                    if role == "assistant":
                        consecutive_seller_messages += 1
                        prior_followup = prior_followup or consecutive_seller_messages > 1
                    else:
                        consecutive_seller_messages = 0
                if plan.block_reason == "followup_already_attempted" and prior_followup:
                    self.record_historical_followup_attempt(
                        chat_id=chat.chat_id,
                        source_message_id=outbound.message_id,
                    )
                    self.finish_followup_plan(chat.chat_id, outbound.message_id)
                LOGGER.info("followup_plan_skipped reason=%s", plan.block_reason or "ineligible")
                continue
            delay_minutes = (
                10 if engine.is_price_answer_waiting_for_reply(listing, state, conversation)
                else listing.follow_up_delay_minutes
            )
            created = self.plan_followup(
                chat_id=chat.chat_id,
                listing=listing,
                outbound_message_id=outbound.message_id,
                history_complete=True,
                latest_message_id=outbound.message_id,
                eligible=True,
                delay_minutes=delay_minutes,
            )
            if created:
                planned += 1
                row = self.db.execute(
                    "SELECT scheduled_at_utc FROM followup_plans "
                    "WHERE chat_id=? AND outbound_message_id=?",
                    (chat.chat_id, outbound.message_id),
                ).fetchone()
                LOGGER.info("followup_plan_created delay_minutes=%d scheduled_at_utc=%s",
                            delay_minutes, row[0] if row else "unknown")
        return planned

    def cancel_followups(self, chat_id: str, *, reason: str = "unspecified") -> int:
        """Cancel pending plans after inbound, opt-out, or manual intervention."""
        with self.db:
            plans = self.db.execute(
                "UPDATE followup_plans SET status='cancelled' WHERE chat_id=? AND status='pending'",
                (chat_id,),
            ).rowcount
            outbox = self.db.execute(
                "UPDATE autonomous_outbox SET status='cancelled' "
                "WHERE chat_id=? AND kind='followup' AND status='pending' "
                "AND source_message_id IN (SELECT outbound_message_id FROM followup_plans "
                "WHERE chat_id=? AND status='cancelled')",
                (chat_id, chat_id),
            ).rowcount
            count = max(plans, outbox)
        if count:
            LOGGER.info("followup_plan_cancelled count=%d reason=%s", count, reason)
        return count

    def finish_followup_plan(self, chat_id: str, outbound_message_id: str) -> bool:
        """Close a one-shot plan after its single attempt, including unknown outcomes."""
        with self.db:
            cursor = self.db.execute(
                "UPDATE followup_plans SET status='cancelled' WHERE chat_id=? "
                "AND outbound_message_id=? AND status='pending'",
                (chat_id, outbound_message_id),
            )
        return cursor.rowcount == 1

    def followup_plans(self) -> list[dict[str, object]]:
        """Return metadata only, including whether a review draft exists."""
        rows = self.db.execute(
            "SELECT p.chat_id,p.outbound_message_id,p.listing_id,p.scheduled_at_utc,p.status, "
            "EXISTS(SELECT 1 FROM followup_drafts d WHERE d.chat_id=p.chat_id "
            "AND d.outbound_message_id=p.outbound_message_id) "
            "FROM followup_plans p ORDER BY p.scheduled_at_utc LIMIT 100"
        ).fetchall()
        keys = ('chat_id', 'outbound_message_id', 'listing_id', 'scheduled_at_utc', 'status', 'has_draft')
        return [dict(zip(keys, row)) for row in rows]

    def due_followup_candidates(self, *, now: datetime, listings: dict) -> list[dict[str, object]]:
        """Return due plan metadata; each requires a fresh verified chat before use.

        A database match does not establish current eligibility or full history.
        Disabled, removed or unknown listings are excluded. No text is returned.
        """
        if now.tzinfo is None or now.utcoffset() is None:
            raise ValueError("now must be timezone-aware")
        rows = self.db.execute(
            "SELECT p.chat_id,p.outbound_message_id,p.listing_id,p.scheduled_at_utc "
            "FROM followup_plans p JOIN chats c ON c.chat_id=p.chat_id "
            "WHERE p.status='pending' AND p.scheduled_at_utc<=? "
            "AND c.listing_id=p.listing_id AND c.last_observed_message_id=p.outbound_message_id "
            "AND NOT EXISTS(SELECT 1 FROM followup_drafts d WHERE d.chat_id=p.chat_id "
            "AND d.outbound_message_id=p.outbound_message_id) "
            "ORDER BY p.scheduled_at_utc, p.chat_id",
            (now.astimezone(UTC).isoformat(),),
        )
        result = []
        for chat_id, outbound_id, listing_id, due_at in rows:
            listing = listings.get(listing_id)
            if listing is None or listing.id != listing_id or not listing.enabled or not listing.follow_up_enabled:
                continue
            result.append({'chat_id': chat_id, 'outbound_message_id': outbound_id,
                           'listing_id': listing_id, 'scheduled_at_utc': due_at,
                           'requires_fresh_verification': True})
            if len(result) == 100:
                break
        if result:
            LOGGER.info("followup_due_candidates count=%d", len(result))
        return result

    def unanswered_inbound_candidates(
        self, *, now: datetime, listings: dict, max_age: timedelta = timedelta(hours=6),
        limit: int = 100,
    ) -> list[dict[str, object]]:
        """Force fresh verification for recent inbound messages with no send attempt.

        Inbox row changes are an optimization, not evidence that a known inbound
        has been answered. Keep unanswered recent messages in the forced scan set.
        """
        if now.tzinfo is None or now.utcoffset() is None:
            raise ValueError("now must be timezone-aware")
        if max_age <= timedelta(0) or type(limit) is not int or limit < 1:
            raise ValueError("invalid unanswered inbound scan bounds")
        now_utc = now.astimezone(UTC)
        now_text = now_utc.isoformat()
        bootstrapped = self.db.execute(
            "SELECT value FROM meta WHERE key='bootstrapped'"
        ).fetchone()
        if not bootstrapped:
            return []
        try:
            bootstrapped_at = datetime.fromisoformat(bootstrapped[0])
            if bootstrapped_at.tzinfo is None or bootstrapped_at.utcoffset() is None:
                return []
            bootstrapped_at = bootstrapped_at.astimezone(UTC)
        except (TypeError, ValueError):
            return []
        rows = self.db.execute(
            "SELECT c.chat_id,c.listing_id,m.message_id,m.sent_at FROM chats c "
            "JOIN messages m ON m.chat_id=c.chat_id "
            "AND m.message_id=c.last_observed_message_id "
            "WHERE m.direction='in' AND c.listing_id IS NOT NULL "
            "AND NOT EXISTS(SELECT 1 FROM autonomous_outbox o "
            "WHERE o.chat_id=c.chat_id AND o.source_message_id=m.message_id "
            "AND o.kind='reply' AND o.status<>'pending') "
            "AND NOT EXISTS(SELECT 1 FROM autonomous_generation_retries r "
            "WHERE r.chat_id=c.chat_id AND r.source_message_id=m.message_id "
            "AND (r.status='exhausted' OR (r.status='pending' AND r.next_attempt_at_utc>?))) "
            "ORDER BY m.sent_at DESC,c.chat_id LIMIT ?",
            (now_text, limit),
        ).fetchall()
        result = []
        for chat_id, listing_id, source_message_id, sent_at in rows:
            listing = listings.get(listing_id)
            if listing is None or listing.id != listing_id or not listing.enabled:
                continue
            try:
                message_at = datetime.fromisoformat(sent_at)
                if message_at.tzinfo is None or message_at.utcoffset() is None:
                    continue
                message_at = message_at.astimezone(UTC)
            except (TypeError, ValueError):
                continue
            age = now_utc - message_at
            if message_at <= bootstrapped_at or age < timedelta(0) or age > max_age:
                continue
            result.append({
                "chat_id": chat_id, "listing_id": listing_id,
                "source_message_id": source_message_id,
                "requires_fresh_verification": True,
            })
        if result:
            LOGGER.info("unanswered_inbound_candidates count=%d", len(result))
        return result

    def unknown_followup_candidates(
        self, *, now: datetime, listings: dict,
        settle_seconds: int = 120, max_age_seconds: int = 21600,
    ) -> list[dict[str, object]]:
        """Select old unknown attempts for exact-thread reconciliation only."""
        if now.tzinfo is None or now.utcoffset() is None:
            raise ValueError("now must be timezone-aware")
        if type(settle_seconds) is not int or settle_seconds < 0:
            raise ValueError("settle_seconds must be non-negative")
        if type(max_age_seconds) is not int or max_age_seconds <= settle_seconds:
            raise ValueError("max_age_seconds must exceed settle_seconds")
        now_utc = now.astimezone(UTC)
        rows = self.db.execute(
            "SELECT o.chat_id,o.source_message_id,c.listing_id,o.attempted_at_utc "
            "FROM autonomous_outbox o JOIN chats c ON c.chat_id=o.chat_id "
            "JOIN conversation_followup_attempts a ON a.chat_id=o.chat_id "
            "JOIN followup_plans p ON p.chat_id=o.chat_id AND p.outbound_message_id=o.source_message_id "
            "WHERE o.kind='followup' AND o.status='unknown' AND o.sent_message_id IS NULL "
            "AND a.status='unknown' AND p.status='cancelled' "
            "AND c.last_observed_message_id=o.source_message_id "
            "ORDER BY o.attempted_at_utc,o.chat_id LIMIT 100"
        ).fetchall()
        result = []
        for chat_id, source_id, listing_id, attempted_at in rows:
            listing = listings.get(listing_id)
            if listing is None or listing.id != listing_id or not listing.enabled or not listing.follow_up_enabled:
                continue
            try:
                attempted = datetime.fromisoformat(attempted_at)
                if attempted.tzinfo is None or attempted.utcoffset() is None:
                    continue
                age = (now_utc - attempted.astimezone(UTC)).total_seconds()
            except (TypeError, ValueError):
                continue
            if settle_seconds <= age <= max_age_seconds:
                result.append({
                    "chat_id": chat_id, "outbound_message_id": source_id,
                    "listing_id": listing_id, "requires_fresh_verification": True,
                })
        return result

    def reconcile_unknown_followup(self, chat: Chat, *, now: datetime | None = None) -> str:
        """Resolve an unknown one-click follow-up from a complete live thread.

        A visible exact body reconciles to sent. If the full verified history
        proves the body is absent and the price reply remains the latest message,
        re-arm that same durable item for one safe attempt.
        """
        if chat.history_complete is not True or not chat.messages:
            return "incomplete_history"
        now = now or datetime.now(UTC)
        if now.tzinfo is None or now.utcoffset() is None:
            raise ValueError("now must be timezone-aware")
        latest = chat.messages[-1]
        row = self.db.execute(
            "SELECT o.id,o.source_message_id,o.body,o.attempted_at_utc,o.status "
            "FROM autonomous_outbox o JOIN conversation_followup_attempts a "
            "ON a.chat_id=o.chat_id WHERE o.chat_id=? AND o.kind='followup' "
            "AND o.status='unknown' AND o.sent_message_id IS NULL AND a.status='unknown'",
            (chat.chat_id,),
        ).fetchone()
        if not row:
            return "no_unknown_attempt"
        item_id, source_id, body, attempted_at, _status = row
        try:
            attempted = datetime.fromisoformat(attempted_at)
            if attempted.tzinfo is None or attempted.utcoffset() is None:
                return "invalid_attempt_time"
            age = (now.astimezone(UTC) - attempted.astimezone(UTC)).total_seconds()
        except (TypeError, ValueError):
            return "invalid_attempt_time"
        if age < 120 or age > 21600:
            return "attempt_outside_reconciliation_window"
        body_key = " ".join(str(body).split())
        visible = [
            message for message in chat.messages
            if message.direction == "out" and " ".join(message.text.split()) == body_key
        ]
        if len(visible) > 1:
            return "multiple_visible_matches"
        if len(visible) == 1:
            return "sent" if self.reconcile_unknown_autonomous_send(
                int(item_id), sent_message_id=visible[0].message_id,
            ) else "reconcile_race"
        if latest.direction != "out" or latest.message_id != source_id:
            return "newer_message_prevents_retry"
        with self.db:
            current = self.db.execute(
                "SELECT status FROM autonomous_outbox WHERE id=?",
                (item_id,),
            ).fetchone()
            attempt = self.db.execute(
                "SELECT status FROM conversation_followup_attempts WHERE chat_id=? AND source_message_id=?",
                (chat.chat_id, source_id),
            ).fetchone()
            if not current or current[0] != "unknown" or not attempt or attempt[0] != "unknown":
                return "reconcile_race"
            self.db.execute(
                "UPDATE autonomous_outbox SET status='pending',attempted_at_utc=NULL,"
                "confirmed_at_utc=NULL,sent_message_id=NULL WHERE id=? AND status='unknown'",
                (item_id,),
            )
            self.db.execute(
                "DELETE FROM conversation_followup_attempts WHERE chat_id=? "
                "AND source_message_id=? AND status='unknown'",
                (chat.chat_id, source_id),
            )
            self.db.execute(
                "UPDATE followup_plans SET status='pending',scheduled_at_utc=? "
                "WHERE chat_id=? AND outbound_message_id=? AND status='cancelled'",
                (now.astimezone(UTC).isoformat(), chat.chat_id, source_id),
            )
        return "rearmed_not_visible"

    def followup_draft(self, chat_id: str, outbound_message_id: str) -> dict[str, object] | None:
        """Return an explicitly requested active review draft, never an approved send."""
        row = self.db.execute(
            "SELECT d.text,d.created_at_utc FROM followup_drafts d JOIN followup_plans p "
            "ON p.chat_id=d.chat_id AND p.outbound_message_id=d.outbound_message_id "
            "JOIN chats c ON c.chat_id=p.chat_id "
            "WHERE d.chat_id=? AND d.outbound_message_id=? AND p.status='pending' "
            "AND c.listing_id=p.listing_id AND c.last_observed_message_id=p.outbound_message_id",
            (chat_id, outbound_message_id),
        ).fetchone()
        return {"text": row[0], "created_at_utc": row[1], "status": "needs_review"} if row else None

    def save_followup_draft(self, *, chat_id: str, outbound_message_id: str,
                            listing_id: str, now: datetime, text: str) -> bool:
        """Save a review-only draft for a due, still-pending plan, once."""
        if now.tzinfo is None or now.utcoffset() is None:
            raise ValueError("now must be timezone-aware")
        if not isinstance(text, str) or not text.strip():
            raise ValueError("draft text required")
        now_utc = now.astimezone(UTC).isoformat()
        with self.db:
            cursor = self.db.execute(
                "INSERT OR IGNORE INTO followup_drafts(chat_id,outbound_message_id,text,created_at_utc) "
                "SELECT chat_id,outbound_message_id,?,? FROM followup_plans "
                "WHERE chat_id=? AND outbound_message_id=? AND listing_id=? "
                "AND status='pending' AND scheduled_at_utc<=? "
                "AND EXISTS(SELECT 1 FROM chats c WHERE c.chat_id=followup_plans.chat_id "
                "AND c.listing_id=followup_plans.listing_id AND c.last_observed_message_id=followup_plans.outbound_message_id)",
                (text, now_utc, chat_id, outbound_message_id, listing_id, now_utc),
            )
            return cursor.rowcount == 1

    def begin_test_send(self, chat_id: str, body: str) -> str:
        """Persist a one-shot test-send attempt before the browser click.

        Only the body digest is stored. An interrupted 'sending' attempt becomes
        'unknown' on the next Store open and must never be retried automatically.
        """
        if not isinstance(chat_id, str) or not chat_id:
            raise ValueError("test chat ID required")
        if not isinstance(body, str) or not body.strip():
            raise ValueError("test message body required")
        attempt_id = uuid.uuid4().hex
        digest = hashlib.sha256(body.encode("utf-8")).hexdigest()
        now = utc_now()
        with self.db:
            self.db.execute(
                "INSERT INTO test_send_attempts(attempt_id,chat_id,body_sha256,status,created_at_utc,attempted_at_utc) "
                "VALUES(?,?,?,'sending',?,?)",
                (attempt_id, chat_id, digest, now, now),
            )
        return attempt_id

    def finish_test_send(self, attempt_id: str, *, confirmed: bool) -> bool:
        """Mark visible UI confirmation as sent; every ambiguous result is unknown."""
        if type(confirmed) is not bool:
            raise ValueError("confirmed must be boolean")
        status = "sent" if confirmed else "unknown"
        now = utc_now()
        with self.db:
            cursor = self.db.execute(
                "UPDATE test_send_attempts SET status=?,confirmed_at_utc=? "
                "WHERE attempt_id=? AND status='sending'",
                (status, now if confirmed else None, attempt_id),
            )
            return cursor.rowcount == 1

    def test_send_attempt(self, attempt_id: str) -> dict[str, str] | None:
        row = self.db.execute(
            "SELECT attempt_id,chat_id,status,created_at_utc,attempted_at_utc,confirmed_at_utc "
            "FROM test_send_attempts WHERE attempt_id=?",
            (attempt_id,),
        ).fetchone()
        if not row:
            return None
        keys = ("attempt_id", "chat_id", "status", "created_at_utc", "attempted_at_utc", "confirmed_at_utc")
        return dict(zip(keys, row))

    def reserve_autonomous_send(
        self, *, chat_id: str, source_message_id: str, kind: str, body: str
    ) -> dict[str, object]:
        """Persist one immutable send body per source message before UI action."""
        import hashlib

        if kind not in {"reply", "followup"} or not body.strip() or len(body) > 2000:
            raise ValueError("invalid autonomous send candidate")
        source = self.db.execute(
            "SELECT direction,text FROM messages WHERE chat_id=? AND message_id=?",
            (chat_id, source_message_id),
        ).fetchone()
        expected = "in" if kind == "reply" else "out"
        if not source or source[0] != expected:
            raise ValueError("autonomous send source message direction does not match")
        digest = hashlib.sha256(body.encode("utf-8")).hexdigest()
        source_digest = hashlib.sha256(source[1].encode("utf-8")).hexdigest()
        now = utc_now()
        with self.db:
            if kind == "followup" and self.db.execute(
                "SELECT COUNT(*) FROM conversation_followup_attempts a "
                "JOIN messages m ON m.chat_id=a.chat_id AND m.message_id=a.source_message_id "
                "WHERE a.chat_id=? AND m.sent_at>COALESCE((SELECT MAX(sent_at) FROM messages "
                "WHERE chat_id=? AND direction='in'),'0001')", (chat_id, chat_id),
            ).fetchone()[0] >= 5:
                from .guards import OperationBlocked

                raise OperationBlocked("The five follow-up attempts for this silence period are used.")
            self.db.execute(
                "INSERT OR IGNORE INTO autonomous_outbox"
                "(chat_id,source_message_id,kind,body,body_sha256,source_sha256,status,created_at_utc) "
                "VALUES (?,?,?,?,?,?,'pending',?)",
                (chat_id, source_message_id, kind, body, digest, source_digest, now),
            )
        row = self.db.execute(
            "SELECT id,chat_id,source_message_id,kind,body,body_sha256,source_sha256,status "
            "FROM autonomous_outbox WHERE chat_id=? AND source_message_id=? AND kind=?",
            (chat_id, source_message_id, kind),
        ).fetchone()
        if not row:
            raise RuntimeError("autonomous outbox reservation was not persisted")
        keys = ("id", "chat_id", "source_message_id", "kind", "body", "body_sha256", "source_sha256", "status")
        item = dict(zip(keys, row))
        if item["source_sha256"] != source_digest:
            if item["status"] == "pending":
                with self.db:
                    self.db.execute(
                        "UPDATE autonomous_outbox SET status='cancelled' WHERE id=? AND status='pending'",
                        (item["id"],),
                    )
                item["status"] = "cancelled"
            return item
        if item["body_sha256"] != digest:
            raise RuntimeError("an existing outbox body differs for this source message")
        return item

    def reserve_chat_welcome(self, *, chat_id: str, listing_id: str, body: str) -> dict[str, object]:
        """Reserve one welcome for a verified Avito-created empty chat."""
        import hashlib

        if not chat_id or not listing_id or not body.strip() or len(body) > 2000:
            raise ValueError("invalid chat welcome candidate")
        chat = self.db.execute(
            "SELECT listing_id FROM chats WHERE chat_id=?", (chat_id,)
        ).fetchone()
        if not chat or chat[0] != listing_id:
            raise ValueError("chat welcome route does not match stored chat")
        if self.db.execute(
            "SELECT 1 FROM messages WHERE chat_id=? LIMIT 1", (chat_id,)
        ).fetchone():
            raise ValueError("chat welcome is only valid before any conversation message")
        digest = hashlib.sha256(body.encode("utf-8")).hexdigest()
        with self.db:
            self.db.execute(
                "INSERT OR IGNORE INTO chat_welcome_outbox"
                "(chat_id,listing_id,trigger_kind,body,body_sha256,status,created_at_utc) "
                "VALUES(?,?,'empty_chat_created',?,?,'pending',?)",
                (chat_id, listing_id, body, digest, utc_now()),
            )
        row = self.db.execute(
            "SELECT id,chat_id,listing_id,trigger_kind,body,body_sha256,status "
            "FROM chat_welcome_outbox WHERE chat_id=?", (chat_id,)
        ).fetchone()
        if not row:
            raise RuntimeError("chat welcome reservation was not persisted")
        keys = ("id", "chat_id", "listing_id", "trigger_kind", "body", "body_sha256", "status")
        item = dict(zip(keys, row))
        if item["listing_id"] != listing_id or item["body_sha256"] != digest:
            raise RuntimeError("an existing chat welcome differs from the verified route or body")
        return item

    def begin_chat_welcome(self, item_id: int) -> bool:
        with self.db:
            cursor = self.db.execute(
                "UPDATE chat_welcome_outbox SET status='sending',attempted_at_utc=? "
                "WHERE id=? AND status='pending'",
                (utc_now(), item_id),
            )
            return cursor.rowcount == 1

    def finish_chat_welcome(
        self, item_id: int, *, confirmed: bool, sent_message_id: str | None = None,
    ) -> bool:
        status = "sent" if confirmed else "unknown"
        with self.db:
            cursor = self.db.execute(
                "UPDATE chat_welcome_outbox SET status=?,confirmed_at_utc=?,sent_message_id=? "
                "WHERE id=? AND status='sending'",
                (status, utc_now() if confirmed else None, sent_message_id, item_id),
            )
            return cursor.rowcount == 1

    def begin_autonomous_send(self, item_id: int) -> bool:
        now = utc_now()
        with self.db:
            item = self.db.execute(
                "SELECT chat_id,source_message_id,kind FROM autonomous_outbox "
                "WHERE id=? AND status='pending'",
                (item_id,),
            ).fetchone()
            if not item:
                return False
            chat_id, source_message_id, kind = item
            if kind == "followup":
                inserted = self.db.execute(
                    "INSERT OR IGNORE INTO conversation_followup_attempts"
                    "(chat_id,source_message_id,status,attempted_at_utc) "
                    "VALUES(?,?,'sending',?)",
                    (chat_id, source_message_id, now),
                )
                if inserted.rowcount != 1:
                    return False
            cursor = self.db.execute(
                "UPDATE autonomous_outbox SET status='sending',attempted_at_utc=? "
                "WHERE id=? AND status='pending'",
                (now, item_id),
            )
            if cursor.rowcount != 1 and kind == "followup":
                self.db.execute(
                    "DELETE FROM conversation_followup_attempts "
                    "WHERE chat_id=? AND source_message_id=? AND status='sending'",
                    (chat_id, source_message_id),
                )
        return cursor.rowcount == 1

    def autonomous_send_item(
        self, *, chat_id: str, source_message_id: str, kind: str
    ) -> dict[str, object] | None:
        row = self.db.execute(
            "SELECT id,chat_id,source_message_id,kind,body,body_sha256,status "
            "FROM autonomous_outbox WHERE chat_id=? AND source_message_id=? AND kind=?",
            (chat_id, source_message_id, kind),
        ).fetchone()
        if not row:
            return None
        keys = ("id", "chat_id", "source_message_id", "kind", "body", "body_sha256", "status")
        return dict(zip(keys, row))

    def cancel_stale_autonomous_composer_draft(
        self, *, chat_id: str, latest_source_message_id: str, body: str,
    ) -> bool:
        """Cancel a worker-owned pending draft only when its source is no longer latest."""
        row = self.db.execute(
            "SELECT id,status FROM autonomous_outbox WHERE chat_id=? AND body=? "
            "AND source_message_id<>? AND status IN ('pending','cancelled') LIMIT 1",
            (chat_id, body, latest_source_message_id),
        ).fetchone()
        if not row:
            return False
        item_id, status = row
        if status == "pending":
            with self.db:
                self.db.execute(
                    "UPDATE autonomous_outbox SET status='cancelled' "
                    "WHERE id=? AND status='pending'", (item_id,),
                )
        return True

    def autonomous_generation_retry(
        self, *, chat_id: str, source_message_id: str, now: datetime | None = None
    ) -> dict[str, object] | None:
        """Return retry metadata for one exact, still-current inbound message."""
        now = now or datetime.now(UTC)
        if now.tzinfo is None or now.utcoffset() is None:
            raise ValueError("now must be timezone-aware")
        now_utc = now.astimezone(UTC).isoformat()
        with self.db:
            row = self.db.execute(
                "SELECT r.chat_id,r.source_message_id,r.listing_id,r.status,r.attempt_count,"
                "r.created_at_utc,r.updated_at_utc,r.next_attempt_at_utc,r.expires_at_utc,"
                "r.last_error_type,c.last_observed_message_id,c.listing_id "
                "FROM autonomous_generation_retries r JOIN chats c ON c.chat_id=r.chat_id "
                "WHERE r.chat_id=? AND r.source_message_id=?",
                (chat_id, source_message_id),
            ).fetchone()
            if not row or row[3] != "pending":
                return None
            if row[8] <= now_utc:
                self.db.execute(
                    "UPDATE autonomous_generation_retries SET status='exhausted',"
                    "next_attempt_at_utc=NULL,updated_at_utc=? "
                    "WHERE chat_id=? AND source_message_id=? AND status='pending'",
                    (now_utc, chat_id, source_message_id),
                )
                return None
            if row[10] != source_message_id or row[11] != row[2]:
                self.db.execute(
                    "UPDATE autonomous_generation_retries SET status='cancelled',"
                    "next_attempt_at_utc=NULL,updated_at_utc=? "
                    "WHERE chat_id=? AND source_message_id=? AND status='pending'",
                    (now_utc, chat_id, source_message_id),
                )
                return None
        keys = (
            "chat_id", "source_message_id", "listing_id", "status", "attempt_count",
            "created_at_utc", "updated_at_utc", "next_attempt_at_utc", "expires_at_utc",
            "last_error_type",
        )
        return dict(zip(keys, row[:10]))

    def cancel_stale_autonomous_generation_retries(
        self, *, chat_id: str, latest_message_id: str, now: datetime | None = None
    ) -> int:
        """Cancel retries when a newer stable message supersedes their source."""
        now = now or datetime.now(UTC)
        if now.tzinfo is None or now.utcoffset() is None:
            raise ValueError("now must be timezone-aware")
        with self.db:
            return self.db.execute(
                "UPDATE autonomous_generation_retries SET status='cancelled',"
                "next_attempt_at_utc=NULL,updated_at_utc=? "
                "WHERE chat_id=? AND status='pending' AND source_message_id<>?",
                (now.astimezone(UTC).isoformat(), chat_id, latest_message_id),
            ).rowcount

    def schedule_autonomous_generation_retry(
        self,
        *,
        chat_id: str,
        source_message_id: str,
        listing_id: str,
        now: datetime,
        error_type: str,
        retry_delay_seconds: int = 120,
        retry_ttl_seconds: int = 21600,
        max_attempts: int = 5,
    ) -> dict[str, object]:
        """Persist a bounded generation retry; this never retries an Avito click."""
        if now.tzinfo is None or now.utcoffset() is None:
            raise ValueError("now must be timezone-aware")
        if retry_delay_seconds < 1 or retry_ttl_seconds < 1 or max_attempts < 1:
            raise ValueError("retry settings must be positive")
        now_utc = now.astimezone(UTC)
        now_text = now_utc.isoformat()
        safe_error = error_type if error_type.isidentifier() else "ProviderExecutionError"
        with self.db:
            existing = self.db.execute(
                "SELECT status,attempt_count,created_at_utc,expires_at_utc "
                "FROM autonomous_generation_retries WHERE chat_id=? AND source_message_id=?",
                (chat_id, source_message_id),
            ).fetchone()
            if existing and existing[0] != "pending":
                return {"status": existing[0], "attempt_count": existing[1], "next_attempt_at_utc": None}
            if existing:
                attempt_count = int(existing[1]) + 1
                created_at = existing[2]
                expires_at = existing[3]
            else:
                attempt_count = 1
                created_at = now_text
                expires_at = (now_utc + timedelta(seconds=retry_ttl_seconds)).isoformat()
            if attempt_count >= max_attempts or expires_at <= now_text:
                status = "exhausted"
                next_at = None
            else:
                status = "pending"
                delay = retry_delay_seconds if attempt_count == 1 else min(
                    retry_delay_seconds * (2 ** (attempt_count - 1)), 900
                )
                next_at = (now_utc + timedelta(seconds=delay)).isoformat()
            self.db.execute(
                "INSERT INTO autonomous_generation_retries"
                "(chat_id,source_message_id,listing_id,status,attempt_count,created_at_utc,"
                "updated_at_utc,next_attempt_at_utc,expires_at_utc,last_error_type) "
                "VALUES (?,?,?,?,?,?,?,?,?,?) "
                "ON CONFLICT(chat_id,source_message_id) DO UPDATE SET "
                "listing_id=excluded.listing_id,status=excluded.status,"
                "attempt_count=excluded.attempt_count,updated_at_utc=excluded.updated_at_utc,"
                "next_attempt_at_utc=excluded.next_attempt_at_utc,"
                "last_error_type=excluded.last_error_type",
                (chat_id, source_message_id, listing_id, status, attempt_count, created_at,
                 now_text, next_at, expires_at, safe_error),
            )
        return {"status": status, "attempt_count": attempt_count, "next_attempt_at_utc": next_at}

    def due_autonomous_generation_retries(
        self, *, now: datetime, listings: dict, limit: int = 100
    ) -> list[dict[str, object]]:
        """Force fresh verification of exact chats whose generation retry is due."""
        if now.tzinfo is None or now.utcoffset() is None:
            raise ValueError("now must be timezone-aware")
        now_text = now.astimezone(UTC).isoformat()
        with self.db:
            self.db.execute(
                "UPDATE autonomous_generation_retries SET status='exhausted',"
                "next_attempt_at_utc=NULL,updated_at_utc=? "
                "WHERE status='pending' AND expires_at_utc<=?",
                (now_text, now_text),
            )
            self.db.execute(
                "UPDATE autonomous_generation_retries SET status='cancelled',"
                "next_attempt_at_utc=NULL,updated_at_utc=? WHERE status='pending' AND NOT EXISTS("
                "SELECT 1 FROM chats c WHERE c.chat_id=autonomous_generation_retries.chat_id "
                "AND c.listing_id=autonomous_generation_retries.listing_id "
                "AND c.last_observed_message_id=autonomous_generation_retries.source_message_id)",
                (now_text,),
            )
        rows = self.db.execute(
            "SELECT chat_id,source_message_id,listing_id,attempt_count,next_attempt_at_utc "
            "FROM autonomous_generation_retries WHERE status='pending' "
            "AND next_attempt_at_utc<=? AND expires_at_utc>? "
            "ORDER BY next_attempt_at_utc,chat_id LIMIT ?",
            (now_text, now_text, limit),
        ).fetchall()
        result = []
        for chat_id, source_id, listing_id, attempts, due_at in rows:
            listing = listings.get(listing_id)
            if listing is None or listing.id != listing_id or not listing.enabled:
                continue
            result.append({
                "chat_id": chat_id,
                "source_message_id": source_id,
                "listing_id": listing_id,
                "attempt_count": attempts,
                "next_attempt_at_utc": due_at,
                "requires_fresh_verification": True,
            })
        return result

    def finish_autonomous_generation_retry(
        self, *, chat_id: str, source_message_id: str, status: str = "completed",
        now: datetime | None = None,
    ) -> bool:
        """Close a generation retry after send or a deterministic refusal."""
        if status not in {"completed", "cancelled", "exhausted"}:
            raise ValueError("invalid terminal generation retry status")
        now = now or datetime.now(UTC)
        if now.tzinfo is None or now.utcoffset() is None:
            raise ValueError("now must be timezone-aware")
        with self.db:
            cursor = self.db.execute(
                "UPDATE autonomous_generation_retries SET status=?,next_attempt_at_utc=NULL,"
                "updated_at_utc=? WHERE chat_id=? AND source_message_id=? AND status='pending'",
                (status, now.astimezone(UTC).isoformat(), chat_id, source_message_id),
            )
        return cursor.rowcount == 1

    def _enqueue_telegram_reply(self, chat_id: str, source_message_id: str,
                                kind: str, body: str, now: str) -> None:
        subscribers = self.db.execute(
            "SELECT telegram_chat_id FROM telegram_subscribers WHERE active=1"
        ).fetchall()
        if not subscribers:
            return
        self.db.execute(
            "INSERT OR IGNORE INTO telegram_reply_outbox"
            "(chat_id,source_message_id,kind,body,status,created_at_utc) "
            "VALUES (?,?,?,?, 'pending',?)",
            (chat_id, source_message_id, kind, body, now),
        )
        row = self.db.execute(
            "SELECT id FROM telegram_reply_outbox "
            "WHERE chat_id=? AND source_message_id=? AND kind=?",
            (chat_id, source_message_id, kind),
        ).fetchone()
        for (recipient,) in subscribers:
            self.db.execute(
                "INSERT OR IGNORE INTO telegram_reply_deliveries"
                "(reply_id,telegram_chat_id,status,created_at_utc) "
                "VALUES (?,?,'pending',?)",
                (row[0], recipient, now),
            )

    def finish_autonomous_send(
        self, item_id: int, *, confirmed: bool, sent_message_id: str | None = None
    ) -> bool:
        now = utc_now()
        status = "sent" if confirmed else "unknown"
        if confirmed and (not isinstance(sent_message_id, str) or not sent_message_id):
            raise ValueError("a confirmed autonomous send requires its visible message ID")
        with self.db:
            item = self.db.execute(
                "SELECT chat_id,source_message_id,kind FROM autonomous_outbox "
                "WHERE id=? AND status='sending'",
                (item_id,),
            ).fetchone()
            if not item:
                return False
            cursor = self.db.execute(
                "UPDATE autonomous_outbox SET status=?,confirmed_at_utc=?,sent_message_id=? "
                "WHERE id=? AND status='sending'",
                (status, now if confirmed else None, sent_message_id if confirmed else None, item_id),
            )
            if cursor.rowcount == 1 and item[2] == "followup":
                attempt_status = "sent" if confirmed else "unknown"
                self.db.execute(
                    "UPDATE conversation_followup_attempts SET status=?,confirmed_at_utc=?,sent_message_id=? "
                    "WHERE chat_id=? AND source_message_id=? AND status='sending'",
                    (attempt_status, now if confirmed else None,
                     sent_message_id if confirmed else None, item[0], item[1]),
                )
            if confirmed and cursor.rowcount == 1:
                row = self.db.execute(
                    "SELECT chat_id,source_message_id,kind,body "
                    "FROM autonomous_outbox WHERE id=?", (item_id,)
                ).fetchone()
                self._enqueue_telegram_reply(*row, now)
        return cursor.rowcount == 1

    def reconcile_unknown_autonomous_send(
        self, item_id: int, *, sent_message_id: str
    ) -> bool:
        """Record fresh visible evidence for a previously unknown one-click send."""
        if not isinstance(sent_message_id, str) or not sent_message_id.strip():
            raise ValueError("a reconciled send requires a visible stable message ID")
        now = utc_now()
        with self.db:
            item = self.db.execute(
                "SELECT chat_id,source_message_id,kind FROM autonomous_outbox "
                "WHERE id=? AND status='unknown' AND sent_message_id IS NULL",
                (item_id,),
            ).fetchone()
            if not item:
                return False
            cursor = self.db.execute(
                "UPDATE autonomous_outbox SET status='sent',confirmed_at_utc=?,sent_message_id=? "
                "WHERE id=? AND status='unknown' AND sent_message_id IS NULL",
                (now, sent_message_id, item_id),
            )
            if cursor.rowcount == 1 and item[2] == "followup":
                self.db.execute(
                    "UPDATE conversation_followup_attempts SET status='sent',confirmed_at_utc=?,sent_message_id=? "
                    "WHERE chat_id=? AND source_message_id=? AND status='unknown'",
                    (now, sent_message_id, item[0], item[1]),
                )
            if cursor.rowcount == 1:
                row = self.db.execute(
                    "SELECT chat_id,source_message_id,kind,body "
                    "FROM autonomous_outbox WHERE id=?", (item_id,)
                ).fetchone()
                self._enqueue_telegram_reply(*row, now)
        return cursor.rowcount == 1

    def close(self) -> None:
        if self.db is not None:
            self.db.close()
            self.db = None
        if self._lock_fd is not None:
            os.close(self._lock_fd)
            self._lock_fd = None

    @property
    def bootstrapped(self) -> bool:
        return (
            self.db.execute("SELECT 1 FROM meta WHERE key='bootstrapped'").fetchone()
            is not None
        )

    def ingest(self, chats: list[Chat], *, bootstrap: bool = False) -> dict[str, int]:
        """Seed historical state first; create tasks only for future incoming messages."""
        if not self.bootstrapped and not bootstrap:
            raise RuntimeError(
                "First run must be bootstrap: otherwise old messages might be treated as new leads"
            )
        if bootstrap and self.bootstrapped:
            raise RuntimeError(
                "Already bootstrapped; rerunning could hide new messages"
            )
        if len({c.chat_id for c in chats}) != len(chats):
            raise ValueError("Duplicate chat IDs from adapter")
        now = utc_now()
        new_messages = tasks = 0
        with self.db:
            for chat in chats:
                previous = self.db.execute(
                    "SELECT listing_id FROM chats WHERE chat_id=?", (chat.chat_id,)
                ).fetchone()
                if previous is not None and previous[0] != chat.listing_id:
                    self.db.execute(
                        "DELETE FROM conversation_sales_state WHERE chat_id=?", (chat.chat_id,)
                    )
                self.db.execute(
                    "INSERT INTO chats(chat_id,title,listing_id,observed_at,peer_name) VALUES (?,?,?,?,?) "
                    "ON CONFLICT(chat_id) DO UPDATE SET title=excluded.title, listing_id=excluded.listing_id, observed_at=excluded.observed_at, peer_name=excluded.peer_name",
                    (chat.chat_id, chat.title, chat.listing_id, now, chat.peer_name),
                )
                self.db.execute(
                    "UPDATE chats SET last_observed_message_id=? WHERE chat_id=?",
                    (chat.messages[-1].message_id if chat.messages else None, chat.chat_id),
                )
                if not bootstrap and chat.messages:
                    latest_message_id = chat.messages[-1].message_id
                    cancelled = self.db.execute(
                        "UPDATE followup_plans SET status='cancelled' "
                        "WHERE chat_id=? AND status='pending' AND outbound_message_id<>?",
                        (chat.chat_id, latest_message_id),
                    ).rowcount
                    stale_followups = self.db.execute(
                        "UPDATE autonomous_outbox SET status='cancelled' "
                        "WHERE chat_id=? AND kind='followup' AND status='pending' "
                        "AND source_message_id<>?",
                        (chat.chat_id, latest_message_id),
                    ).rowcount
                    stale_replies = self.db.execute(
                        "UPDATE autonomous_outbox SET status='cancelled' "
                        "WHERE chat_id=? AND kind='reply' AND status='pending' "
                        "AND source_message_id<>?",
                        (chat.chat_id, latest_message_id),
                    ).rowcount
                    if cancelled or stale_followups or stale_replies:
                        LOGGER.info(
                            "stale_outbox_cancelled plans=%d replies=%d followups=%d",
                            cancelled, stale_replies, stale_followups,
                        )
                fresh_ids: set[str] = set()
                for msg in chat.messages:
                    cursor = self.db.execute(
                        "INSERT OR IGNORE INTO messages(chat_id,message_id,direction,text,sent_at,observed_at) VALUES (?,?,?,?,?,?)",
                        (
                            chat.chat_id,
                            msg.message_id,
                            msg.direction,
                            msg.text,
                            msg.at,
                            now,
                        ),
                    )
                    if cursor.rowcount == 1:
                        new_messages += 1
                        fresh_ids.add(msg.message_id)
                        if not bootstrap and msg.direction == "in":
                            try:
                                msg_at = datetime.fromisoformat(msg.at.replace("Z", "+00:00"))
                                age = datetime.now(UTC) - msg_at.astimezone(UTC)
                            except (TypeError, ValueError):
                                age = None
                            if age is not None and timedelta(0) <= age <= timedelta(hours=6):
                                key = hashlib.sha256(
                                    f"avito:{chat.chat_id}:{msg.message_id}".encode("utf-8")
                                ).hexdigest()
                                self.db.execute(
                                    "INSERT OR IGNORE INTO telegram_notification_outbox"
                                    "(chat_id,source_message_id,idempotency_key,status,created_at_utc) "
                                    "VALUES (?,?,?,'pending',?)",
                                    (chat.chat_id, msg.message_id, key, now),
                                )
                            cancelled = self.db.execute(
                                "UPDATE followup_plans SET status='cancelled' WHERE chat_id=? AND status='pending'",
                                (chat.chat_id,),
                            ).rowcount
                            if cancelled:
                                self.db.execute(
                                    "UPDATE autonomous_outbox SET status='cancelled' "
                                    "WHERE chat_id=? AND kind='followup' AND status='pending'",
                                    (chat.chat_id,),
                                )
                                LOGGER.info("followup_plan_cancelled count=%d reason=buyer_message",
                                            cancelled)
                            for contact_type, contact_value in extract_contacts(msg.text):
                                self.db.execute(
                                    "INSERT OR IGNORE INTO telegram_contact_outbox"
                                    "(chat_id,source_message_id,contact_type,contact_value,status,created_at_utc) "
                                    "VALUES (?,?,?,?, 'pending',?)",
                                    (chat.chat_id, msg.message_id, contact_type, contact_value, now),
                                )
                    else:
                        previous_message = self.db.execute(
                            "SELECT text,sent_at FROM messages WHERE chat_id=? AND message_id=?",
                            (chat.chat_id, msg.message_id),
                        ).fetchone()
                        if previous_message and (
                            previous_message[0] != msg.text or previous_message[1] != msg.at
                        ):
                            # Preserve Avito's stable ID while refreshing an edit.
                            # A pending reply whose source text changed is cancelled
                            # by the outbox source digest before any UI click.
                            self.db.execute(
                                "UPDATE messages SET text=?,sent_at=? WHERE chat_id=? AND message_id=?",
                                (msg.text, msg.at, chat.chat_id, msg.message_id),
                            )
                # If our latest observed message is outbound, do not propose a reply.
                if not bootstrap and chat.messages:
                    last = chat.messages[-1]
                    if last.direction == "in" and last.message_id in fresh_ids:
                        self.db.execute(
                            "INSERT OR IGNORE INTO drafts(chat_id,source_message_id,text,status,created_at) VALUES (?,?,NULL,'needs_review',?)",
                            (chat.chat_id, last.message_id, now),
                        )
                        tasks += 1
            if bootstrap:
                self.db.execute(
                    "INSERT INTO meta(key,value) VALUES ('bootstrapped',?)", (now,)
                )
            self.db.execute(
                "INSERT INTO events(at,kind,detail) VALUES (?,?,?)",
                (
                    now,
                    "bootstrap" if bootstrap else "poll",
                    f"chats={len(chats)} new_messages={new_messages} tasks={tasks}",
                ),
            )
        return {
            "chats": len(chats),
            "new_messages": new_messages,
            "review_tasks": tasks,
        }

    def tasks(self) -> list[dict[str, object]]:
        rows = self.db.execute(
            "SELECT id, chat_id, source_message_id, status FROM drafts ORDER BY id DESC LIMIT 50"
        ).fetchall()
        return [
            dict(zip(("id", "chat_id", "source_message_id", "status"), row))
            for row in rows
        ]

    def pending_telegram_notifications(self, limit: int = 20) -> list[dict[str, object]]:
        rows = self.db.execute(
            "SELECT n.id,n.chat_id,n.source_message_id,n.idempotency_key,"
            "r.reason AS manual_review_reason,c.peer_name,c.title AS listing_title,"
            "(SELECT COUNT(*) FROM telegram_notification_outbox n2 "
            " WHERE n2.chat_id=n.chat_id AND n2.id<=n.id) AS notification_number "
            "FROM telegram_notification_outbox n JOIN chats c ON c.chat_id=n.chat_id "
            "LEFT JOIN telegram_manual_reviews r "
            "ON r.chat_id=n.chat_id AND r.source_message_id=n.source_message_id "
            "WHERE n.status='pending' ORDER BY n.id LIMIT ?", (limit,)
        ).fetchall()
        keys = ("id", "chat_id", "source_message_id", "idempotency_key",
                "manual_review_reason", "peer_name", "listing_title",
                "notification_number")
        return [dict(zip(keys, row)) for row in rows]

    def mark_telegram_manual_review(self, *, chat_id: str, source_message_id: str,
                                    reason: str) -> None:
        if not chat_id or not source_message_id or not reason or len(reason) > 160:
            raise ValueError("invalid manual review marker")
        with self.db:
            self.db.execute(
                "INSERT OR IGNORE INTO telegram_manual_reviews"
                "(chat_id,source_message_id,reason,created_at_utc) VALUES (?,?,?,?)",
                (chat_id, source_message_id, reason, utc_now()),
            )

    def telegram_update_offset(self) -> int:
        row = self.db.execute("SELECT value FROM meta WHERE key='telegram_update_offset'").fetchone()
        if not row:
            return 0
        try:
            return int(row[0])
        except (TypeError, ValueError):
            LOGGER.warning("telegram_update_offset_invalid resetting_to_zero=1")
            self.save_telegram_update_offset(0)
            return 0

    def save_telegram_update_offset(self, offset: int) -> None:
        with self.db:
            self.db.execute(
                "INSERT INTO meta(key,value) VALUES ('telegram_update_offset',?) "
                "ON CONFLICT(key) DO UPDATE SET value=excluded.value", (str(offset),)
            )

    def enqueue_telegram_ack(self, update_id: int, chat_id: str, body: str) -> None:
        if type(update_id) is not int or update_id < 0 or not chat_id or len(chat_id) > 80:
            raise ValueError("invalid Telegram update acknowledgement")
        if not isinstance(body, str) or not body.strip() or len(body) > 1000:
            raise ValueError("invalid Telegram acknowledgement body")
        with self.db:
            self.db.execute(
                "INSERT OR IGNORE INTO telegram_ack_outbox "
                "(update_id,telegram_chat_id,body,status,created_at_utc) "
                "VALUES (?,?,?,'pending',?)",
                (update_id, chat_id, body, utc_now()),
            )

    def pending_telegram_acks(self, limit: int = 20) -> list[dict[str, object]]:
        rows = self.db.execute(
            "SELECT update_id,telegram_chat_id,body FROM telegram_ack_outbox "
            "WHERE status='pending' ORDER BY update_id LIMIT ?", (limit,)
        ).fetchall()
        keys = ("update_id", "telegram_chat_id", "body")
        return [dict(zip(keys, row)) for row in rows]

    def begin_telegram_ack(self, update_id: int) -> bool:
        with self.db:
            cur = self.db.execute(
                "UPDATE telegram_ack_outbox SET status='sending',attempted_at_utc=? "
                "WHERE update_id=? AND status='pending'", (utc_now(), update_id)
            )
        return cur.rowcount == 1

    def finish_telegram_ack(self, update_id: int, *, sent: bool) -> bool:
        now = utc_now()
        with self.db:
            cur = self.db.execute(
                "UPDATE telegram_ack_outbox SET status=?,sent_at_utc=? "
                "WHERE update_id=? AND status='sending'",
                ("sent" if sent else "unknown", now if sent else None, update_id),
            )
        return cur.rowcount == 1

    def set_telegram_subscriber(self, chat_id: str, *, active: bool) -> None:
        if not chat_id or len(chat_id) > 80:
            raise ValueError("invalid Telegram private chat ID")
        with self.db:
            self.db.execute(
                "INSERT INTO telegram_subscribers(telegram_chat_id,active,updated_at_utc) "
                "VALUES (?,?,?) ON CONFLICT(telegram_chat_id) DO UPDATE SET "
                "active=excluded.active,updated_at_utc=excluded.updated_at_utc",
                (chat_id, int(active), utc_now()),
            )

    def active_telegram_subscribers(self) -> list[str]:
        rows = self.db.execute(
            "SELECT telegram_chat_id FROM telegram_subscribers WHERE active=1 ORDER BY telegram_chat_id"
        ).fetchall()
        return [row[0] for row in rows]

    def pending_telegram_deliveries(self, notification_id: int) -> list[str]:
        subscribers = self.active_telegram_subscribers()
        with self.db:
            for recipient in subscribers:
                self.db.execute(
                    "INSERT OR IGNORE INTO telegram_notification_deliveries "
                    "(notification_id,telegram_chat_id,status,created_at_utc) VALUES (?,?,'pending',?)",
                    (notification_id, recipient, utc_now()),
                )
        rows = self.db.execute(
            "SELECT telegram_chat_id FROM telegram_notification_deliveries "
            "WHERE notification_id=? AND status='pending' ORDER BY telegram_chat_id",
            (notification_id,),
        ).fetchall()
        return [row[0] for row in rows]

    def begin_telegram_delivery(self, notification_id: int, recipient: str) -> bool:
        with self.db:
            cur = self.db.execute(
                "UPDATE telegram_notification_deliveries SET status='sending',attempted_at_utc=? "
                "WHERE notification_id=? AND telegram_chat_id=? AND status='pending'",
                (utc_now(), notification_id, recipient),
            )
        return cur.rowcount == 1

    def finish_telegram_delivery(self, notification_id: int, recipient: str, *, sent: bool) -> bool:
        now = utc_now()
        with self.db:
            cur = self.db.execute(
                "UPDATE telegram_notification_deliveries SET status=?,sent_at_utc=? "
                "WHERE notification_id=? AND telegram_chat_id=? AND status='sending'",
                ("sent" if sent else "unknown", now if sent else None, notification_id, recipient),
            )
            self.db.execute(
                "UPDATE telegram_notification_outbox SET status='sent',sent_at_utc=? WHERE id=? "
                "AND NOT EXISTS (SELECT 1 FROM telegram_notification_deliveries "
                "WHERE notification_id=? AND status<>'sent')",
                (now, notification_id, notification_id),
            )
        return cur.rowcount == 1

    def pending_telegram_reply_notifications(self, limit: int = 20) -> list[dict[str, object]]:
        rows = self.db.execute(
            "SELECT r.id,r.chat_id,r.source_message_id,r.kind,r.body,c.peer_name,"
            "c.title AS listing_title FROM telegram_reply_outbox r "
            "JOIN chats c ON c.chat_id=r.chat_id WHERE r.status='pending' "
            "ORDER BY r.id LIMIT ?", (limit,)
        ).fetchall()
        keys = ("id", "chat_id", "source_message_id", "kind", "body",
                "peer_name", "listing_title")
        return [dict(zip(keys, row)) for row in rows]

    def pending_telegram_reply_deliveries(self, reply_id: int) -> list[str]:
        rows = self.db.execute(
            "SELECT telegram_chat_id FROM telegram_reply_deliveries "
            "WHERE reply_id=? AND status='pending' ORDER BY telegram_chat_id",
            (reply_id,),
        ).fetchall()
        return [row[0] for row in rows]

    def begin_telegram_reply_delivery(self, reply_id: int, recipient: str) -> bool:
        with self.db:
            cur = self.db.execute(
                "UPDATE telegram_reply_deliveries SET status='sending',attempted_at_utc=? "
                "WHERE reply_id=? AND telegram_chat_id=? AND status='pending'",
                (utc_now(), reply_id, recipient),
            )
        return cur.rowcount == 1

    def finish_telegram_reply_delivery(
        self, reply_id: int, recipient: str, *, sent: bool
    ) -> bool:
        now = utc_now()
        with self.db:
            cur = self.db.execute(
                "UPDATE telegram_reply_deliveries SET status=?,sent_at_utc=? "
                "WHERE reply_id=? AND telegram_chat_id=? AND status='sending'",
                ("sent" if sent else "unknown", now if sent else None, reply_id, recipient),
            )
            self.db.execute(
                "UPDATE telegram_reply_outbox SET status='done' WHERE id=? "
                "AND NOT EXISTS (SELECT 1 FROM telegram_reply_deliveries "
                "WHERE reply_id=? AND status IN ('pending','sending'))",
                (reply_id, reply_id),
            )
        return cur.rowcount == 1

    def pending_telegram_contact_notifications(
        self, limit: int = 20
    ) -> list[dict[str, object]]:
        rows = self.db.execute(
            "SELECT x.id,x.chat_id,x.source_message_id,x.contact_type,x.contact_value,"
            "c.peer_name,c.title AS listing_title,"
            "(SELECT COUNT(*) FROM telegram_notification_outbox n2 "
            " WHERE n2.chat_id=x.chat_id AND n2.id<=(SELECT n.id "
            " FROM telegram_notification_outbox n WHERE n.chat_id=x.chat_id "
            " AND n.source_message_id=x.source_message_id)) AS notification_number "
            "FROM telegram_contact_outbox x JOIN chats c ON c.chat_id=x.chat_id "
            "WHERE x.status='pending' ORDER BY x.id LIMIT ?", (limit,)
        ).fetchall()
        keys = ("id", "chat_id", "source_message_id", "contact_type",
                "contact_value", "peer_name", "listing_title",
                "notification_number")
        return [dict(zip(keys, row)) for row in rows]

    def pending_telegram_contact_deliveries(self, contact_id: int) -> list[str]:
        now = utc_now()
        with self.db:
            for recipient in self.active_telegram_subscribers():
                self.db.execute(
                    "INSERT OR IGNORE INTO telegram_contact_deliveries"
                    "(contact_id,telegram_chat_id,status,created_at_utc) "
                    "VALUES (?,?,'pending',?)", (contact_id, recipient, now),
                )
        rows = self.db.execute(
            "SELECT telegram_chat_id FROM telegram_contact_deliveries "
            "WHERE contact_id=? AND status='pending' ORDER BY telegram_chat_id",
            (contact_id,),
        ).fetchall()
        return [row[0] for row in rows]

    def begin_telegram_contact_delivery(self, contact_id: int, recipient: str) -> bool:
        with self.db:
            cur = self.db.execute(
                "UPDATE telegram_contact_deliveries SET status='sending',attempted_at_utc=? "
                "WHERE contact_id=? AND telegram_chat_id=? AND status='pending'",
                (utc_now(), contact_id, recipient),
            )
        return cur.rowcount == 1

    def finish_telegram_contact_delivery(
        self, contact_id: int, recipient: str, *, sent: bool
    ) -> bool:
        now = utc_now()
        with self.db:
            cur = self.db.execute(
                "UPDATE telegram_contact_deliveries SET status=?,sent_at_utc=? "
                "WHERE contact_id=? AND telegram_chat_id=? AND status='sending'",
                ("sent" if sent else "unknown", now if sent else None, contact_id, recipient),
            )
            self.db.execute(
                "UPDATE telegram_contact_outbox SET status='done' WHERE id=? "
                "AND NOT EXISTS (SELECT 1 FROM telegram_contact_deliveries "
                "WHERE contact_id=? AND status IN ('pending','sending'))",
                (contact_id, contact_id),
            )
        return cur.rowcount == 1

    def begin_telegram_notification(self, item_id: int) -> bool:
        with self.db:
            cur = self.db.execute(
                "UPDATE telegram_notification_outbox SET status='sending',attempted_at_utc=? "
                "WHERE id=? AND status='pending'", (utc_now(), item_id)
            )
        return cur.rowcount == 1

    def finish_telegram_notification(self, item_id: int, *, sent: bool) -> bool:
        now = utc_now()
        with self.db:
            cur = self.db.execute(
                "UPDATE telegram_notification_outbox SET status=?,sent_at_utc=? "
                "WHERE id=? AND status='sending'",
                ("sent" if sent else "unknown", now if sent else None, item_id),
            )
        return cur.rowcount == 1

    @property
    def channel_list_bootstrapped(self) -> bool:
        return self.db.execute(
            "SELECT 1 FROM meta WHERE key='channel_list_bootstrapped'"
        ).fetchone() is not None

    def observe_channels(self, rows, *, bootstrap: bool = False) -> dict[str, int]:
        """Persist stable channel IDs only; new means newly observed in visible rows."""
        if not self.channel_list_bootstrapped and not bootstrap:
            raise RuntimeError("Run list-bootstrap once before periodic channel scans")
        if bootstrap and self.channel_list_bootstrapped:
            raise RuntimeError("Channel-list bootstrap has already been performed")
        ids = [row.channel_id for row in rows]
        if len(ids) != len(set(ids)):
            raise ValueError("duplicate channel IDs in list snapshot")
        now = utc_now()
        new_channels = 0
        unread_signals = 0
        with self.db:
            for row in rows:
                existing = self.db.execute(
                    "SELECT preview_at,incoming_unread FROM observed_channels WHERE channel_id=?",
                    (row.channel_id,),
                ).fetchone()
                cursor = self.db.execute(
                    "INSERT OR IGNORE INTO observed_channels "
                    "(channel_id,first_seen_at,last_seen_at,peer_title_present,item_title_present,"
                    "preview_present,preview_at,read_state,last_sender,incoming_unread,item_title) "
                    "VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                    (
                        row.channel_id, now, now, int(row.peer_title_present),
                        int(row.item_title_present), int(row.preview_present), row.preview_at,
                        None if row.read_state is None else int(row.read_state), row.last_sender,
                        int(row.incoming_unread), row.item_title,
                    ),
                )
                if cursor.rowcount:
                    new_channels += 0 if bootstrap else 1
                    if not bootstrap and row.incoming_unread:
                        unread_signals += 1
                else:
                    was_unread = bool(existing[1]) if existing else False
                    preview_changed = bool(
                        existing and row.preview_at and row.preview_at != existing[0]
                    )
                    if not bootstrap and row.incoming_unread and (
                        not was_unread or preview_changed
                    ):
                        unread_signals += 1
                    self.db.execute(
                        "UPDATE observed_channels SET last_seen_at=?, peer_title_present=?, "
                        "item_title_present=?, preview_present=?, preview_at=?, read_state=?, last_sender=?, incoming_unread=?, item_title=? "
                        "WHERE channel_id=?",
                        (
                            now, int(row.peer_title_present), int(row.item_title_present),
                            int(row.preview_present), row.preview_at,
                            None if row.read_state is None else int(row.read_state), row.last_sender,
                            int(row.incoming_unread),
                            row.item_title,
                            row.channel_id,
                        ),
                    )
            if bootstrap:
                self.db.execute(
                    "INSERT INTO meta(key,value) VALUES ('channel_list_bootstrapped',?)", (now,)
                )
            self.db.execute(
                "INSERT INTO events(at,kind,detail) VALUES (?,?,?)",
                (now, "channel_list_bootstrap" if bootstrap else "channel_list_poll",
                 f"visible_rows={len(rows)} newly_observed_channels={new_channels} "
                 f"unread_activity_signals={unread_signals}"),
            )
        return {
            "visible_rows": len(rows),
            "newly_observed_channels": new_channels,
            "unread_activity_signals": unread_signals,
        }

    def channel_listing_route(self, chat_id: str) -> dict[str, str] | None:
        row = self.db.execute(
            "SELECT listing_id,display_title,normalized_title,status,observed_at_utc "
            "FROM channel_listing_routes WHERE chat_id=?",
            (chat_id,),
        ).fetchone()
        if row is None:
            return None
        return dict(zip(("listing_id", "display_title", "normalized_title", "status", "observed_at_utc"), row))

    def listing_route_needs_refresh(
        self, chat_id: str, current_title: str | None, *, max_age_days: int = 30
    ) -> bool:
        """Refresh absent, changed, unknown-title or stale channel mappings."""
        from .listing_config import normalize_listing_title

        cached = self.channel_listing_route(chat_id)
        current = normalize_listing_title(current_title)
        if cached is None:
            return True
        if current and cached["normalized_title"] != current:
            return True
        try:
            observed = datetime.fromisoformat(cached["observed_at_utc"])
        except ValueError:
            return True
        age = datetime.now(UTC) - observed.astimezone(UTC)
        return age.days >= max_age_days

    def save_channel_listing_route(
        self, *, chat_id: str, listing_id: str | None, display_title: str,
        status: str,
    ) -> None:
        """Persist a verified UI title and its unique internal route, if any."""
        from .listing_config import normalize_listing_title

        if not isinstance(chat_id, str) or not chat_id:
            raise ValueError("channel ID required")
        normalized = normalize_listing_title(display_title)
        if not normalized and status not in {"manual_review", "ambiguous"}:
            raise ValueError("a verified display title is required")
        if status not in {"matched", "disabled", "manual_review", "ambiguous"}:
            raise ValueError("invalid listing route status")
        if status in {"manual_review", "ambiguous"} and listing_id is not None:
            raise ValueError("unresolved listing routes cannot retain a profile ID")
        if status in {"matched", "disabled"} and not listing_id:
            raise ValueError("matched listing route requires an internal profile ID")
        with self.db:
            previous = self.db.execute(
                "SELECT listing_id,status FROM channel_listing_routes WHERE chat_id=?",
                (chat_id,),
            ).fetchone()
            if previous is not None and (previous[0] != listing_id or previous[1] != status):
                self.db.execute(
                    "DELETE FROM conversation_sales_state WHERE chat_id=?", (chat_id,)
                )
            if status != "matched":
                self.db.execute(
                    "DELETE FROM conversation_sales_state WHERE chat_id=?", (chat_id,)
                )
            self.db.execute(
                "INSERT INTO channel_listing_routes(chat_id,listing_id,display_title,normalized_title,status,observed_at_utc) "
                "VALUES(?,?,?,?,?,?) ON CONFLICT(chat_id) DO UPDATE SET listing_id=excluded.listing_id, "
                "display_title=excluded.display_title,normalized_title=excluded.normalized_title, "
                "status=excluded.status,observed_at_utc=excluded.observed_at_utc",
                (chat_id, listing_id, display_title.strip(), normalized, status, utc_now()),
            )

    def channel_listing_routes(self, *, unresolved_only: bool = False) -> list[dict[str, str | None]]:
        """List route metadata for the local review queue; no message text."""
        where = "WHERE status IN ('disabled','manual_review','ambiguous')" if unresolved_only else ""
        rows = self.db.execute(
            "SELECT chat_id,listing_id,display_title,status,observed_at_utc "
            f"FROM channel_listing_routes {where} ORDER BY observed_at_utc DESC LIMIT 500"
        ).fetchall()
        keys = ("chat_id", "listing_id", "display_title", "status", "observed_at_utc")
        return [dict(zip(keys, row)) for row in rows]
