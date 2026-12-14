from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import Mock, patch
from urllib.parse import quote

from fastapi.testclient import TestClient

from backend.app import create_app
from backend.crypto import CryptoMarketProvider
from backend.demo import DemoUsEquityProvider
from backend.research_sources import CalendarRelease, SourceBatch, SourceDocument
from backend.research_store import ResearchStore
from backend.tests.test_research_terminal import timing_snapshot


ROOT = "/api/v1/research"
WATCH = f"{ROOT}/settings/watchlist"
MU, AAPL, AMD, BTC = "XNAS:MU", "XNAS:AAPL", "XNAS:AMD", "CRYPTO:BTC-USD"
UNKNOWN = "XNAS:UNKNOWN"


class ResearchBoardTest(TestCase):
    def setUp(self):
        self.enterContext(patch.dict("os.environ", {
            "RICHMAN_DATA_MODE": "demo", "RICHMAN_POLYMARKET_MODE": "demo",
            "RICHMAN_RESEARCH_INSTRUMENTS": f"{MU},{BTC},{UNKNOWN}",
        }, clear=True))
        self.database = Path(self.enterContext(TemporaryDirectory())) / "research.sqlite3"
        self.now = datetime(2026, 12, 2, 22, tzinfo=UTC)
        self.app = create_app(DemoUsEquityProvider(), crypto_provider=CryptoMarketProvider(),
                              research_store=ResearchStore(self.database))
        self.engine = self.app.state.research
        self.engine.now = lambda: self.now
        self.client = self.enterContext(TestClient(self.app))

    def read(self, path, **params):
        return self.client.get(f"{ROOT}/{path}", params=params).raise_for_status().json()

    def run_report(self, period="close"):
        return self.client.post(f"{ROOT}/run", json={"period": period}).raise_for_status().json()

    def test_empty_archive_does_not_start_collection_or_hide_missing_assets(self):
        self.engine.overview = Mock(side_effect=AssertionError("Board performed a live fetch"))
        board = self.read("watchlist")
        self.assertIsNone(board["reportId"])
        self.assertEqual(board["unknownInstruments"], [UNKNOWN])
        self.assertEqual([(row["instrumentId"], row["status"]) for row in board["rows"]],
                         [(MU, "unavailable"), (BTC, "unavailable")])
        self.assertEqual((board["latestEvents"], board["conditions"], board["removable"]), ({}, [], []))
        digest = self.read("daily")
        self.assertEqual((digest["reportId"], digest["headline"], digest["reportCreatedAt"]), (None, None, None))
        self.assertCountEqual(digest["unavailable"], [MU, BTC, UNKNOWN])
        self.assertFalse(digest["reportDemo"])
        self.assertFalse(digest["hasMoreEvents"])
        for field in ("moves", "events", "nextChecks", "pendingJudgments", "risks", "evidence"):
            self.assertEqual(digest[field], [])
        self.assertEqual(self.engine.store.runs(), [])

    def test_watchlist_and_positions_are_independent_and_removing_preserves_evidence(self):
        self.client.post(WATCH, json={"instrumentId": AMD}).raise_for_status()
        self.client.put(f"{ROOT}/portfolio/positions", json={"instrumentId": AAPL, "quantity": 2}).raise_for_status()
        def alert(asset):
            return self.client.post(f"{ROOT}/alerts", json={
                "name": f"{asset} 收盘", "kind": "price", "instrumentId": asset, "threshold": 10, "comparison": "gte",
            }).raise_for_status().json()
        active = alert(AMD)
        paused = alert(MU)
        self.client.patch(f"{ROOT}/alerts/{paused['id']}", json={"enabled": False}).raise_for_status()
        alert(AAPL)
        report = self.run_report()
        board = self.read("watchlist")
        self.assertEqual(board["removable"], [AMD])
        self.assertEqual(board["reportId"], report["id"])
        self.assertEqual([rule["id"] for rule in board["conditions"]], [active["id"]])
        self.assertEqual(board["conditions"][0]["conditionLabel"], active["conditionLabel"])
        rows = {row["instrumentId"]: row for row in board["rows"]}
        self.assertEqual(list(rows), [MU, BTC, AMD])
        self.assertTrue(board["latestEvents"][AMD]["demo"])
        self.assertIn("经营展望", board["latestEvents"][AMD]["title"])
        self.assertNotIn(AAPL, board["latestEvents"])
        digest = self.read("daily")
        self.assertTrue(digest["reportDemo"])
        self.assertEqual({item["instrumentId"] for item in digest["moves"]}, {MU, BTC, AMD, AAPL})
        position, = digest["positions"]["positions"]
        self.assertEqual((position["instrumentId"], position["quantity"], position["status"]), (AAPL, 2, "demo"))

        forbidden = self.client.delete(f"{WATCH}/{quote(MU, safe='')}")
        self.assertEqual((forbidden.status_code, forbidden.json()["detail"]), (409, "base_instrument_required"))
        path = f"{WATCH}/{quote(AMD, safe='')}"
        self.assertEqual(self.client.delete(path).status_code, 204)
        again = self.client.delete(path)
        self.assertEqual((again.status_code, again.json()["detail"]), (404, "watchlist_instrument_not_found"))
        changed = self.read("watchlist")
        self.assertEqual([row["instrumentId"] for row in changed["rows"]], [MU, BTC])
        self.assertEqual((changed["conditions"], changed["removable"]), ([], []))
        self.assertIn(active["id"], [rule["id"] for rule in self.read("alerts")["rules"]])
        evidence = self.read(f"evidence/{rows[AMD]['evidenceId']}", reportId=report["id"])
        self.assertEqual((evidence["eventDate"], evidence["value"]),
                         (rows[AMD]["sessionDate"], rows[AMD]["closeHistory"][-1]["close"]))

    def test_daily_upcoming_macro_respects_date_only_releases_and_exact_publication_times(self):
        def release(name, day, stamp=None, instruments=()):
            return CalendarRelease(id=name, title=name, date=day, scheduledAt=stamp, source="calendar:mock",
                                   url="https://example.org/", instruments=list(instruments))

        today = self.now.date()
        upcoming = self.now + timedelta(minutes=12)
        calendar = [
            release("next", today + timedelta(days=2)), release("earlier", today, self.now - timedelta(minutes=30)),
            release("unknown time", today), release("upcoming", today, upcoming), release("issuer", today, None, (MU,)),
            release("old", today - timedelta(days=1)), release("further", today + timedelta(days=3)),
        ]
        self.engine.sources = Mock(collect=Mock(return_value=SourceBatch(calendar=calendar)))
        self.assertEqual(self.read("daily")["upcomingMacro"], [])
        self.run_report()
        self.assertEqual([item["id"] for item in self.read("daily")["upcomingMacro"]], ["upcoming", "unknown time", "next"])
        self.now = upcoming
        self.assertEqual([item["id"] for item in self.read("daily")["upcomingMacro"]], ["unknown time", "next", "further"])
        self.engine.sources.collect.assert_called_once()

    def test_weekly_report_uses_opening_gap_and_utc_day_instead_of_weekly_return(self):
        self.app.state.prediction_markets = Mock(source=Mock())
        self.app.state.prediction_markets.source.name = "polymarket"
        equity = timing_snapshot(self.engine.instruments[MU], "fixture-equity", datetime(2026, 12, 2, 21, tzinfo=UTC), [
            (date(2026, 11, 27), 80), (date(2026, 11, 30), 90), (date(2026, 12, 1), 100), (date(2026, 12, 2), 106),
        ], opens={date(2026, 12, 2): 97})
        crypto = timing_snapshot(self.engine.instruments[BTC], "fixture-crypto", datetime(2026, 12, 2, tzinfo=UTC), [
            (date(2026, 11, 29), 180), (date(2026, 11, 30), 200), (date(2026, 12, 1), 210),
        ], opens={date(2026, 12, 1): 192})
        self.engine.overview = {MU: equity, BTC: crypto}.__getitem__
        report = self.run_report("weekly")
        weekly = next(item for item in report["marks"] if item["id"] == MU)
        self.assertAlmostEqual(weekly["move"], 32.5)
        digest = self.read("daily")
        self.assertFalse(digest["reportDemo"])
        self.assertEqual((digest["reportPeriod"], digest["statusLabel"]), ("weekly", report["statusLabel"]))
        self.assertEqual((digest["reportId"], digest["headline"]), (report["id"], report["reading"]["headline"]))
        self.assertEqual([item["instrumentId"] for item in digest["moves"]], [BTC, MU])
        btc, stock = digest["moves"]
        self.assertEqual((btc["kind"], btc["sessionDate"], btc["previousDate"], btc["price"], btc["previousClose"]),
                         ("utc_day", "2026-12-01", "2026-11-30", 210, 200))
        self.assertAlmostEqual(btc["changePct"], 5)
        self.assertEqual((stock["kind"], stock["sessionDate"], stock["previousDate"], stock["price"], stock["previousClose"]),
                         ("opening_gap", "2026-12-02", "2026-12-01", 97, 100))
        self.assertAlmostEqual(stock["changePct"], -3)
        self.assertEqual(stock["evidenceId"], weekly["evidenceId"])
        self.assertFalse(stock["stale"])
        self.assertTrue(digest["nextChecks"])
        for field in ("pendingJudgments", "nextChecks", "risks"):
            self.assertEqual(digest[field], report["reading"][field])
            for claim in digest[field]:
                self.assertTrue(set(claim["evidenceIds"]) <= {item["id"] for item in digest["evidence"]})
        self.now += timedelta(days=1)
        self.assertTrue(all(item["stale"] for item in self.read("daily")["moves"]))

    def test_incomplete_sessions_and_discontinuous_price_windows_do_not_create_moves(self):
        missing = timing_snapshot(self.engine.instruments[MU], "fixture", self.now - timedelta(hours=1),
                                  [(date(2026, 11, 30), 100), (date(2026, 12, 2), 120)])
        future = timing_snapshot(self.engine.instruments[BTC], "fixture", datetime(2026, 12, 3, tzinfo=UTC),
                                 [(date(2026, 12, 1), 100), (date(2026, 12, 2), 102)])
        self.engine.overview = {MU: missing, BTC: future}.__getitem__
        self.run_report()
        digest = self.read("daily")
        self.assertEqual(digest["moves"], [])
        self.assertCountEqual(digest["unavailable"], [MU, BTC, UNKNOWN])

    def test_overnight_window_respects_holiday_early_close_and_new_york_earnings_date(self):
        for instant, market_date, start, end in (
            ("2026-11-28T02:00:00Z", "2026-11-27", "2026-11-25T21:00:00Z", "2026-11-27T14:30:00Z"),
            ("2026-11-29T16:00:00Z", "2026-11-29", "2026-11-27T18:00:00Z", "2026-11-29T16:00:00Z"),
            ("2026-11-30T13:45:00Z", "2026-11-30", "2026-11-27T18:00:00Z", "2026-11-30T13:45:00Z"),
            ("2026-11-04T03:00:00Z", "2026-11-03", "2026-11-02T21:00:00Z", "2026-11-03T14:30:00Z"),
        ):
            with self.subTest(instant=instant):
                self.now = datetime.fromisoformat(instant)
                daily = self.read("daily")
                self.assertEqual((daily["marketDate"], daily["overnightFrom"], daily["overnightThrough"]),
                                 (market_date, start, end))
                expected = [(AAPL, market_date)] if market_date == "2026-11-03" else []
                self.assertEqual([(item["instrumentId"], item["date"]) for item in daily["earnings"]["rows"]], expected)

    def test_close_boundary_excluded_open_boundary_included_and_watchlist_uses_latest_event(self):
        start = datetime(2026, 12, 1, 21, tzinfo=UTC)
        end = datetime(2026, 12, 2, 14, 30, tzinfo=UTC)
        times = {"前收盘": start, "隔夜公告": start + timedelta(seconds=1), "开盘公告": end, "盘中数据": end + timedelta(seconds=1)}
        docs = [SourceDocument(id=str(index), title=title, url=f"https://example.test/story/{index}", publisher="来源",
                               source="rss:fixture", kind="official", instruments=[MU], publishedAt=at)
                for index, (title, at) in enumerate(times.items())]
        self.engine.sources = Mock(collect=Mock(return_value=SourceBatch(documents=docs)))
        self.run_report()
        self.assertEqual({event["title"] for event in self.read("daily")["events"]}, {"隔夜公告", "开盘公告"})
        latest = self.read("watchlist")["latestEvents"][MU]
        self.assertEqual((latest["title"], latest["demo"], latest["nature"]), ("盘中数据", False, "official"))
        self.now += timedelta(minutes=5)
        self.engine.sources.collect.return_value = SourceBatch()
        self.run_report()
        self.assertEqual(self.read("watchlist")["latestEvents"][MU], latest)
        self.assertEqual({event["title"] for event in self.read("daily")["events"]}, {"隔夜公告", "开盘公告"})

    def test_overnight_events_show_the_newest_twelve_and_flag_the_rest(self):
        start = datetime(2026, 12, 1, 21, tzinfo=UTC)
        docs = [SourceDocument(id=str(i), title=f"公告 {i}", url=f"https://example.test/item/{i}", publisher="样本",
                               source="rss:fixture", kind="official", instruments=[MU], publishedAt=start + timedelta(minutes=i))
                for i in range(1, 14)]
        self.engine.sources = Mock(collect=Mock(return_value=SourceBatch(documents=docs)))
        self.run_report()
        digest = self.read("daily")
        self.assertTrue(digest["hasMoreEvents"])
        self.assertEqual([event["title"] for event in digest["events"]], [f"公告 {i}" for i in range(13, 1, -1)])
