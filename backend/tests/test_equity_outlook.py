from csv import DictReader
from dataclasses import replace
from datetime import timedelta
from decimal import Decimal
from os import getenv
from pathlib import Path
from statistics import median
from tempfile import TemporaryDirectory
from unittest import TestCase, skipUnless
from unittest.mock import patch

from fastapi.testclient import TestClient

from backend.app import create_app
from backend.crypto import CryptoMarketProvider
from backend.demo import DEMO_FETCHED_AT, DemoUsEquityProvider
from backend.equity_outlook import equity_outlook, equity_signal
from backend.market import overview_for
from backend.market_board import BoardHistory, board_rows
from backend.models import DailyBar
from backend.research_store import ResearchStore

AAPL, SPY = "XNAS:AAPL", "ARCX:SPY"
NOW = DEMO_FETCHED_AT
ROOT = "/api/v1/instruments"
RESEARCH = "/api/v1/research"


def with_close(bar, close):
    return bar.model_copy(update={"open": close, "high": close, "low": close, "close": close})


class SignalTest(TestCase):
    @classmethod
    def setUpClass(cls):
        cls.provider = DemoUsEquityProvider()
        cls.instruments = {i.id: i for i in cls.provider.instruments()}
        cls.apple = overview_for(cls.instruments[AAPL], cls.provider.snapshot(AAPL))
        cls.spy = overview_for(cls.instruments[SPY], cls.provider.snapshot(SPY))

    def test_three_conditions_and_previous_session_are_required_independently(self):
        flat = [with_close(bar, 100) for bar in self.apple.bars]
        self.assertIsNone(equity_signal(flat[-49:]))
        first = equity_signal(flat[-50:])
        self.assertEqual((first.direction, first.previousDirection), ("neutral", None))
        for close, direction in ((101, "bullish"), (99, "bearish"), (100, "neutral")):
            signal = equity_signal([*flat[:-1], with_close(flat[-1], close)])
            self.assertEqual((signal.direction, signal.previousDirection), (direction, "neutral"))
        # Higher than both averages, but still below the close 20 sessions ago.
        flat[-21] = with_close(flat[-21], 110)
        flat[-1] = with_close(flat[-1], 105)
        self.assertEqual(equity_signal(flat).direction, "neutral")
        self.assertEqual(equity_signal(flat).referenceDate, flat[-21].sessionDate)

    def test_next_session_levels_reproduce_actual_rule_and_exclude_equality(self):
        bars = self.apple.bars
        for end in range(50, len(bars)):
            signal = equity_signal(bars[:end])
            self.assertEqual(signal.nextSession, bars[end].sessionDate)
            for value, expected in ((signal.nextBullAbove, "neutral"), (signal.nextBullAbove + .01, "bullish"),
                                    (signal.nextBearBelow, "neutral"), (signal.nextBearBelow - .01, "bearish")):
                prices = [*bars[:end], with_close(bars[end], value)]
                self.assertEqual(equity_signal(prices).direction, expected)
            self.assertEqual(equity_signal(bars[:end+1]).previousDirection, signal.direction)

    def test_decimal_ties_are_neutral_even_if_momentum_points_one_way(self):
        # Binary arithmetic can put a flat 19-day mean on either side of
        # these cent values. Neither represents a real break of the average.
        for price, earlier in ((107.81, 100), (107.85, 110)):
            prices = [with_close(bar, earlier) for bar in self.apple.bars[:30]]
            prices += [with_close(bar, price) for bar in self.apple.bars[30:51]]
            signal = equity_signal(prices[:50])
            self.assertEqual((signal.sma20, signal.direction), (price, "neutral"))
            boundary = signal.nextBullAbove if earlier < price else signal.nextBearBelow
            self.assertEqual(boundary, price)
            self.assertEqual(equity_signal(prices).previousDirection, "neutral")
            # The historical replay must agree at exactly the same cutoff.
            snapshot = self.apple.model_copy(update={"bars": prices + self.apple.bars[51:]})
            for review in equity_outlook(snapshot, None, NOW).reviews:
                self.assertEqual(review.samples[0].direction, "neutral")

    def test_gaps_duplicate_dates_and_stale_or_future_inputs_do_not_express_a_view(self):
        bars = self.apple.bars
        for incomplete in (bars[:-25] + bars[-24:], [*bars, bars[-25]], bars[-49:]):
            snapshot = self.apple.model_copy(update={"bars": incomplete})
            result = equity_outlook(snapshot, self.spy, NOW)
            self.assertEqual(result.status, "insufficient")
            self.assertIsNone(result.signal)
            self.assertEqual(result.directionsByDate, {})
            self.assertFalse(result.reviews)
        for fields, status in (({"status": "stale"}, "stale"), ({"status": "empty"}, "unavailable"),
                               ({"source": "alpaca", "fetchedAt": NOW + timedelta(seconds=1)}, "stale"),
                               ({"source": "alpaca", "through": NOW + timedelta(seconds=1)}, "stale")):
            snapshot = self.apple.model_copy(update={"marketMeta": self.apple.marketMeta.model_copy(update=fields)})
            result = equity_outlook(snapshot, self.spy, NOW)
            self.assertEqual(result.status, status)
            self.assertIsNone(result.signal)
            self.assertEqual(result.directionsByDate, {})
        live = self.apple.model_copy(update={"marketMeta": self.apple.marketMeta.model_copy(update={"source": "yfinance"})})
        self.assertEqual(equity_outlook(live, None, NOW).status, "ready")
        self.assertEqual(equity_outlook(live, None, NOW + timedelta(days=1)).status, "stale")

    def test_benchmark_currency_sample_scope_continuity_and_variance(self):
        ready = equity_outlook(self.apple, self.spy, NOW)
        bars = self.apple.bars
        expected = (bars[-1].close / bars[-21].close - 1) * 100
        self.assertAlmostEqual(ready.relative.excess20Pp, expected - ready.relative.return20Pct)
        self.assertIsNotNone(ready.relative.beta60)
        self.assertLess(ready.drawdown20Pct, 0)
        price_only = self.apple.model_copy(update={"bars": [bar.model_copy(update={"volume": None}) for bar in bars]})
        missing = equity_outlook(price_only, None, NOW)
        self.assertIsNone(missing.cmf20)
        self.assertEqual(missing.signal, ready.signal)
        self.assertIsNone(equity_outlook(self.spy, self.spy, NOW).relative)
        for update in ({"instrument": self.spy.instrument.model_copy(update={"currency": "EUR"})},
                       {"marketMeta": self.spy.marketMeta.model_copy(update={"source": "alpaca"})},
                       {"bars": self.spy.bars[:-1]}, {"bars": self.spy.bars[-20:]},
                       {"marketMeta": self.spy.marketMeta.model_copy(update={"status": "stale"})}):
            self.assertIsNone(equity_outlook(self.apple, self.spy.model_copy(update=update), NOW).relative)
        for prices in (self.spy.bars[-60:], [with_close(b, 100) for b in self.spy.bars]):
            self.assertIsNone(equity_outlook(self.apple, self.spy.model_copy(update={"bars": prices}), NOW).relative.beta60)

    def test_replay_uses_next_open_fixed_nonoverlapping_windows_no_future_leak(self):
        bars = self.apple.bars
        outlook = equity_outlook(self.apple, None, NOW)
        for review in outlook.reviews:
            step = review.horizon
            self.assertEqual(len(review.samples), (len(bars) - 50) // step)
            self.assertAlmostEqual(review.medianPct, median(row.returnPct for row in review.samples))
            self.assertEqual(review.upCount, sum(row.returnPct > 0 for row in review.samples))
            self.assertEqual(review.downCount, sum(row.returnPct < 0 for row in review.samples))
            for i, sample in enumerate(review.samples):
                k = 49 + step * i
                self.assertEqual(sample.direction, equity_signal(bars[:k+1]).direction)
                self.assertEqual((sample.signalDate, sample.entryDate, sample.endDate),
                                 (bars[k].sessionDate, bars[k+1].sessionDate, bars[k+step].sessionDate))
                self.assertAlmostEqual(sample.returnPct, (bars[k+step].close / bars[k+1].open - 1) * 100)
                held = bars[k+1:k+step+1]
                self.assertAlmostEqual(sample.lowPct, (min(b.low for b in held) / held[0].open - 1) * 100)
                self.assertAlmostEqual(sample.highPct, (max(b.high for b in held) / held[0].open - 1) * 100)
                self.assertIsNone(sample.benchmarkReturnPct)
        edited = bars[:50] + [with_close(bar, 1) for bar in bars[50:]]
        first = equity_outlook(self.apple.model_copy(update={"bars": edited}), None, NOW).reviews[0].samples[0]
        self.assertEqual(outlook.reviews[0].samples[0].direction, first.direction)
        self.assertEqual(first.returnPct, 0)
        edited[50] = edited[50].model_copy(update={"open": 5})
        review = equity_outlook(self.apple.model_copy(update={"bars": edited}), None, NOW).reviews[0]
        self.assertEqual(review.samples[0].signalDate, outlook.reviews[0].samples[1].signalDate)

    def test_each_candle_uses_only_its_prefix_and_restarts_after_a_gap(self):
        bars = self.apple.bars
        ready = equity_outlook(self.apple, None, NOW)
        self.assertEqual(ready.directionsByDate, {
            bars[i].sessionDate: equity_signal(bars[:i+1]).direction for i in range(49, len(bars))
        })
        self.assertEqual(ready.directionsByDate[bars[-1].sessionDate], ready.signal.direction)
        self.assertEqual(ready.directionsByDate[bars[-2].sessionDate], ready.signal.previousDirection)
        missing = self.apple.model_copy(update={"bars": bars[:-71] + bars[-70:]})
        restarted = equity_outlook(missing, None, NOW)
        self.assertEqual(restarted.sessions, 70)
        self.assertEqual(restarted.directionsByDate,
                         {row.sessionDate: ready.directionsByDate[row.sessionDate] for row in bars[-21:]})
        for review in restarted.reviews:
            for sample in review.samples:
                self.assertEqual(sample.direction, restarted.directionsByDate[sample.signalDate])

    def test_old_large_prices_cannot_round_away_a_later_window(self):
        bars = [with_close(row, 1e12) for row in self.apple.bars[:-51]]
        bars.extend(with_close(row, 1.00000000000001e-12) for row in self.apple.bars[-51:])
        bars[-1] = with_close(bars[-1], 1.00000000000002e-12)
        result = equity_outlook(self.apple.model_copy(update={"bars": bars}), None, NOW)
        self.assertEqual(result.signal, equity_signal(bars[-51:]))
        self.assertEqual(result.signal.previousDirection, "neutral")
        self.assertEqual(result.directionsByDate[bars[-1].sessionDate], "bullish")
        self.assertEqual(result.signal.nextSession, equity_signal(bars).nextSession)
        self.assertGreater(result.signal.sma50, 1e-12)

    def test_each_benchmark_uses_the_same_entry_and_exit_and_never_fills_missing_days(self):
        bars = self.spy.bars
        by_day = {bar.sessionDate: bar for bar in bars}
        full = equity_outlook(self.apple, self.spy, NOW)
        short = equity_outlook(self.apple, self.spy.model_copy(update={"bars": bars[-61:]}), NOW)
        self.assertEqual(full.relative.beta60, short.relative.beta60)
        self.assertEqual(short.relative.closeByDate, {bar.sessionDate: bar.close for bar in bars[-61:]})
        gap = equity_outlook(self.apple, self.spy.model_copy(update={"bars": bars[:-28] + bars[-27:]}), NOW)
        self.assertEqual(gap.relative.closeByDate, {bar.sessionDate: bar.close for bar in bars[-27:]})
        for review, partial in zip(full.reviews, short.reviews, strict=True):
            self.assertEqual(len(review.samples), len(partial.samples))
            for row, subset in zip(review.samples, partial.samples, strict=True):
                expected = (by_day[row.endDate].close / by_day[row.entryDate].open - 1) * 100
                self.assertAlmostEqual(row.benchmarkReturnPct, expected)
                if row.entryDate < bars[-61].sessionDate:
                    self.assertIsNone(subset.benchmarkReturnPct)
                else:
                    self.assertAlmostEqual(subset.benchmarkReturnPct, expected)
        broken = list(bars)
        broken[50] = broken[50].model_copy(update={"open": broken[50].high + 1})
        changed = equity_outlook(self.apple, self.spy.model_copy(update={"bars": broken}), NOW)
        self.assertIsNone(changed.reviews[0].samples[0].benchmarkReturnPct)
        self.assertEqual(changed.reviews[0].samples[1:], full.reviews[0].samples[1:])

    @skipUnless(getenv("RICHMAN_AAPL_HISTORY_CSV"), "Supply the pinned public history in README.md")
    def test_public_apple_history_matches_independent_decimal_calculations(self):
        with Path(getenv("RICHMAN_AAPL_HISTORY_CSV")).open(encoding="utf-8", newline="") as sample:
            rows = list(DictReader(sample))[-301:]
        closes = [Decimal(row["AAPL.Close"]) for row in rows]
        bars = [DailyBar(sessionDate=row["Date"], open=row["AAPL.Open"], high=row["AAPL.High"],
                         low=row["AAPL.Low"], close=row["AAPL.Close"], volume=row["AAPL.Volume"]) for row in rows]
        history = equity_outlook(self.apple.model_copy(update={"bars": bars}), None, NOW)
        self.assertEqual(history.sessions, 252)
        found = set()
        for i in range(49, len(rows)):
            price = closes[i]
            short = sum(closes[i-19:i+1])/20
            long = sum(closes[i-49:i+1])/50
            expected = ("bullish" if price > max(short, long, closes[i-20])
                        else "bearish" if price < min(short, long, closes[i-20]) else "neutral")
            signal = equity_signal(bars[:i+1])
            self.assertAlmostEqual(signal.sma20, float(short))
            self.assertAlmostEqual(signal.sma50, float(long))
            self.assertEqual(signal.direction, expected)
            if i >= len(bars) - history.sessions + 49:
                self.assertEqual(history.directionsByDate[bars[i].sessionDate], expected)
            found.add(expected)
        self.assertEqual(found, {"neutral", "bullish", "bearish"})


class ProjectionTest(TestCase):
    def setUp(self):
        self.enterContext(patch.dict("os.environ", {
            "RICHMAN_DATA_MODE": "demo", "RICHMAN_RESEARCH_INSTRUMENTS": f"{AAPL},{SPY}",
        }, clear=True))
        self.provider = DemoUsEquityProvider()
        self.store = ResearchStore(Path(self.enterContext(TemporaryDirectory())) / "test.sqlite3")
        self.app = create_app(self.provider, crypto_provider=CryptoMarketProvider(), research_store=self.store)
        self.app.state.research.now = lambda: NOW
        self.client = self.enterContext(TestClient(self.app))

    def test_identical_signal_across_routes_without_changing_snapshot_or_citations(self):
        original = overview_for(self.provider.instruments()[0], self.provider.snapshot(AAPL))
        overview = self.client.get(ROOT + "/XNAS%3AAAPL/overview").raise_for_status().json()
        self.assertEqual(overview["snapshotId"], original.snapshotId)
        self.assertEqual(overview["evidence"], original.model_dump(mode="json")["evidence"])
        signal = overview["outlook"]["signal"]
        self.assertEqual(signal["direction"], "bearish")
        self.assertEqual(overview["outlook"]["relative"]["benchmarkId"], SPY)
        self.assertEqual(set(overview["outlook"]["relative"]["closeByDate"]),
                         {bar["sessionDate"] for bar in overview["bars"]})
        report = self.client.post(RESEARCH + "/run", json={"period": "close"}).raise_for_status().json()
        for path in (ROOT + "/board?assetClass=equity", RESEARCH + "/watchlist",
                     RESEARCH + "/screener?reportId=" + report["id"]):
            rows = self.client.get(path).raise_for_status().json()["rows"]
            apple = next(row for row in rows if row["instrumentId"] == AAPL)
            self.assertEqual(apple["signal"], signal)
            self.assertAlmostEqual(apple["relative20Pp"], overview["outlook"]["relative"]["excess20Pp"])
        self.assertNotIn("outlook", self.store.report_snapshot(report["id"], AAPL).model_dump())
        crypto = self.client.get(ROOT + "/CRYPTO%3ABTC-USD/overview").raise_for_status().json()
        self.assertIsNone(crypto["outlook"])
        self.assertTrue(all(row["signal"] is None for row in self.client.get(ROOT + "/board?assetClass=crypto").json()["rows"]))

    def test_cache_reuses_unchanged_fixture_but_never_mistakes_changed_bar_for_same_day(self):
        path = ROOT + "/board?assetClass=equity"
        data = self.provider.snapshot(AAPL)
        with patch("backend.market_board.overview_for", wraps=overview_for) as calculate:
            self.client.get(path).raise_for_status()
            original = calculate.call_count
            self.client.get(path).raise_for_status()
            self.assertEqual(calculate.call_count, original)
            self.provider._snapshots[AAPL] = replace(data, bars=[*data.bars[:-1], with_close(data.bars[-1], 999)])
            rows = self.client.get(path).raise_for_status().json()["rows"]
            self.assertEqual(calculate.call_count, original + 1)
            self.assertEqual(rows[0]["signal"]["direction"], "bullish")

    def test_live_cache_expires_at_a_new_completed_session(self):
        data = self.provider.snapshot(AAPL)
        snapshot = overview_for(self.provider.instruments()[0], replace(data, market_meta=data.market_meta.model_copy(
            update={"source": "alpaca"})))
        history = BoardHistory()
        row = history.remember(snapshot, NOW)
        self.assertIsNotNone(row.signal)
        limited = [row.model_copy(update={"signal": None})]
        history.enrich(limited, NOW)
        self.assertEqual(limited[0].signal, row.signal)
        pending = [row.model_copy(update={"sessionDate": None, "signal": None})]
        history.enrich(pending, NOW + timedelta(days=1))
        self.assertIsNone(pending[0].signal)
        self.assertEqual(pending[0].status, "stale")

    def test_directory_reuse_tracks_full_archive_versions_and_market_clock(self):
        engine = self.app.state.research
        engine.assets = [AAPL]
        data = self.provider.snapshot(AAPL)
        item = engine.instruments[AAPL]
        instant = NOW
        engine.now = lambda: instant

        def publish(fetched, close=None):
            meta = data.market_meta.model_copy(update={"source": "alpaca", "fetchedAt": fetched})
            bars = data.bars if close is None else [*data.bars[:-1], with_close(data.bars[-1], close)]
            snapshot = overview_for(item, replace(data, bars=bars, market_meta=meta))
            engine.overview = lambda _: snapshot
            report = self.client.post(RESEARCH + "/run", json={"period": "close"}).raise_for_status().json()
            self.assertEqual(self.store.report_snapshot(report["id"], AAPL).marketMeta.fetchedAt, fetched)
            return snapshot

        first = publish(instant)
        history = BoardHistory()
        catalog = {AAPL: item}
        with patch("backend.market_board.board_rows", wraps=board_rows) as calculate:
            initial = history.archived_rows(self.store, catalog, instant)
            self.assertEqual(initial[0].signal.direction, "bearish")
            # A daily overlay can replace the per-request row, never the archive.
            initial.clear()
            instant += timedelta(minutes=3)
            cached, = history.archived_rows(self.store, catalog, instant)
            self.assertEqual(cached.signal.direction, "bearish")
            self.assertEqual(calculate.call_count, 1)
            newer = publish(instant)
            self.assertEqual(first.snapshotId, newer.snapshotId)
            self.assertEqual(history.archived_rows(self.store, catalog, instant), [cached])
            self.assertEqual(calculate.call_count, 2)
            instant += timedelta(minutes=3)
            publish(instant, 999)
            updated, = history.archived_rows(self.store, catalog, instant)
            self.assertEqual(updated.signal.direction, "bullish")
            self.assertEqual(calculate.call_count, 3)
            later, = history.archived_rows(self.store, catalog, instant + timedelta(days=1))
            self.assertEqual((later.status, later.signal), ("stale", None))
            self.assertEqual(history.archived_rows(self.store, catalog, instant), [updated])
            different = {AAPL: item.model_copy(update={"currency": "CAD"})}
            mismatch, = history.archived_rows(self.store, different, instant)
            self.assertEqual((mismatch.status, mismatch.signal), ("unavailable", None))
            self.assertEqual(calculate.call_count, 6)

    def test_reprices_changed_company_only_until_the_benchmark_moves(self):
        engine = self.app.state.research
        instant = NOW
        engine.now = lambda: instant
        catalog = {key: engine.instruments[key] for key in (SPY, "XNAS:MSFT", AAPL)}
        engine.assets = list(catalog)
        changes = {}

        def snapshot(key):
            data = self.provider.snapshot(key)
            meta = data.market_meta.model_copy(update={"source": "alpaca"})
            bars = [*data.bars[:-1], with_close(data.bars[-1], changes[key])] if key in changes else data.bars
            return overview_for(engine.instruments[key], replace(data, bars=bars, market_meta=meta))

        engine.overview = snapshot
        history = BoardHistory()
        with patch("backend.market_board.board_rows", wraps=board_rows) as calculate:
            for key, price, expected in ((None, None, set(catalog)), (AAPL, 900, {AAPL, SPY}), (SPY, 890, set(catalog))):
                if key:
                    changes[key] = price
                instant += timedelta(minutes=3)
                self.client.post(RESEARCH + "/run", json={"period": "close"}).raise_for_status()
                actual = history.archived_rows(self.store, catalog, instant)
                self.assertEqual(set(calculate.call_args.args[0]), expected)
                full = board_rows(catalog, self.store.latest_snapshots(catalog), instant)
                self.assertEqual(actual, full)
                self.assertEqual([row.instrumentId for row in actual], list(catalog))
                self.assertAlmostEqual(actual[2].relative20Pp, actual[2].return20Pct - actual[0].return20Pct)

    def test_latest_failure_keeps_the_old_closes_but_withdraws_the_view(self):
        engine = self.app.state.research
        engine.assets = [AAPL]
        item = engine.instruments[AAPL]
        instant = NOW
        engine.now = lambda: instant
        data = self.provider.snapshot(AAPL)
        meta = data.market_meta.model_copy(update={"source": "alpaca"})
        snapshot = overview_for(item, replace(data, market_meta=meta))
        engine.overview = lambda _: snapshot
        history = BoardHistory()
        run = self.client.post(RESEARCH + "/run", json={"period": "close"}).raise_for_status().json()
        first, = history.archived_rows(self.store, {AAPL: item}, instant)
        self.assertIsNotNone(first.signal)
        instant += timedelta(minutes=5)
        failed = meta.model_copy(update={"through": None, "status": "unavailable", "fetchedAt": instant})
        snapshot = overview_for(item, replace(data, market_meta=failed, bars=[]))
        self.client.post(RESEARCH + "/run", json={"period": "close"}).raise_for_status()
        for _ in range(2):
            last, = history.archived_rows(self.store, {AAPL: item}, instant)
            self.assertEqual((last.status, last.signal), ("stale", None))
            self.assertEqual(last.closeHistory, first.closeHistory)
        self.assertEqual(self.store.report_snapshot(run["id"], AAPL).marketMeta.status, "fresh")

    def test_personal_views_are_versioned_private_and_separated_by_mode(self):
        path = RESEARCH + "/equity-opinions"
        detail = path + "/XNAS%3AAAPL"
        body = {"demo": True, "revision": 0, "direction": "bullish", "note": "  关注下季度经营现金流  "}
        self.assertEqual(self.client.get(path).json()["entries"], [])
        first = self.client.put(detail, json=body).raise_for_status().json()
        self.assertEqual((first["note"], first["revision"]), ("关注下季度经营现金流", 1))
        collision = self.client.put(detail, json=body)
        self.assertEqual((collision.status_code, collision.json()["detail"]), (409, "opinion_changed"))
        self.assertEqual(self.client.put(detail, json={**body, "demo": False}).json()["detail"], "opinion_mode_changed")
        edited = self.client.put(detail, json={**body, "revision": 1, "direction": "bearish"}).raise_for_status().json()
        self.assertEqual(self.client.get(path).json()["entries"], [{**edited, "note": None}])
        with patch("backend.research_boards.demo_data_enabled", return_value=False):
            self.assertEqual(self.client.get(path).json()["entries"], [])
        self.assertNotIn(first["note"], self.client.get(ROOT + "/XNAS%3AAAPL/overview").text)
        self.assertNotIn(first["note"], self.client.get(RESEARCH + "/screener").text)
        clear = self.client.put(detail, json={"demo": True, "revision": 2, "direction": None}).raise_for_status().json()
        self.assertIsNone(clear["direction"])
        history = self.client.get(path, params={"instrument": AAPL}).raise_for_status()
        self.assertEqual(history.headers["cache-control"], "no-store")
        self.assertEqual(history.json()["entries"], [clear, edited, first])
        self.assertEqual(self.client.put(path + "/CRYPTO%3ABTC-USD", json=body).status_code, 422)
        self.assertEqual(self.client.put(path + "/UNKNOWN", json=body).status_code, 404)
        for update in ({"revision": True}, {"direction": "buy"}, {"direction": None}, {"note": "a" * 401}):
            self.assertEqual(self.client.put(detail, json={**body, **update}).status_code, 422)
        self.assertIsNone(self.store.latest())
        with patch.object(self.store, "read_only", True):
            self.assertTrue(self.client.get(path).json()["readOnly"])
            self.assertEqual(self.client.put(detail, json=body).status_code, 403)
