"""Safety boundaries for browser observation and explicitly approved test sends."""

import hashlib
import hmac
from urllib.parse import urlparse


class ReconRequired(RuntimeError):
    """Live site behavior requires verified observation and fixture tests."""


class HumanRequired(RuntimeError):
    """Login, CAPTCHA, MFA or account verification must be completed manually."""


class OperationBlocked(RuntimeError):
    """Potentially irreversible operation refused."""


def cdp_endpoint(value: str) -> str:
    parsed = urlparse(value)
    if (
        parsed.scheme != "http"
        or parsed.hostname != "127.0.0.1"
        or parsed.username
        or parsed.password
        or parsed.path not in ("", "/")
        or parsed.query
        or parsed.fragment
        or not parsed.port
    ):
        raise ValueError(
            "CDP must be http://127.0.0.1:PORT (use a private SSH tunnel on VPS)"
        )
    return value.rstrip("/")


def guarded_send(
    *,
    target_chat_id: str,
    allowlisted_chat_id: str,
    visible_chat_id: str,
    expected_account_name: str,
    account_verified: bool,
    body: str,
    reviewed_body: str,
    confirmation: str,
) -> None:
    """Authorize one manually confirmed test send to an allowlisted chat.

    This is a preflight guard, not a transport. The caller must persist a
    one-shot attempt before clicking and must never retry an uncertain click.
    Production/AI sends remain outside this test-only path.
    """
    if (
        not isinstance(target_chat_id, str)
        or not target_chat_id
        or not target_chat_id.isascii()
        or len(target_chat_id) > 200
    ):
        raise OperationBlocked("A valid specific test conversation is required")
    if (
        not isinstance(allowlisted_chat_id, str)
        or not allowlisted_chat_id
        or not hmac.compare_digest(target_chat_id, allowlisted_chat_id)
    ):
        raise OperationBlocked("The requested conversation is not the configured test-chat allowlist")
    if (
        not isinstance(visible_chat_id, str)
        or not hmac.compare_digest(target_chat_id, visible_chat_id)
    ):
        raise OperationBlocked("The visible conversation does not match the requested target")
    if not isinstance(expected_account_name, str) or not expected_account_name.strip():
        raise HumanRequired("Configure the expected Avito seller account name")
    if account_verified is not True:
        raise HumanRequired("The visible Avito seller account is not verified")
    if not isinstance(body, str) or not body.strip() or len(body) > 2000:
        raise OperationBlocked("Test message must contain 1..2000 characters")
    if any(ord(char) < 32 and char not in "\n\r\t" for char in body):
        raise OperationBlocked("Test message contains unsupported control characters")
    if not isinstance(reviewed_body, str):
        raise OperationBlocked("The reviewed message body is missing")
    body_hash = hashlib.sha256(body.encode("utf-8")).hexdigest()
    reviewed_hash = hashlib.sha256(reviewed_body.encode("utf-8")).hexdigest()
    if not hmac.compare_digest(body_hash, reviewed_hash):
        raise OperationBlocked("Message changed after human review")
    required_confirmation = f"SEND {target_chat_id}"
    if not isinstance(confirmation, str) or not hmac.compare_digest(
        confirmation, required_confirmation
    ):
        raise OperationBlocked("Explicit one-time send confirmation did not match the target")
