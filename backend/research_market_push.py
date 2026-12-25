"""Device-specific opt-in and retry queue for Polymarket Web Push."""

import asyncio
from hashlib import sha256
import json
import logging
from typing import TYPE_CHECKING

from fastapi import APIRouter, HTTPException
from fastapi.concurrency import run_in_threadpool
from pydantic import BaseModel

from .research_alerts import AlertHit
from .research_api import Engine
from .research_autopilot import PushRegistration, PushSendResult, PushSubscription
from .research_push import WebPushService

if TYPE_CHECKING:
    from .research import ResearchEngine


router = APIRouter(prefix="/api/v1/research/alerts/market-push", tags=["Research alerts"])
LOGGER = logging.getLogger(__name__)


class MarketPushConfig(BaseModel):
    enabled: bool
    publicKey: str | None


class DeviceRegistration(PushRegistration):
    keepSubscription: bool


def device_id(subscription: PushSubscription) -> str:
    url = subscription.endpoint
    host = url.host or ""
    if (len(str(url)) > 4096 or url.scheme != "https" or url.port != 443 or url.username or url.password or url.fragment or not (
        host in {"fcm.googleapis.com", "updates.push.services.mozilla.com", "web.push.apple.com"}
        or host.endswith((".push.apple.com", ".notify.windows.com", ".push.services.mozilla.com"))
    )):
        raise HTTPException(422, "invalid_market_push_endpoint")
    return sha256(str(url).encode()).hexdigest()


@router.get("")
def push_config(engine: Engine) -> MarketPushConfig:
    enabled = bool(engine.web_push and engine.web_push.enabled and not engine.store.read_only
                   and "polymarket" in (engine.active_prediction_order or ()))
    return MarketPushConfig(enabled=enabled, publicKey=engine.web_push.public_key if enabled else None)


@router.post("/status")
def push_status(subscription: PushSubscription, engine: Engine) -> DeviceRegistration:
    service = engine.web_push
    if service is None:
        raise HTTPException(503, "web_push_unavailable")
    endpoint, keys = str(subscription.endpoint), subscription.keys.model_dump()
    registered, failed = service.market_registered(endpoint, keys)
    return DeviceRegistration(registered=registered, failed=failed, keepSubscription=service.registration(endpoint, keys)[0])


@router.put("")
def subscribe(subscription: PushSubscription, engine: Engine) -> DeviceRegistration:
    if not push_config(engine).enabled:
        raise HTTPException(503, "market_push_unavailable")
    key = device_id(subscription)
    with engine.store.connect() as db:
        # Key rotation on an existing endpoint must not replay queued private notifications.
        db.execute("DELETE FROM market_push_subscription WHERE id=? AND data<>?",
                   (key, subscription.model_dump_json(exclude={"expirationTime"})))
        db.execute("""INSERT INTO market_push_subscription(id, data) VALUES (?, ?)
                      ON CONFLICT(id) DO UPDATE SET data=excluded.data, failed=0""",
                   (key, subscription.model_dump_json(exclude={"expirationTime"})))
    return push_status(subscription, engine)


@router.delete("")
def unsubscribe(subscription: PushSubscription, engine: Engine) -> DeviceRegistration:
    with engine.store.connect() as db:
        db.execute("DELETE FROM market_push_subscription WHERE id=? AND data=?",
                   (device_id(subscription), subscription.model_dump_json(exclude={"expirationTime"})))
    return push_status(subscription, engine)


def _send(service: WebPushService, key: str, raw: str, payload: dict, ttl: int) -> bool:
    delivery = service.deliver(json.loads(raw), payload, ttl=ttl)
    with service.store.connect() as db:
        if delivery.gone:
            db.execute("DELETE FROM market_push_subscription WHERE id=? AND data=?", (key, raw))
        else:
            db.execute("UPDATE market_push_subscription SET failed=? WHERE id=? AND data=?",
                       (not delivery.sent, key, raw))
    return delivery.sent


@router.post("/test")
def test_device(subscription: PushSubscription, engine: Engine) -> PushSendResult:
    if not push_config(engine).enabled or not push_status(subscription, engine).registered:
        raise HTTPException(409, "market_push_not_registered")
    key = device_id(subscription)
    sent = _send(engine.web_push, key, subscription.model_dump_json(exclude={"expirationTime"}), {
        "kind": "market_test", "title": "Richman · Polymarket", "body": "这台设备已收到异动测试通知。",
        "url": "/alerts",
    }, 60)
    return PushSendResult(sent=int(sent), removed=int(not push_status(subscription, engine).registered))


def deliver_pending(engine: "ResearchEngine") -> None:
    service = engine.web_push
    for _ in range(20):
        now = engine.now().timestamp()
        with engine.store.connect() as db:
            # The usual empty queue needs only a read, including during concurrent startup.
            if not db.execute("SELECT 1 FROM market_push_queue WHERE due <= ? LIMIT 1", (now,)).fetchone():
                return
            db.execute("BEGIN IMMEDIATE")
            db.execute("DELETE FROM market_push_queue WHERE created <= ? OR attempts >= 3", (now - 900,))
            row = db.execute("""
                SELECT device, hit, payload, created, data, attempts FROM market_push_queue
                JOIN market_push_subscription ON id=device WHERE due <= ? ORDER BY due LIMIT 1
            """, (now,)).fetchone()
            if not row:
                return
            device, hit_id, raw, created, subscription, attempts = row
            db.execute("UPDATE market_push_queue SET attempts=attempts+1, due=? WHERE device=? AND hit=?",
                       (now + 60 * (attempts + 1), device, hit_id))
        hit = AlertHit.model_validate_json(raw)
        sent = _send(service, device, subscription, {
            "kind": hit.kind,
            "title": "Polymarket · " + {"large_trade": "大额交易", "wallet_consensus": "聪明钱共识",
                                         "probability_move": "价格异动"}[hit.kind],
            "body": f"{hit.name[:90]}\n{hit.observation}",
            "notificationId": hit.id, "url": f"/prediction-markets/{hit.conditionId}",
        }, max(1, int(created + 900 - now)))
        if sent:
            with engine.store.connect() as db:
                db.execute("DELETE FROM market_push_queue WHERE device=? AND hit=?", (device, hit_id))


async def market_push_loop(engine: "ResearchEngine") -> None:
    while True:
        try:
            await run_in_threadpool(deliver_pending, engine)
        except Exception:
            LOGGER.exception("Market notification queue failed")
        try:
            await asyncio.wait_for(engine.consensus.wake.wait(), 10)
        except TimeoutError:
            pass
        engine.consensus.wake.clear()
