"""VAPID-backed Web Push delivery for personal alerts.

Keys are generated once per local research database and kept in a 0600 sidecar file.
Subscriptions contain only browser push endpoint material. No market or portfolio data
is sent until a notification is actually delivered.
"""

from __future__ import annotations

import base64
import json
import logging
import os
from dataclasses import dataclass
from datetime import UTC, datetime
from hashlib import sha256
from pathlib import Path
from typing import Any
from collections.abc import Callable

from py_vapid import Vapid
from pywebpush import WebPushException, webpush

from .research_store import ResearchStore

logger = logging.getLogger("uvicorn.error.richman.web_push")


def _b64(value: bytes) -> str:
    return base64.urlsafe_b64encode(value).rstrip(b"=").decode("ascii")


def _raw_public_key(vapid: Vapid) -> str:
    numbers = vapid.public_key.public_numbers()
    raw = b"\x04" + numbers.x.to_bytes(32, "big") + numbers.y.to_bytes(32, "big")
    return _b64(raw)


def _raw_private_key(vapid: Vapid) -> str:
    value = vapid.private_key.private_numbers().private_value
    return _b64(value.to_bytes(32, "big"))


def _vapid_file(store: ResearchStore) -> Path | None:
    configured = os.getenv("RICHMAN_WEB_PUSH_VAPID_FILE", "").strip()
    if configured:
        return Path(configured).expanduser()
    if store.path is None:
        return None
    return Path(f"{store.path}.vapid")


def _load_or_create_vapid(store: ResearchStore) -> tuple[Vapid, str]:
    configured = os.getenv("RICHMAN_WEB_PUSH_VAPID_PRIVATE_KEY", "").strip()
    if configured:
        path = Path(configured).expanduser()
        vapid = Vapid.from_file(str(path)) if path.is_file() else Vapid.from_string(configured)
        return vapid, _raw_public_key(vapid)

    path = _vapid_file(store)
    if path is not None and path.exists():
        try:
            values = json.loads(path.read_text())
            vapid = Vapid.from_string(values["privateKey"])
            if values.get("publicKey") == _raw_public_key(vapid):
                return vapid, values["publicKey"]
        except (OSError, KeyError, TypeError, ValueError, json.JSONDecodeError):
            logger.warning("Ignoring an invalid Web Push VAPID sidecar")

    vapid = Vapid()
    vapid.generate_keys()
    public_key = _raw_public_key(vapid)
    if path is not None:
        try:
            path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            path.write_text(json.dumps({"privateKey": _raw_private_key(vapid), "publicKey": public_key}))
            os.chmod(path, 0o600)
        except OSError:
            logger.warning("Could not persist Web Push VAPID sidecar, using an ephemeral key")
    return vapid, public_key


@dataclass(frozen=True)
class WebPushConfig:
    vapid: Vapid
    public_key: str
    subject: str

    @property
    def enabled(self) -> bool:
        return bool(self.public_key)


def config_for(store: ResearchStore) -> WebPushConfig:
    vapid, public_key = _load_or_create_vapid(store)
    subject = os.getenv("RICHMAN_WEB_PUSH_SUBJECT", "mailto:richman@localhost").strip()
    return WebPushConfig(vapid=vapid, public_key=public_key, subject=subject)


@dataclass(frozen=True)
class PushDelivery:
    subscription_id: str
    sent: bool
    gone: bool = False
    error: str | None = None


class WebPushService:
    def __init__(self, store: ResearchStore, config: WebPushConfig | None = None):
        self.store = store
        self.config = config or config_for(store)

    @property
    def enabled(self) -> bool:
        return self.config.enabled

    @property
    def public_key(self) -> str:
        return self.config.public_key

    def save_subscription(self, data: dict[str, Any]) -> str:
        endpoint = str(data.get("endpoint", ""))
        keys = data.get("keys")
        if not endpoint or not isinstance(keys, dict) or not keys.get("p256dh") or not keys.get("auth"):
            raise ValueError("invalid_push_subscription")
        return self.store.save_push_subscription({
            "endpoint": endpoint,
            "expirationTime": data.get("expirationTime"),
            "keys": {"p256dh": str(keys["p256dh"]), "auth": str(keys["auth"])},
        })

    def delete_subscription(self, endpoint: str) -> bool:
        return self.store.delete_push_subscription(endpoint)

    def registration(self, endpoint: str, keys: dict[str, str]) -> tuple[bool, bool]:
        return self.store.push_registration(endpoint, keys)

    def count(self) -> int:
        return self.store.push_subscription_count()

    def status(self) -> dict[str, Any]:
        return self.store.push_subscription_status()

    def purge_failed_subscriptions(self) -> int:
        return self.store.purge_failed_push_subscriptions()

    def deliver(self, subscription: dict[str, Any], payload: dict[str, Any], *, ttl: int) -> PushDelivery:
        """Send without mutating subscriptions belonging to a different notification channel."""
        endpoint = str(subscription.get("endpoint", ""))
        subscription_id = sha256(endpoint.encode()).hexdigest()
        try:
            webpush(
                subscription_info=subscription,
                data=json.dumps(payload, ensure_ascii=False),
                vapid_private_key=self.config.vapid,
                vapid_claims={"sub": self.config.subject},
                ttl=ttl,
                timeout=10,
            )
            return PushDelivery(subscription_id, True)
        except WebPushException as error:
            gone = error.status_code in (404, 410)
            return PushDelivery(subscription_id, False, gone=gone, error=str(error)[:500])
        except Exception as error:  # pragma: no cover - provider/network specific
            return PushDelivery(subscription_id, False, error=str(error)[:500])

    def send(self, subscription: dict[str, Any], payload: dict[str, Any]) -> PushDelivery:
        result = self.deliver(subscription, payload, ttl=3600)
        if result.gone:
            self.store.delete_push_subscription(subscription["endpoint"])
        else:
            self.store.mark_push_subscription(result.subscription_id, result.error)
        return result

    def market_registered(self, endpoint: str, keys: dict[str, str]) -> tuple[bool, bool]:
        with self.store.connect() as db:
            row = db.execute("SELECT data, failed FROM market_push_subscription WHERE id = ?",
                             (sha256(endpoint.encode()).hexdigest(),)).fetchone()
        if row is None or json.loads(row[0])["keys"] != keys:
            return False, False
        return True, bool(row[1])

    def send_all(self, payload: dict[str, Any]) -> list[PushDelivery]:
        return [self.send(subscription, payload) for subscription in self.store.push_subscriptions()]

    def send_test(self) -> list[PushDelivery]:
        now = datetime.now(UTC).isoformat(timespec="seconds")
        return self.send_all({
            "kind": "test",
            "title": "Richman · Web Push 测试",
            "body": f"Web Push 已连通。测试时间 {now}。点击通知返回自动驾驶。",
            "url": "/autopilot",
        })


def _fresh_priority(dashboard: Any) -> list[Any]:
    fresh_ids = {item.instrumentId for item in dashboard.actions if item.dataStatus == "fresh"}
    return [item for item in dashboard.notifications
            if item.level == "priority" and any(instrument_id in fresh_ids for instrument_id in item.instrumentIds)]


def _deliver_autopilot_changes(
    engine: Any, service: WebPushService, dashboard_factory: Callable[[Any], Any], previous_revision: int | None,
) -> int | None:
    """Baseline each preference change and never replay signals from a muted period."""
    if not service.count():
        return None
    revision, saved = service.store.autopilot_preferences()
    if saved and not saved.get("notifyBrowser", True):
        return None
    dashboard = dashboard_factory(engine)
    if (dashboard.dataMode != "live" or not dashboard.preferences.notifyBrowser
            or dashboard.preferences.revision != revision):
        return None
    for item in _fresh_priority(dashboard):
        fingerprint = f"{item.id}:{item.action}"
        if service.store.push_event_seen(fingerprint):
            continue
        if previous_revision != revision:
            service.store.record_push_event(fingerprint)
            continue
        # A slow read can overlap a change to the saved notification preference.
        if service.store.autopilot_preferences()[0] != revision:
            return None
        deliveries = service.send_all({
            "kind": item.kind,
            "title": "Richman · 研究提醒",
            "body": "有新的优先线索，请打开终端复核。",
            "url": "/autopilot",
            "notificationId": sha256(fingerprint.encode()).hexdigest(),
        })
        if any(delivery.sent for delivery in deliveries):
            service.store.record_push_event(fingerprint)
    return revision


async def autopilot_push_loop(engine: Any, service: WebPushService, dashboard_factory: Callable[[Any], Any]) -> None:
    """Send newly observed live autopilot actions while the backend stays running."""
    import asyncio
    from fastapi.concurrency import run_in_threadpool

    revision = None
    while True:
        try:
            revision = await run_in_threadpool(_deliver_autopilot_changes, engine, service, dashboard_factory, revision)
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("Autopilot Web Push loop failed")
        await asyncio.sleep(60)
