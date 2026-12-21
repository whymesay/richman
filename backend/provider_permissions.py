"""Small in-process permission and quota circuit breakers for upstream providers.

Provider plans are not exposed consistently by their APIs.  The reliable signal is
the response to the capability we are about to use.  Once an upstream rejects a
capability, remember that result for the lifetime of the provider instance so a
free key does not receive the same 403 on every refresh.
"""

from __future__ import annotations

from dataclasses import dataclass
from threading import Lock
from time import monotonic


class ProviderPermissionDenied(ValueError):
    """The configured credential cannot use this provider capability."""


@dataclass(frozen=True)
class PermissionBlock:
    until: float
    status: int


class PermissionGate:
    """Per-provider-instance circuit breaker keyed by a logical capability."""

    DENIED_SECONDS = 6 * 60 * 60
    RATE_LIMIT_SECONDS = 60

    def __init__(self) -> None:
        self._blocked: dict[str, PermissionBlock] = {}
        self._lock = Lock()

    def allowed(self, capability: str, *, now: float | None = None) -> bool:
        current = monotonic() if now is None else now
        with self._lock:
            block = self._blocked.get(capability)
            if block is None or current >= block.until:
                if block is not None:
                    self._blocked.pop(capability, None)
                return True
            return False

    def ensure(self, capability: str) -> None:
        if not self.allowed(capability):
            raise ProviderPermissionDenied(capability)

    def block(self, capability: str, status: int, *, retry_after: float | None = None) -> None:
        seconds = self.RATE_LIMIT_SECONDS if status == 429 else self.DENIED_SECONDS
        if retry_after is not None and retry_after >= 0:
            seconds = max(seconds, retry_after)
        with self._lock:
            self._blocked[capability] = PermissionBlock(monotonic() + seconds, status)

    def success(self, capability: str) -> None:
        with self._lock:
            self._blocked.pop(capability, None)

    def blocked_status(self, capability: str) -> int | None:
        with self._lock:
            block = self._blocked.get(capability)
            if block is None or monotonic() >= block.until:
                return None
            return block.status


def response_retry_after(response: object) -> float | None:
    headers = getattr(response, "headers", None)
    if headers is None:
        return None
    try:
        value = headers.get("Retry-After")
        return float(value) if value is not None else None
    except (TypeError, ValueError):
        return None


def permission_message(payload: object) -> str:
    if not isinstance(payload, dict):
        return ""
    return " ".join(str(payload.get(key, "")) for key in ("Information", "Note", "Error Message", "error", "message")).lower()


def is_permission_message(message: str) -> bool:
    return any(word in message for word in ("premium", "subscription", "permission", "entitlement", "api key", "unauthorized", "forbidden"))


def is_rate_limit_message(message: str) -> bool:
    return any(word in message for word in ("rate limit", "call frequency", "requests per", "too many requests", "request limited", "quota"))
