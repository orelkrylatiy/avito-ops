"""Normalized, site-independent message contracts.

The future live adapter must provide stable chat and message IDs. If a
reliable direction or identity cannot be established, fail closed.
"""

from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Literal

Direction = Literal["in", "out"]


@dataclass(frozen=True)
class Message:
    message_id: str
    direction: Direction
    text: str
    at: str = ""

    def __post_init__(self) -> None:
        if not self.message_id or self.direction not in ("in", "out"):
            raise ValueError("A stable message_id and verified direction are required")
        if not self.text.strip():
            raise ValueError("Empty messages are not ingested")
        if not isinstance(self.at, str):
            raise ValueError("Message timestamp must be an ISO string or empty")
        if self.at:
            try:
                parsed = datetime.fromisoformat(self.at)
            except ValueError as exc:
                raise ValueError("Message timestamp must be ISO 8601") from exc
            if parsed.tzinfo is None or parsed.utcoffset() is None:
                raise ValueError("Message timestamp must have an explicit timezone")
            object.__setattr__(self, "at", parsed.astimezone(UTC).isoformat())


@dataclass(frozen=True)
class Chat:
    chat_id: str
    title: str
    messages: tuple[Message, ...]
    listing_id: str = ""
    peer_name: str = ""
    platform_event: str = ""
    preview_at: str = ""
    preview_read_state: bool | None = None
    history_complete: bool = False

    def __post_init__(self) -> None:
        if not self.chat_id:
            raise ValueError("Stable chat_id required")
        if not isinstance(self.peer_name, str) or len(self.peer_name) > 160:
            raise ValueError("Peer name metadata is malformed")
        if len({m.message_id for m in self.messages}) != len(self.messages):
            raise ValueError("Duplicate message IDs in chat snapshot")
