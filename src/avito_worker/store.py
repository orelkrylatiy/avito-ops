"""Local durable inbox, draft queue and audit. No automatic outbound sends."""
import os
import sqlite3
from datetime import datetime, timezone
from pathlib import Path

from .models import Chat


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


SCHEMA = """
CREATE TABLE IF NOT EXISTS meta (
    key TEXT PRIMARY KEY, value TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS chats (
    chat_id TEXT PRIMARY KEY,
    title TEXT NOT NULL,
    listing_id TEXT NOT NULL,
    observed_at TEXT NOT NULL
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
CREATE INDEX IF NOT EXISTS drafts_status_idx ON drafts(status, id);
"""


class Store:
    def __init__(self, path: str | Path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        if os.name == "posix":
            os.chmod(self.path.parent, 0o700)
        if not self.path.exists():
            fd = os.open(self.path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
            os.close(fd)
        self.db = sqlite3.connect(str(self.path), timeout=10)
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.execute("PRAGMA foreign_keys=ON")
        self.db.execute("PRAGMA busy_timeout=10000")
        self.db.executescript(SCHEMA)

    def close(self) -> None:
        self.db.close()

    @property
    def bootstrapped(self) -> bool:
        return self.db.execute("SELECT 1 FROM meta WHERE key='bootstrapped'").fetchone() is not None

    def ingest(self, chats: list[Chat], *, bootstrap: bool = False) -> dict[str, int]:
        """Seed historical state first; create tasks only for future incoming messages."""
        if not self.bootstrapped and not bootstrap:
            raise RuntimeError("First run must be bootstrap: otherwise old messages might be treated as new leads")
        if bootstrap and self.bootstrapped:
            raise RuntimeError("Already bootstrapped; rerunning could hide new messages")
        if len({c.chat_id for c in chats}) != len(chats):
            raise ValueError("Duplicate chat IDs from adapter")
        now = utc_now()
        new_messages = tasks = 0
        with self.db:
            for chat in chats:
                self.db.execute(
                    "INSERT INTO chats(chat_id,title,listing_id,observed_at) VALUES (?,?,?,?) "
                    "ON CONFLICT(chat_id) DO UPDATE SET title=excluded.title, listing_id=excluded.listing_id, observed_at=excluded.observed_at",
                    (chat.chat_id, chat.title, chat.listing_id, now),
                )
                fresh_ids: set[str] = set()
                for msg in chat.messages:
                    cursor = self.db.execute(
                        "INSERT OR IGNORE INTO messages(chat_id,message_id,direction,text,sent_at,observed_at) VALUES (?,?,?,?,?,?)",
                        (chat.chat_id, msg.message_id, msg.direction, msg.text, msg.at, now),
                    )
                    if cursor.rowcount == 1:
                        new_messages += 1
                        fresh_ids.add(msg.message_id)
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
                self.db.execute("INSERT INTO meta(key,value) VALUES ('bootstrapped',?)", (now,))
            self.db.execute(
                "INSERT INTO events(at,kind,detail) VALUES (?,?,?)",
                (now, "bootstrap" if bootstrap else "poll", f"chats={len(chats)} new_messages={new_messages} tasks={tasks}"),
            )
        return {"chats": len(chats), "new_messages": new_messages, "review_tasks": tasks}

    def tasks(self) -> list[dict[str, object]]:
        rows = self.db.execute(
            "SELECT id, chat_id, source_message_id, status FROM drafts ORDER BY id DESC LIMIT 50"
        ).fetchall()
        return [dict(zip(("id", "chat_id", "source_message_id", "status"), row)) for row in rows]

