"""Normalized, site-independent message contracts.

The future live adapter must provide stable chat and message IDs. If a
reliable direction or identity cannot be established, fail closed.
"""
from dataclasses import dataclass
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


@dataclass(frozen=True)
class Chat:
    chat_id: str
    title: str
    messages: tuple[Message, ...]
    listing_id: str = ""

    def __post_init__(self) -> None:
        if not self.chat_id:
            raise ValueError("Stable chat_id required")
        if len(set(m.message_id for m in self.messages)) != len(self.messages):
            raise ValueError("Duplicate message IDs in chat snapshot")

