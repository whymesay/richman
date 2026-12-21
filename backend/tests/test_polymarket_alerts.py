import asyncio
import json
from collections import deque
from datetime import UTC, datetime, timedelta
from os import environ
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import IsolatedAsyncioTestCase
from unittest.mock import patch

import httpx
from polymarket import AsyncPublicClient

from backend.app import create_app
from backend.polymarket_alerts import AlertHistory, OpportunityMonitor
from backend.polymarket_source import PublicPolymarket


WEBHOOK = httpx.URL("https://notifications.example.test/polymarket")


class ExchangeFixture:
    def __init__(self):
        self.now = datetime(2026, 12, 1, 15, tzinfo=UTC)
        self.pages = {}
        self.books = {}
        self.cursors = []
        self.book_requests = []
        self.posts = []
        self.webhook_statuses = deque()
        self.book_barrier = None
        self.posted = asyncio.Event()

    def event(self, event_id, *markets, age=timedelta(seconds=15), **overrides):
        return {
            "id": str(event_id), "slug": f"fixture-{event_id}", "title": f"Event {event_id}",
            "active": True, "closed": False, "createdAt": (self.now - age).isoformat(),
            "markets": list(markets), **overrides,
        }

    def market(
        self, market_id, yes=(("0.43", "6"), ("0.40", "4")), no=(("0.45", "12"),), *,
        version="v2", book_age=timedelta(seconds=1), min_order_size="5", **overrides,
    ):
        condition = f"0x{market_id:064x}"
        assets = [str(market_id * 2), str(market_id * 2 + 1)]
        for asset, asks in zip(assets, (yes, no), strict=True):
            self.books[asset] = {
                "market": condition, "asset_id": asset, "min_order_size": min_order_size, "tick_size": "0.01",
                "neg_risk": False, "hash": "fixture", "timestamp": str(int((self.now - book_age).timestamp() * 1000)),
                "bids": [], "asks": [{"price": price, "size": size} for price, size in asks],
            }
        return {
            "id": str(market_id), "question": f"Market {market_id}?", "conditionId": condition,
            "version": version, "outcomes": '["Yes", "No"]',
            "positionIds" if version == "v2" else "clobTokenIds": assets,
            "active": True, "closed": False, "acceptingOrders": True, "feesEnabled": True,
            "feeSchedule": {"rate": 0.05, "exponent": 1, "takerOnly": True, "rebateRate": 0},
            **overrides,
        }

    async def __call__(self, request):
        if request.url.host == "gamma-api.polymarket.com" and request.url.path == "/events/keyset":
            query = request.url.params
            assert query["order"] == "createdAt" and query["ascending"] == query["closed"] == "false"
            assert query.get_list("version") == ["v1", "v2"]
            cursor = query.get("after_cursor")
            self.cursors.append(cursor)
            rows, next_cursor = self.pages[cursor]
            return httpx.Response(200, json={"events": rows, "next_cursor": next_cursor})
        if request.url.host == "clob.polymarket.com" and request.url.path == "/books":
            assert request.method == "POST"
            ids = tuple(row["token_id"] for row in json.loads(request.content))
            self.book_requests.append(ids)
            if self.book_barrier is not None:
                await self.book_barrier.wait()
            return httpx.Response(200, json=[self.books[asset] for asset in reversed(ids)])
        if request.url == WEBHOOK:
            assert request.method == "POST"
            self.posts.append((request.headers["Idempotency-Key"], json.loads(request.content)))
            self.posted.set()
            return httpx.Response(self.webhook_statuses.popleft() if self.webhook_statuses else 204)
        raise AssertionError(f"Unexpected URL {request.url}")


class OpportunityMonitorTest(IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.exchange = ExchangeFixture()
        self.path = Path(self.enterContext(TemporaryDirectory())) / "alerts.sqlite3"
        self.enterContext(patch.object(httpx.AsyncHTTPTransport, "handle_async_request", side_effect=self.exchange.__call__))
        self.client = await self.enterAsyncContext(httpx.AsyncClient())
        sdk = await self.enterAsyncContext(AsyncPublicClient())
        self.source = PublicPolymarket(self.client, sdk)

    def monitor(self):
        return OpportunityMonitor(
            self.source, AlertHistory(self.path), self.client, WEBHOOK, now=lambda: self.exchange.now,
        )

    async def test_concurrent_and_repeated_event_has_one_delivery(self):
        exchange = self.exchange
        first, second = exchange.market(51), exchange.market(52, version="v1")
        exchange.pages = {
            None: ([exchange.event(100)], "second-page"),
            "second-page": ([exchange.event(101, first, second)], None),
        }
        exchange.book_barrier = asyncio.Barrier(2)
        async with asyncio.timeout(3):
            await asyncio.gather(self.monitor().scan(), self.monitor().scan())
        exchange.book_barrier = None
        self.assertEqual(exchange.cursors.count("second-page"), 2)

        exchange.pages = {None: ([exchange.event(101, second)], None)}
        await self.monitor().scan()
        await self.monitor().scan()

        self.assertEqual(exchange.book_requests, [("102", "103"), ("102", "103")])
        self.assertEqual(len(exchange.posts), 1)
        key, signal = exchange.posts[0]
        self.assertEqual(key, "polymarket-event-101")
        self.assertEqual(signal["eventId"], "101")
        self.assertEqual(signal["conditionId"], first["conditionId"])
        self.assertEqual(signal["eventUrl"], "https://polymarket.com/event/fixture-101")
        self.assertEqual(signal["sharesPerOutcome"], "10")
        self.assertEqual(signal["estimatedPayout"], "10")
        self.assertEqual(signal["askCost"], "8.68")
        self.assertEqual(signal["estimatedFees"], "0.24528")
        self.assertEqual(signal["estimatedNetProfit"], "1.07472")
        self.assertEqual([(leg["outcome"], leg["averageAsk"], leg["worstAsk"]) for leg in signal["legs"]], [
            ("Yes", "0.418", "0.43"), ("No", "0.45", "0.45"),
        ])

    async def test_skips_unprofitable_untradeable_and_old_candidates(self):
        exchange = self.exchange
        erased_by_fee = exchange.market(60, yes=(("0.49", "12"),), no=(("0.50", "12"),))
        slippage = exchange.market(61, yes=(("0.40", "1"), ("0.59", "10")))
        shallow = exchange.market(62, no=(("0.45", "9"),))
        unknown_fee = exchange.market(63, feeSchedule=None)
        stale = exchange.market(64, book_age=timedelta(minutes=3))
        closed = exchange.market(65, acceptingOrders=False)
        min_size = exchange.market(66, min_order_size="11")
        min_notional = exchange.market(67, yes=(("0.09", "11"),))
        positive = exchange.market(68, version="v1", feesEnabled=False, feeSchedule=None)
        future = exchange.market(69)
        old = exchange.market(70)
        markets = (erased_by_fee, slippage, shallow, unknown_fee, stale, closed, min_size, min_notional, positive)
        exchange.pages = {
            None: ([exchange.event(199, future, age=timedelta(seconds=-1)), *[
                exchange.event(index, market) for index, market in enumerate(markets, 200)
            ], exchange.event(209, old, age=timedelta(hours=2))], "past-cutoff"),
        }

        await self.monitor().scan()

        self.assertEqual(exchange.cursors, [None])
        self.assertEqual([(body["eventId"], body["estimatedNetProfit"]) for _, body in exchange.posts], [("208", "1.32000")])
        self.assertEqual([int(ids[0]) // 2 for ids in exchange.book_requests], [60, 61, 62, 64, 66, 67, 68])

    async def test_low_price_uses_smallest_fillable_size_meeting_both_minimums(self):
        exchange = self.exchange
        low = (("0.05", "40"),)
        flat = exchange.market(72, yes=low, no=(("0.90", "40"),))
        layered = exchange.market(73, yes=(("0.10", "20"), ("0.04", "10.5")), no=(("0.85", "25"),))
        unmatched = exchange.market(74, yes=low, no=(("0.90", "19"),))
        events = [exchange.event(event_id, market) for event_id, market in enumerate((flat, layered, unmatched), 501)]
        exchange.pages = {None: (events, None)}

        await self.monitor().scan()

        signals = [body for _, body in exchange.posts]
        self.assertEqual(
            [(body["eventId"], body["sharesPerOutcome"], body["estimatedNetProfit"]) for body in signals],
            [("501", "20", "0.86250"), ("502", "17", "1.32221")],
        )
        self.assertEqual([(body["legs"][0]["askCost"], body["legs"][0]["worstAsk"]) for body in signals], [
            ("1.00", "0.05"), ("1.070", "0.10"),
        ])

    async def test_failed_webhook_is_retried_with_same_key(self):
        exchange = self.exchange
        exchange.pages = {None: ([exchange.event(301, exchange.market(71))], None)}
        exchange.webhook_statuses.extend([503, 204])
        with self.assertLogs("backend.polymarket_alerts", level="WARNING"):
            await self.monitor().scan()
        await self.monitor().scan()
        self.assertEqual(len(exchange.posts), 1)

        exchange.now += timedelta(seconds=60)
        await self.monitor().scan()
        await self.monitor().scan()
        self.assertEqual([key for key, _ in exchange.posts], ["polymarket-event-301"] * 2)

    async def test_fastapi_lifespan_enables_worker_only_in_configured_live_mode(self):
        self.exchange.now = datetime.now(UTC)
        self.exchange.pages = {None: ([self.exchange.event(401, self.exchange.market(81))], None)}
        env = {
            "RICHMAN_POLYMARKET_WEBHOOK_URL": str(WEBHOOK),
            "RICHMAN_POLYMARKET_ALERTS_DB": str(self.path),
            "RICHMAN_DATA_MODE": "demo",
        }
        with patch.dict(environ, env, clear=True):
            app = create_app()
            async with app.router.lifespan_context(app):
                self.assertFalse(self.path.exists())
            self.assertEqual(self.exchange.cursors, [])
            environ["RICHMAN_PREDICTION_VENDORS"] = "polymarket"
            async with app.router.lifespan_context(app):
                await asyncio.wait_for(self.exchange.posted.wait(), timeout=3)
        self.assertEqual([body["eventId"] for _, body in self.exchange.posts], ["401"])
