from datetime import datetime, UTC
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from backend.research_curve_import import attach
from backend.research_public import (
    cached_feed, checked_history, etf_report, international_flows, public_usage, real_curve, refresh_feed, reserve_csv,
    treasury_curve,
)
from backend.research_public_packets import public_packet
from backend.research_store import ResearchStore
from backend.tests.test_research_cftc import parse, samples
from backend.tests.test_research_etf import data as etf_data
from backend.tests.test_research_months import observations
from backend.tests.test_research_rates import xml
from backend.tests.test_research_reserves import data as weekly_data
from backend.tests.test_research_tic import table

NOW = datetime(2026, 12, 18, 16, tzinfo=UTC)
BODY = xml(2026, [f"12-{i}" for i in (10, 11, 14, 15, 16, 17)])
REAL = BODY.replace(b"DailyTreasuryYieldCurveRateData", b"DailyTreasuryRealYieldCurveRateData").replace(
    b"BC_10YEAR", b"TC_10YEAR")


class PublicIntegrityTest(TestCase):
    def test_cross_checks_every_summary_field_against_source_history(self):
        cutoff = NOW.date()
        for batch in (
            observations(13), parse(samples()), etf_report(etf_data(), cutoff),
            reserve_csv(weekly_data(), cutoff), treasury_curve(BODY, cutoff), real_curve(REAL, cutoff),
            international_flows(table(["2026-08", "2026-09", "2026-10"]), cutoff),
        ):
            self.assertTrue(checked_history(batch, cutoff))
            for i, fact in enumerate(batch.facts):
                altered = batch.model_copy(deep=True)
                altered.facts[i].value += 1
                self.assertFalse(checked_history(altered, cutoff), fact.label)
        fred = observations(13)
        fred.facts[1].label = fred.facts[2].label
        self.assertFalse(checked_history(fred, cutoff))
        futures = parse(samples())
        futures.positions[0].observations[0].managers = 1000
        self.assertFalse(checked_history(futures, cutoff))
        flows = international_flows(table(["2026-08", "2026-09", "2026-10"]), cutoff)
        flows.flows[2].categories.reverse()
        self.assertFalse(checked_history(flows, cutoff))

    def test_mismatched_cache_cannot_reach_public_tool_or_reuse_its_validator(self):
        store = ResearchStore()
        self.addCleanup(store.close)
        batch = treasury_curve(BODY, NOW.date())
        with patch("backend.research_public.fetch_public", return_value=batch):
            refresh_feed(store, "treasury", NOW)
        before = cached_feed(store, "treasury")
        self.assertEqual(before.state, "ok")
        self.assertEqual(public_packet(store, "curve", NOW)[0], "ok")
        with store.connect() as db:
            db.execute("""UPDATE public_research_feed SET data=json_set(data, '$.rates[0].tenYearPct', 8)""")
        after = cached_feed(store, "treasury")
        self.assertEqual(after.nextAttempt, before.nextAttempt)
        self.assertEqual(after.state, "unavailable")
        self.assertIsNone(after.batch)
        self.assertIsNone(public_packet(store, "curve", NOW)[1])

    def test_local_backfill_requires_original_bytes_and_preserves_prompt_and_limits(self):
        with TemporaryDirectory() as directory:
            path = Path(directory) / "public.sqlite3"
            store = ResearchStore(path)
            self.addCleanup(store.close)
            batch = treasury_curve(BODY, NOW.date())
            with patch("backend.research_public.fetch_public", return_value=batch):
                refresh_feed(store, "treasury", NOW)
            with store.connect() as db:
                legacy = json.loads(batch.model_dump_json())
                for row in legacy["rates"]:
                    for field in ("threeMonthPct", "fiveYearPct", "thirtyYearPct"):
                        row.pop(field)
                db.execute("UPDATE public_research_feed SET data=?", (json.dumps(legacy),))
            before = cached_feed(store, "treasury")
            self.assertIsNone(before.batch.rates[0].fiveYearPct)
            usage = public_usage(store, "treasury", NOW)
            original = public_packet(store, "curve", NOW)[1]
            with self.assertRaisesRegex(ValueError, "different_document"):
                attach(path, BODY + b" ")
            self.assertEqual(attach(path, BODY), 18)
            self.assertEqual(attach(path, BODY), 0)
            restored = cached_feed(store, "treasury")
            self.assertEqual(restored.batch, batch)
            self.assertEqual(restored.nextAttempt, before.nextAttempt)
            self.assertEqual(restored.fetchedAt, before.fetchedAt)
            self.assertEqual(public_usage(store, "treasury", NOW), usage)
            self.assertEqual(public_packet(store, "curve", NOW)[1], original)
            with store.connect() as db:
                db.execute("""UPDATE public_research_feed SET data=json_set(data, '$.rates[1].twoYearPct', 8)""")
            with self.assertRaisesRegex(ValueError, "observation_conflict"):
                attach(path, BODY)
