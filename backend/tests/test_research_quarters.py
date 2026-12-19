from datetime import UTC, date, datetime, timedelta
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

import httpx
from fastapi.testclient import TestClient

from backend.app import create_app
from backend.demo import DemoUsEquityProvider
from backend.research_apple import apple_url
from backend.research_apple_import import attach as attach_apple
from backend.research_micron import ARCHIVE
from backend.research_public import (
    PublicBatch, Quarter, cached_feed, micron_report, public_usage, quarter_key, refresh_feed, statement_facts,
)
from backend.research_quarter_import import attach
from backend.research_quarters import comparison, quarter_series, rolling_statement
from backend.research_store import ResearchStore
from backend.research_statement_tables import StatementTables
from backend.tests.test_research_apple_cash import batch as apple_batch
from backend.tests.test_research_micron import fixture, URL
from backend.tests.test_research_microsoft import QUARTER, report


NOW = datetime(2026, 12, 18, 15, tzinfo=UTC)
MSFT = "XNAS:MSFT"
SOURCE = "microsoft_ir"
END = date(2026, 9, 30)
BASE = "/api/v1/research/claude/quarters"
HEADERS = {"Origin": "http://127.0.0.1:5173", "X-Richman-Action": "research"}


def statement(end):
    quarter = Quarter(end)
    facts = []
    for year in (end.year, end.year - 1):
        facts.extend(statement_facts(
            {"营业收入": 100, "毛利润": 40, "营业利润": 20, "净利润": 15},
            quarter.start.replace(year=year), end.replace(year=year), end + timedelta(days=25),
            SOURCE, quarter.url, "微软公告 · 单季 · 未审计",
        ))
    return PublicBatch(facts=facts, fingerprint=end.isoformat())


class QuarterTest(TestCase):
    def setUp(self):
        self.enterContext(patch.dict("os.environ", {
            "RICHMAN_DATA_MODE": "live", "RICHMAN_POLYMARKET_MODE": "demo", "RICHMAN_RESEARCH_AUTO": "0",
        }, clear=True))
        path = Path(self.enterContext(TemporaryDirectory())) / "test.sqlite3"
        self.store = ResearchStore(path)
        self.app = create_app(provider=DemoUsEquityProvider(), research_store=self.store)
        self.app.state.research.now = lambda: NOW
        self.client = self.enterContext(TestClient(self.app, base_url="http://127.0.0.1", client=("127.0.0.1", 8200)))
        self.args = {"instrument": MSFT, "anchor": END.isoformat(), "period": QUARTER.end.isoformat()}
        with patch("backend.research_public.fetch_public", return_value=statement(END)):
            refresh_feed(self.store, SOURCE, NOW - timedelta(days=1))

    def test_one_missing_period_costs_one_request_and_never_replaces_latest(self):
        requests = []
        def serve(req):
            requests.append(str(req.url))
            return httpx.Response(200, stream=httpx.ByteStream(report()))

        with patch("backend.research_public._client", side_effect=lambda: httpx.Client(transport=httpx.MockTransport(serve))):
            initial = self.client.get(BASE, params={"instrument": MSFT}).raise_for_status().json()
            self.assertEqual(len(initial["gaps"]), 3)
            self.assertFalse(initial["continuous"])
            self.assertFalse(requests)
            for i in range(2):
                reply = self.client.post(BASE, json=self.args, headers=HEADERS).raise_for_status().json()
                self.assertEqual(len(reply["rows"]), 2)
                self.assertEqual(reply["rows"][1]["current"]["net"], 25_000_000)
                self.assertFalse(reply["rows"][1]["imported"])
        self.assertEqual(requests, [QUARTER.url])
        self.assertEqual(cached_feed(self.store, SOURCE).batch.facts, statement(END).facts)
        self.assertEqual(public_usage(self.store, SOURCE, NOW).sourceRequestsToday, 1)

    def test_local_import_validates_period_and_never_downloads_or_overwrites(self):
        with patch("backend.research_public._client", side_effect=AssertionError):
            with self.assertRaises(ValueError):
                attach(self.store.path, MSFT, date(2026, 3, 31), report(), NOW)
            attach(self.store.path, MSFT, QUARTER.end, report(), NOW)
            with self.assertRaises(ValueError):
                attach(self.store.path, MSFT, QUARTER.end, report(), NOW)
            self.assertTrue(quarter_series(self.store, MSFT, NOW).rows[1].imported)
            self.assertEqual(public_usage(self.store, SOURCE, NOW).requestsToday, 0)

    def test_invalid_requested_period_stale_anchor_budget_and_demo_never_download(self):
        with patch("backend.research_public._client", side_effect=AssertionError):
            for override, status in [({"instrument": "XNAS:QQQ"}, 422), ({"period": "2024-03-31"}, 422),
                                     ({"anchor": "2026-03-31"}, 409)]:
                self.assertEqual(self.client.post(BASE, json=self.args | override, headers=HEADERS).status_code, status)
            with patch.dict("os.environ", {"RICHMAN_PUBLIC_REQUESTS_PER_DAY": "0"}):
                response = self.client.post(BASE, json=self.args, headers=HEADERS).raise_for_status()
                self.assertEqual(response.json()["gaps"][0]["status"], "quota")
            with patch.dict("os.environ", {"RICHMAN_DATA_MODE": "demo"}):
                self.assertEqual(self.client.get(BASE, params={"instrument": MSFT}).status_code, 404)

    def test_unverified_mixed_or_repeated_terms_are_not_added(self):
        batch = statement(END)
        self.assertIsNotNone(comparison(MSFT, END, batch.facts, NOW))
        for change in ({"basis": "全年"}, {"url": "https://example.org"}, {"unit": "EUR"}):
            invalid = [batch.facts[0].model_copy(update=change), *batch.facts[1:]]
            self.assertIsNone(comparison(MSFT, END, invalid, NOW))
        self.assertIsNone(comparison(MSFT, END, batch.facts + batch.facts, NOW))

    def test_stale_anchor_checked_again_before_reservation(self):
        with patch("backend.research_public._client", side_effect=AssertionError):
            key = quarter_key(SOURCE, QUARTER.end)
            refresh_feed(self.store, key, NOW, anchor=date(2026, 6, 30))
            self.assertEqual(cached_feed(self.store, key).state, "empty")
            self.assertEqual(public_usage(self.store, SOURCE, NOW).requestsToday, 0)

    def micron_prior(self):
        latest = micron_report(fixture(), URL, NOW.date())
        with patch("backend.research_public.fetch_public", return_value=latest):
            refresh_feed(self.store, "micron_ir", NOW - timedelta(days=1))
        return (fixture().replace(b"4th Qtr.", b"3rd Qtr.").replace(b"1st Qtr.", b"4th Qtr.")
                .replace(b"September 3,2026", b"May 28,2026").replace(b"December 3,2026", b"September 3,2026")
                .replace(b"November 27,2025", b"August 28,2025"))

    def test_micron_extract_is_local_labelled_and_subject_to_the_same_reconciliation(self):
        doc = StatementTables()
        doc.feed(self.micron_prior().decode())
        doc.close()
        period = date(2026, 8, 31)
        payload = {"url": ARCHIVE[period], "tables": [rows for _, rows, _ in doc.tables]}
        before = cached_feed(self.store, "micron_ir")
        def submit(body):
            return attach(self.store.path, "XNAS:MU", period, body, NOW, micron_extract=True)
        data = json.dumps(payload).encode()
        with patch("backend.research_public._client", side_effect=AssertionError):
            for invalid in (data.replace(b"3372366", b"1372366"), data.replace(b'"34"', b'"35"'),
                            data.replace(b'"32"', b'"31"'), data.replace(b"millions", b"billions"),
                            data.replace(b"September 3", b"November 1"), data.replace(b'"tables"', b'"notes"')):
                with self.assertRaises(ValueError):
                    submit(invalid)
            self.assertTrue(submit(data).extracted)
            row = quarter_series(self.store, "XNAS:MU", NOW).rows[1]
            self.assertTrue(row.imported and row.extracted)
            self.assertEqual(row.cash.current.freeCash, 32e6)
            self.assertEqual(cached_feed(self.store, "micron_ir"), before)
            self.assertEqual(public_usage(self.store, "micron_ir", NOW).requestsToday, 0)
            with self.assertRaises(ValueError):
                submit(data)

    def test_micron_archive_uses_one_pinned_url_not_directory_or_adjusted_cash(self):
        body = self.micron_prior()
        urls = []
        def serve(req):
            urls.append(str(req.url))
            return httpx.Response(200, stream=httpx.ByteStream(body))
        args = {"instrument": "XNAS:MU", "period": "2026-08-31", "anchor": "2026-11-30"}
        with (patch("backend.research_public._client", side_effect=lambda: httpx.Client(transport=httpx.MockTransport(serve))),
              patch.dict("os.environ", {"RICHMAN_PUBLIC_REQUESTS_PER_DAY": "1"})):
            data = self.client.post(BASE, json=args, headers=HEADERS).raise_for_status().json()
            self.assertEqual(data["remaining"], 0)
            self.assertEqual(data["rows"][1]["cash"]["current"]["freeCash"], 32e6)
            self.assertEqual(data["rows"][1]["current"]["end"], "2026-09-03")
            self.assertEqual(urls, [ARCHIVE[date(2026, 8, 31)]])

    def test_provider_pause_includes_quarter_backfill_and_live_release(self):
        for i, code in enumerate((429, 503)):
            now = NOW + timedelta(hours=2 * i)
            self.app.state.research.now = lambda: now
            calls = []
            def serve(req):
                calls.append(str(req.url))
                return httpx.Response(code, headers={"Retry-After": "3600"})
            with patch("backend.research_public._client", side_effect=lambda: httpx.Client(transport=httpx.MockTransport(serve))):
                result = self.client.post(BASE, json=self.args, headers=HEADERS).raise_for_status().json()
                self.assertEqual([g["status"] for g in result["gaps"]], ["cooldown"] * 3)
                self.assertTrue(all(datetime.fromisoformat(g["nextAttempt"]) == now + timedelta(hours=1)
                                    for g in result["gaps"]))
                self.client.post(BASE, json=self.args | {"period": "2026-03-31"}, headers=HEADERS).raise_for_status()
                refresh_feed(self.store, SOURCE, now)
                self.assertEqual(calls, [QUARTER.url])
                self.assertEqual(public_usage(self.store, SOURCE, now).requestsToday, i + 1)

    def test_apple_base_provenance_survives_fiscal_rollover(self):
        with patch("backend.research_public.fetch_public", return_value=apple_batch(4)):
            refresh_feed(self.store, "apple_ir", NOW - timedelta(hours=1))
        with patch("backend.research_apple_import.apple_report", return_value=apple_batch(3)):
            attach_apple(self.store.path, b"fixture", NOW)
        series = quarter_series(self.store, "XNAS:AAPL", NOW)
        self.assertTrue(series.rows[1].imported)
        q1 = apple_batch(1)
        for f in q1.facts:
            f.date = f.date.replace(year=f.date.year + 1)
            f.url = apple_url(date(2026, 12, 31))
        with patch("backend.research_public.fetch_public", return_value=q1):
            refresh_feed(self.store, "apple_ir", NOW + timedelta(days=60))
        series = quarter_series(self.store, "XNAS:AAPL", NOW + timedelta(days=60))
        self.assertEqual([r.imported for r in series.rows], [False, False, True])
        self.assertEqual([r.cash.basis if r.cash else None for r in series.rows], ["direct", "difference", None])

    def test_apple_uses_two_ytd_releases_never_a_quarterly_proxy(self):
        for i in (1, 2, 3, 4):
            with patch("backend.research_public.fetch_public", return_value=apple_batch(i)):
                refresh_feed(self.store, "apple_ir", NOW - timedelta(days=(4 - i) * 5))
        series = quarter_series(self.store, "XNAS:AAPL", NOW)
        self.assertTrue(series.continuous)
        self.assertEqual([row.cash.basis for row in series.rows], ["difference"] * 3 + ["direct"])
        self.assertEqual(sum(row.cash.current.freeCash for row in series.rows), 260_000_000)
        self.assertEqual(sum(row.cash.prior.freeCash for row in series.rows), 256_000_000)
        self.assertEqual(series.rows[0].cash.baseUrl, series.rows[1].url)
        self.assertIsNone(series.rows[-1].cash.baseUrl)
        rolling = rolling_statement(series)
        self.assertEqual(rolling.current.revenue, 1000_000_000)
        self.assertEqual(rolling.cash.current.freeCash, 260_000_000)
        self.assertEqual(rolling.cash.basis, "difference")
        topics = self.client.get("/api/v1/research/claude/board").raise_for_status().json()["topics"]
        self.assertEqual([row["rolling"] for row in topics if row["rolling"]], [rolling.model_dump(mode="json")])
        changed = apple_batch(2)
        next(f for f in changed.facts if "累计" in f.basis and f.label == "净利润").value += 1e6
        with self.store.connect() as db:
            db.execute("UPDATE public_research_feed SET data=? WHERE source_key=?",
                       (changed.model_dump_json(), quarter_key("apple_ir", date(2026, 3, 31))))
        after = quarter_series(self.store, "XNAS:AAPL", NOW)
        self.assertEqual([bool(row.cash) for row in after.rows], [True, False, False, True])
        self.assertIsNone(rolling_statement(after).cash)
        conflict = apple_batch(4)
        next(f for f in conflict.facts if "全年" in f.basis and f.label == "净利润").value += 1e6
        with self.store.connect() as db:
            db.execute("UPDATE public_research_feed SET data=? WHERE source_key='apple_ir'", (conflict.model_dump_json(),))
        mismatch = quarter_series(self.store, "XNAS:AAPL", NOW)
        self.assertTrue(mismatch.annualConflict)
        self.assertFalse(mismatch.continuous)
        self.assertIsNone(rolling_statement(mismatch))

    def test_apple_backfill_reused_on_desk_without_prompt_change(self):
        with patch("backend.research_public.fetch_public", return_value=apple_batch(4)):
            refresh_feed(self.store, "apple_ir", NOW - timedelta(days=1))
        path = "/api/v1/research/claude/preview?instrument=XNAS:AAPL&focus=quality"
        before = self.client.get(path).raise_for_status().json()
        self.assertIsNone(before["appleCash"])
        args = self.args | {"instrument": "XNAS:AAPL"}
        with patch("backend.research_public.fetch_public", return_value=apple_batch(3)):
            history = self.client.post(BASE, json=args, headers=HEADERS).raise_for_status().json()
        after = self.client.get(path).raise_for_status().json()
        self.assertEqual(after["packetId"], before["packetId"])
        self.assertEqual(after["prompt"], before["prompt"])
        self.assertEqual(after["appleCash"]["current"]["freeCash"], history["rows"][0]["cash"]["current"]["freeCash"])

    def test_reconciles_both_periods_and_never_substitutes_missing_cash(self):
        attach(self.store.path, MSFT, QUARTER.end, report(), NOW)
        data = quarter_series(self.store, MSFT, NOW)
        self.assertIsNone(data.rows[0].cash)
        self.assertEqual(data.rows[1].cash.current.freeCash, 15_000_000)
        self.assertEqual(data.rows[1].cash.prior.freeCash, 0)
        key = quarter_key(SOURCE, QUARTER.end)
        altered = cached_feed(self.store, key).batch
        next(f for f in altered.facts if f.date.year == 2025 and f.label == "经营现金流").value += 1
        with self.store.connect() as db:
            db.execute("UPDATE public_research_feed SET data=? WHERE source_key=?", (altered.model_dump_json(), key))
        self.assertIsNone(quarter_series(self.store, MSFT, NOW).rows[1].cash)

    def test_four_consecutive_pairs_only_and_retention_after_rollover(self):
        for end in (QUARTER.end, date(2025, 12, 31)):
            with patch("backend.research_public.fetch_public", return_value=statement(end)):
                refresh_feed(self.store, quarter_key(SOURCE, end), NOW)
        gap, = quarter_series(self.store, MSFT, NOW).gaps
        self.assertEqual(gap.period, date(2026, 3, 31))
        with patch("backend.research_public.fetch_public", return_value=statement(gap.period)):
            refresh_feed(self.store, quarter_key(SOURCE, gap.period), NOW)
        self.assertTrue(quarter_series(self.store, MSFT, NOW).continuous)
        with patch("backend.research_public.fetch_public", return_value=statement(date(2026, 12, 31))):
            refresh_feed(self.store, SOURCE, NOW + timedelta(days=60))
        following = quarter_series(self.store, MSFT, NOW + timedelta(days=60))
        self.assertTrue(following.continuous)
        self.assertEqual(following.rows[1].period, END)
        self.assertEqual(cached_feed(self.store, quarter_key(SOURCE, END)).batch.facts, statement(END).facts)
