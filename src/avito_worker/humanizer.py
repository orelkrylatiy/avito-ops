"""Humanizer Framework adapter, restricted to explicit offline dry-runs."""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any


def run_fixture_dry_run(path: str | Path) -> dict[str, Any]:
    """Generate from a synthetic fixture using a local MockProvider only.

    This adapter has no live-provider selection and never contacts Avito,
    Telegram, or a model service. It returns metadata only, not message text.
    """
    # Framework diagnostics are disabled here to avoid writing to a global
    # telemetry path. The CLI emits a bounded metadata-only result instead.
    os.environ["HUMANIZER_TELEMETRY"] = "0"
    from humanizer_framework import (
        CommunicationFramework,
        CommunicationRequest,
        Message,
        MockProvider,
    )

    payload = json.loads(Path(path).read_text(encoding="utf-8"))
    if not isinstance(payload, dict) or set(payload) != {"conversation", "mock_output"}:
        raise ValueError(
            "Humanizer fixture must contain only conversation and mock_output"
        )
    conversation = payload["conversation"]
    mock_output = payload["mock_output"]
    if (
        not isinstance(conversation, list)
        or not conversation
        or not isinstance(mock_output, str)
        or not mock_output.strip()
    ):
        raise ValueError("Humanizer fixture has invalid synthetic conversation data")
    messages = []
    for item in conversation:
        if (
            not isinstance(item, dict)
            or set(item) != {"role", "content"}
            or item["role"] not in {"user", "assistant"}
            or not isinstance(item["content"], str)
            or not item["content"].strip()
        ):
            raise ValueError("Humanizer fixture contains an invalid message")
        messages.append(Message(role=item["role"], content=item["content"]))

    request = CommunicationRequest(
        channel="avito",
        domain="marketplace",
        message_type="chat_reply",
        language="ru",
        profile="synthetic-dry-run",
        conversation=messages,
        business_rules=[
            "Это синтетический dry-run. Не утверждай факты о реальных услугах.",
            "Не добавляй контакты, цены, расписание или обещания.",
        ],
    )
    provider = MockProvider(mock_output)
    framework = CommunicationFramework(
        provider=provider,
        provider_attempts=1,
        retry_delay_seconds=0,
    )
    result = framework.generate(request)
    return {
        "status": "ok" if result.valid else "rejected",
        "mode": "dry-run",
        "provider": provider.name,
        "provider_calls": len(provider.calls),
        "text_chars": len(result),
        "rewritten": result.rewritten,
        "issue_codes": [issue.code for issue in result.issues],
        "sent": False,
    }
