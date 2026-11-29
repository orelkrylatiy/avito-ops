"""Metadata-only notification preview; no Telegram transport is enabled."""

from __future__ import annotations

from collections.abc import Sequence


def telegram_dry_run(tasks: Sequence[dict[str, object]]) -> dict[str, object]:
    """Summarize pending review tasks without exposing IDs or message content."""
    pending = sum(task.get("status") == "needs_review" for task in tasks)
    return {
        "mode": "dry-run",
        "pending_review_tasks": pending,
        "telegram_transport": "disabled",
        "sent": 0,
    }
