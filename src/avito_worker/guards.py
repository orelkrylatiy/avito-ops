"""Safety boundaries. Real-browser writes are not enabled in the skeleton."""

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


def guarded_send(*_args: object, **_kwargs: object) -> None:
    raise OperationBlocked(
        "Message sending is not implemented. Inspect live UI and add a single-use outbox with manual approval first."
    )
