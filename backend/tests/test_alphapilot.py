from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from datetime import UTC, date, datetime, timedelta
from io import BytesIO
from os import environ
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

import httpx
import polars as pl
from exchange_calendars import get_calendar
from fastapi.testclient import TestClient

from backend.alphapilot import daily_history, equity_prices
from backend.app import create_app_from_env
from backend.market import HISTORY_SESSIONS, US_EQUITY_INSTRUMENTS
from backend.market_vendors import equity_and_news_from_env
from backend.research_quality_capture import quality_sample


NOW = datetime(2026, 11, 27, 19, tzinfo=UTC)
HISTORY = "/api/v1/research/alphapilot/daily"
SETTINGS = "/api/v1/research/settings"
AAPL = next(item for item in US_EQUITY_INSTRUMENTS if item.symbol == "AAPL")


class Clock(datetime):
    @classmethod
    def now(cls, tz=None):
        return NOW.astimezone(tz) if tz else NOW.replace(tzinfo=None)


def parquet(frame):
    buf = BytesIO()
    frame.write_parquet(buf)
    return buf.getvalue()


def candles(symbol, days):
    return parquet(pl.DataFrame({
        "coin": [symbol] * len(days),
        "datetime": [datetime.combine(day, datetime.min.time()) for day in days],
        "open": 20.0, "high": 22.0, "low": 18.0, "close": 21.0, "volume": 100.0,
    }))


class AlphaPilotTest(TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.enterContext(patch.dict(environ, {
            "RICHMAN_DATA_MODE": "live", "RICHMAN_ALPHAPILOT_CACHE": str(self.root),
            "RICHMAN_RESEARCH_DB": str(self.root / "test.sqlite3"),
        }, clear=True))
        self.enterContext(patch("backend.market_vendors.datetime", Clock))
        self.sessions = list(get_calendar("XNYS").sessions_window(NOW.date(), -HISTORY_SESSIONS).date)
        self.files = {f"kline/1d/us/{year}": candles("AAPL", [d for d in self.sessions if d.year == year])
                      for year in (2025, 2026)}
        self.files["splits/us"] = parquet(pl.DataFrame({
            "symbol": ["AAPL"] * 3, "date": [date(2026, 1, 2), NOW.date(), NOW.date() + timedelta(days=1)],
            "numerator": [4., 3., 100.], "denominator": [1., 2., 1.], "spin": [False, True, False],
        }))
        self.calls = []
        self.enterContext(patch("backend.alphapilot.httpx.stream", side_effect=self.stream))

    @contextmanager
    def stream(self, method, url, *, headers, timeout):
        self.assertEqual(method, "GET")
        self.assertTrue(url.startswith("https://data.alphapilot.tech/"))
        key = url.removeprefix("https://data.alphapilot.tech/").removesuffix(".parquet")
        self.calls.append((key, headers))
        body = self.files[key]
        yield httpx.Response(304 if body is None else 200, request=httpx.Request(method, url),
                             headers={"Last-Modified": "Fri, 27 Nov 2026 18:00:00 GMT"}, content=body or b"")

    def test_provider_adjusts_prior_sessions_only_and_keeps_spin_volume(self):
        with patch("backend.market_vendors.yahoo_prices") as yahoo:
            provider, _ = equity_and_news_from_env(equity_order=("alphapilot", "yfinance"))
            data = provider.snapshot(AAPL.id, include_news=False)
            yahoo.assert_not_called()
        self.assertEqual(quality_sample(data.market_meta, "market")["source"], "alphapilot")
        self.assertEqual(data.market_meta.status, "fresh")
        self.assertEqual([row.sessionDate for row in data.bars], self.sessions)
        first, latest = data.bars[0], data.bars[-1]
        self.assertEqual((first.close, first.volume), (3.5, 400.))
        self.assertEqual((latest.close, latest.volume), (21., 100.))
        effective = next(row for row in data.bars if row.sessionDate == date(2026, 1, 2))
        self.assertEqual((effective.close, effective.volume), (14., 100.))
        self.assertEqual(len(self.calls), 3)

    def test_corrupt_splits_fail_over_as_a_whole(self):
        self.files["splits/us"] = b"not parquet"
        rows = [(day, 8., 10., 7., 9., None) for day in self.sessions]
        with patch("backend.market_vendors.yahoo_prices", return_value=rows):
            provider, _ = equity_and_news_from_env(equity_order=("alphapilot", "yfinance"))
            data = provider.snapshot(AAPL.id, include_news=False)
        self.assertEqual(data.market_meta.source, "yfinance")
        self.assertEqual([bar.close for bar in data.bars], [9.] * HISTORY_SESSIONS)
        self.assertFalse((self.root / "splits/us.parquet").exists())

    def test_duplicate_or_invalid_rows_never_enter_history(self):
        self.files["kline/1d/us/2026"] = candles("AAPL", [NOW.date()] * 2)
        with self.assertRaises(ValueError):
            equity_prices(AAPL, NOW.date(), NOW.date() + timedelta(days=1))

    def test_invalid_split_ratios_and_repeated_actions_are_rejected(self):
        split = pl.read_parquet(BytesIO(self.files["splits/us"])).head(1)
        for invalid in (pl.concat([split, split]), split.with_columns(denominator=0.0)):
            self.files["splits/us"] = parquet(invalid)
            with patch("backend.alphapilot._CHECKED", {}), self.assertRaises(ValueError):
                equity_prices(AAPL, self.sessions[0], NOW.date())

    def test_damaged_local_partition_is_not_revalidated_as_unchanged(self):
        path = self.root / "kline/1d/us/2026.parquet"
        path.parent.mkdir(parents=True)
        path.write_bytes(b"invalid")
        result = daily_history("us", "AAPL", 2026, NOW)
        self.assertTrue(result.bars)
        self.assertEqual(self.calls, [("kline/1d/us/2026", {})])

    def test_shared_download_and_conditional_refresh_preserve_previous_file(self):
        with ThreadPoolExecutor(4) as pool:
            results = list(pool.map(lambda symbol: daily_history("us", symbol, 2026, NOW), ["AAPL", "IBM", "AAPL"]))
        self.assertEqual(len(self.calls), 1)
        self.assertFalse(results[1].bars)
        self.assertEqual(results[0].bars[0].close, 21.)
        key = "kline/1d/us/2026"
        previous = self.files[key]
        self.files[key] = None
        with patch("backend.alphapilot._CHECKED", {}):
            self.assertEqual(daily_history("us", "AAPL", 2026, NOW), results[0])
        self.assertEqual(self.calls[-1][1]["If-Modified-Since"], "Fri, 27 Nov 2026 18:00:00 GMT")
        self.files[key] = b"truncated"
        with patch("backend.alphapilot._CHECKED", {}), self.assertRaises(OSError):
            daily_history("us", "AAPL", 2026, NOW)
        self.assertEqual((self.root / f"{key}.parquet").read_bytes(), previous)

    def test_only_equity_is_selectable_and_history_excludes_incomplete_days(self):
        days = [date(2026, 11, 24), date(2026, 11, 27)]
        self.files["kline/1d/us/2026"] = candles("AAPL", days)
        self.files["kline/1d/crypto/2026"] = candles("BTC", days)
        with TestClient(create_app_from_env()) as client:
            client.app.state.research.now = lambda: NOW.replace(hour=6)
            settings = client.get(SETTINGS).raise_for_status().json()
            self.assertNotIn("alphapilot", settings["feedRoutes"]["equity"])
            self.assertEqual([k for k, v in settings["feedChoices"].items() if "alphapilot" in v], ["equity"])
            client.put(SETTINGS + "/feeds/equity", json={"vendors": ["alphapilot"], "previous": None}).raise_for_status()
            self.assertIn("AlphaPilot", client.get(SETTINGS).json()["configured"])
            self.assertFalse(self.calls)
            for market, symbol, basis in [("us", "aapl", "unadjusted"), ("crypto", "BTC", "perpetual")]:
                result = client.get(HISTORY, params={"market": market, "symbol": symbol, "year": 2026}).raise_for_status().json()
                self.assertEqual(result["basis"], basis)
                self.assertEqual([bar["sessionDate"] for bar in result["bars"]], ["2026-11-24"])
            client.app.state.research.now = lambda: NOW
            result = client.get(HISTORY + "?market=us&symbol=AAPL&year=2026").json()
            self.assertEqual(len(result["bars"]), 2)
            self.assertEqual(len(self.calls), 2)

    def test_invalid_queries_and_demo_do_not_request_partitions(self):
        with TestClient(create_app_from_env()) as client:
            for market, symbol, year in [("us", "../a", 2025), ("crypto", "BTC", 2018)]:
                result = client.get(HISTORY, params={"market": market, "symbol": symbol, "year": year})
                self.assertEqual((result.status_code, result.json()["detail"]), (422, "invalid_alphapilot_query"))
        environ["RICHMAN_DATA_MODE"] = "demo"
        with TestClient(create_app_from_env()) as client:
            result = client.get(HISTORY + "?market=us&symbol=AAPL&year=2026")
            self.assertEqual((result.status_code, result.json()["detail"]), (409, "alphapilot_offline"))
        self.assertFalse(self.calls)

    def test_disclosure_cutoff_cik_handoff_and_independent_amendments(self):
        switch = datetime(2026, 5, 4, 16)
        old, new = "0000000001", "0000000002"
        self.files["ciks/us"] = parquet(pl.DataFrame({
            "symbol": ["BRK-B", "BRK-B"], "cik": [old, new],
            "from": [datetime(2016, 1, 4), switch], "to": [switch - timedelta(seconds=1), None],
        }))
        before = switch - timedelta(seconds=1)
        cutoff = NOW.replace(tzinfo=None)
        self.files["financials/us/2026"] = parquet(pl.DataFrame({
            "cik": [old, new, old, new, new, new, new],
            "item": ["revenue", "cash", "cash", "total_assets", "revenue", "revenue", "net_income"],
            "start": [date(2025, 1, 1), None, None, None, date(2025, 1, 1), date(2025, 1, 1), date(2025, 1, 1)],
            "end": [date(2025, 12, 31)] * 7,
            "value": [10., 22., 30., 100., 8., 9., 77.], "unit": ["USD"] * 7,
            "form": ["10-K"] * 5 + ["10-K/A", "10-K/A"],
            "accn": ["a", "discard1", "discard2", "b", "b", "c", "d"],
            "available": [before, before, switch, switch, switch, cutoff, cutoff + timedelta(seconds=1)],
            "span": ["FY", "I", "I", "I", "FY", "FY", "FY"],
        }))
        with TestClient(create_app_from_env()) as client:
            client.app.state.research.now = lambda: NOW
            url = "/api/v1/research/alphapilot/financials?symbol=brk.b&year=2026"
            data = client.get(url).raise_for_status().json()
            self.assertEqual((data["symbol"], data["asOf"]), ("BRK-B", "2026-11-27T19:00:00Z"))
            self.assertEqual([(f["cik"], f["accession"]) for f in data["filings"]], [(new, "c"), (new, "b"), (old, "a")])
            self.assertEqual(data["filings"][0]["facts"][0]["value"], 9.)
            self.assertIsNone(data["filings"][1]["facts"][0]["start"])
            self.assertEqual(data["filings"][1]["facts"][1]["value"], 8.)
            self.assertEqual(client.get(url + "&asOf=2026-05-03").json()["filings"], [])
            self.assertEqual(len(client.get(url + "&asOf=2026-05-04").json()["filings"]), 2)
            by_id = client.get(url.replace("brk.b", new)).raise_for_status().json()
            self.assertTrue(all(f["cik"] == new for f in by_id["filings"]))
            self.assertEqual(len(by_id["filings"]), 3)
        self.assertEqual([key for key, _ in self.calls], ["ciks/us", "financials/us/2026"])

    def test_index_membership_excludes_exit_day_and_does_not_reveal_future_exits(self):
        self.files["index_members/us"] = parquet(pl.DataFrame({
            "index": ["sp500", "sp500", "nasdaq100", "sp500", "sp500"],
            "symbol": ["EXIT", "NEW", "OTHER", "STAY", "EXIT"],
            "start": [date(2020, 1, 2), date(2025, 2, 3), date(2020, 1, 2), date(2021, 1, 1), date(2026, 1, 2)],
            "end": [date(2025, 2, 3), None, None, date(2025, 8, 1), None],
        }))
        with TestClient(create_app_from_env()) as client:
            client.app.state.research.now = lambda: NOW
            url = "/api/v1/research/alphapilot/index-members?index=sp500&asOf="
            snapshot = client.get(url + "2025-02-03").raise_for_status().json()
            self.assertEqual(snapshot["coverageStart"], "2020-01-02")
            self.assertEqual(snapshot["members"], [
                {"symbol": "NEW", "since": "2025-02-03"}, {"symbol": "STAY", "since": "2021-01-01"},
            ])
            self.assertEqual(client.get(url + "2019-12-31").json()["members"], [])
            self.assertEqual(client.get(url + "2026-01-02").json()["members"][0]["since"], "2026-01-02")
            self.assertEqual(client.get(url + "2027-01-01").status_code, 422)
            self.assertEqual(client.get(url.replace("sp500", "unknown") + "2026-01-02").status_code, 422)
        self.assertEqual(self.calls, [("index_members/us", {})])

    def test_new_queries_reject_demo_and_report_corrupt_upstreams(self):
        paths = ["/financials?symbol=NVDA&year=2026", "/index-members?index=dowjones&asOf=2026-01-02"]
        root = "/api/v1/research/alphapilot"
        with patch.dict(environ, {"RICHMAN_DATA_MODE": "demo"}), TestClient(create_app_from_env()) as client:
            for path in paths:
                self.assertEqual(client.get(root + path).status_code, 409)
        with TestClient(create_app_from_env()) as client:
            client.app.state.research.now = lambda: NOW
            self.assertEqual(client.get(root + paths[0] + "&asOf=2025-12-31").status_code, 422)
            self.assertEqual(client.get(HISTORY + "?market=cn&symbol=600519.SH&year=2026").status_code, 422)
            self.assertFalse(self.calls)
            self.files.update({"ciks/us": b"broken", "index_members/us": b"broken"})
            for path in paths:
                response = client.get(root + path)
                self.assertEqual((response.status_code, response.json()["detail"]), (502, "alphapilot_unavailable"))
