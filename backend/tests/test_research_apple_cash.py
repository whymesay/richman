from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from fastapi.testclient import TestClient

from backend.app import create_app
from backend.demo import DemoUsEquityProvider
from backend.research_apple import apple_url
from backend.research_apple_cash import reconcile
from backend.research_apple_import import attach
from backend.research_public import PublicBatch, cached_feed, refresh_feed, statement_facts
from backend.research_store import ResearchStore

NOW = datetime(2026, 12, 18, tzinfo=UTC)
ROOT = "/api/v1/research/claude"
HORIZONS = ("单季", "财年累计 6 个月", "财年累计 9 个月", "全年")
NAMES = ("营业收入", "毛利润", "营业利润", "净利润", "经营现金流", "购置固定资产支出")


def batch(q):
    end = [date(2025, 12, 31), date(2026, 3, 31), date(2026, 6, 30), date(2026, 9, 30)][q - 1]
    facts = []
    for y in (0, 1):
        day = end.replace(year=end.year - y)
        for count in sorted({1, q}):
            numbers = [count * n * 1000000 for n in (250, 120, 100, 80, 85 - y, 20)]
            if count != q:
                numbers = numbers[:4]
            facts.extend(statement_facts(dict(zip(NAMES, numbers)), None, day, None, "apple_ir", apple_url(end),
                                         "苹果公告 · " + HORIZONS[count - 1] + " · 未审计"))
    return PublicBatch(facts=facts, fingerprint=str(q))


class AppleCashTest(TestCase):
    def setUp(self):
        self.path = Path(self.enterContext(TemporaryDirectory())) / "public.sqlite3"
        self.store = ResearchStore(self.path)
        self.addCleanup(self.store.close)

    def test_pair_both_years_across_fiscal_rollover_and_intermediate_periods(self):
        for q in (2, 3, 4):
            study = reconcile(batch(q).facts, batch(q - 1).facts, NOW.date())
            self.assertEqual(study.quarter, q)
            self.assertEqual(study.current.operatingCash, 85e6)
            self.assertEqual(study.comparator.operatingCash, 84e6)
            self.assertEqual(study.current.capex, 20e6)
            self.assertEqual(study.current.freeCash, 65e6)
        self.assertIsNone(reconcile(batch(1).facts, batch(4).facts, NOW.date()))
        self.assertIsNone(reconcile(batch(4).facts, batch(2).facts, NOW.date()))

    def test_reject_mismatch_ambiguous_and_future_periods(self):
        current, base = batch(4).facts, batch(3).facts
        self.assertIsNone(reconcile(current, base, date(2026, 8, 1)))
        for label in NAMES:
            index = next(i for i, f in enumerate(base) if f.label == label and "累计" in f.basis)
            self.assertIsNone(reconcile(current, base + [base[index]], NOW.date()))
            for update in ({"url": "https://example.org"}, {"basis": "单季"}, {"source": "sec_edgar"},
                           {"value": 1000001}, {"unit": "EUR"}):
                altered = base.copy()
                altered[index] = base[index].model_copy(update=update)
                self.assertIsNone(reconcile(current, altered, NOW.date()))
            if label != "经营现金流":
                altered = base.copy()
                altered[index] = base[index].model_copy(update={"value": 99999e6})
                self.assertIsNone(reconcile(current, altered, NOW.date()))

    def test_automatic_roll_and_revision_keep_prior_separate(self):
        for n, q in enumerate((3, 4, 4)):
            latest = batch(q)
            if n == 2:
                for f in latest.facts:
                    if f.label == "经营现金流":
                        f.value += 10e6
            with patch("backend.research_public.fetch_public", return_value=latest):
                refresh_feed(self.store, "apple_ir", NOW - timedelta(days=10 - 5*n))
        feed = cached_feed(self.store, "apple_ir")
        self.assertEqual(feed.batch.previous.facts, batch(4).facts)
        self.assertEqual(feed.batch.appleBase.facts, batch(3).facts)
        self.assertEqual(reconcile(feed.batch.facts, feed.batch.appleBase.facts, NOW.date()).current.operatingCash, 95e6)

    def test_import_adds_no_prompt_or_model_cost_and_preserves_original_capture(self):
        self.enterContext(patch.dict("os.environ", {
            "RICHMAN_DATA_MODE": "live", "RICHMAN_RESEARCH_AUTO": "0", "RICHMAN_POLYMARKET_MODE": "demo",
        }, clear=True))
        app = create_app(provider=DemoUsEquityProvider(), research_store=self.store)
        app.state.research.now = lambda: NOW
        with patch("backend.research_public.fetch_public", return_value=batch(4)):
            refresh_feed(self.store, "apple_ir", NOW - timedelta(hours=2))
        self.enterContext(patch("backend.research_public.fetch_public", side_effect=AssertionError))
        self.enterContext(patch("backend.research_claude._invoke", side_effect=AssertionError))
        with TestClient(app) as client:
            path = ROOT + "/preview?focus=quality&instrument=XNAS:AAPL"
            original = client.get(path).raise_for_status().json()
            self.assertIsNone(original["appleCash"])
            with patch("backend.research_apple_import.apple_report", return_value=batch(3)):
                attach(self.path, b"fixture", NOW)
                attach(self.path, b"fixture", NOW)
            view = client.get(path).raise_for_status().json()
            study = view.pop("appleCash")
            self.assertEqual(study["current"]["freeCash"], 65e6)
            self.assertEqual({**view, "appleCash": None}, original)
            rows = client.get(ROOT + "/board").raise_for_status().json()["topics"]
            self.assertEqual([r["appleCash"] for r in rows if r["appleCash"]], [study, study])
            with self.assertRaises(ValueError):
                attach(self.path, b"bad", NOW)
