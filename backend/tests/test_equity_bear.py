"""Prespecified breadth-v3 research checks. No network or access to personal research data."""

import gzip
import json
from datetime import date, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase

import numpy as np
import pandas as pd

from backend.company_financials import Filing
from backend.equity_composite import timeline
from backend.tests.test_equity_judgment import MARKET, filings, prices
from scripts.equity_bear.collect import store
from scripts.equity_bear.factors import (
    BLOCKS,
    FACTORS,
    WEIGHTS,
    assign,
    cover,
    load_interest,
    predict,
    quality,
    rank_factors,
    settlement,
    technical,
)
from scripts.equity_bear.panel import GAPS, GRID, HISTORY, PROTOCOL, forecast
from scripts.equity_bear.population import bucket, membership
from scripts.equity_oos.panel import DAYS, THROUGH, digest, member
from scripts.equity_oos.transfer import check_issuers


def annual(year, filed, **updates):
    data = dict(source="sec", reference=f"10-K · {year}", period="annual",
                start=date(year, 1, 1), end=date(year, 12, 31), filed=filed,
                revenue=90, assets=100, operating=15, cash=24, net=12,
                url="https://www.sec.gov/", observed=None)
    return Filing(**(data | updates))


def cross_section():
    records = []
    for day in ("2024-01-02", "2024-02-01"):
        for cohort in ("A", "B"):
            for i, side in enumerate(["bullish", "neutral", "bearish", "bearish", "neutral"]):
                cik = f"{i + 1 + 10 * (cohort == 'A'):010d}"
                item = dict.fromkeys(FACTORS, np.nan)
                item.update(cik=cik, symbol="X" + cik, signal=day, group=cohort,
                            original=side if cohort == "A" else ("bearish" if i == 0 else "bullish"),
                            cover=[1., np.nan, 3., 4., 4.][i], profit=1., move=i-1.)
                records.append(item)
    return pd.DataFrame(records)


class BreadthInputs(TestCase):
    def test_fixed_grid_issuers_and_protocol(self):
        docs = Path(__file__).resolve().parents[2] / "docs"
        self.assertEqual(PROTOCOL, digest(docs / "equity-bear-protocol.md"))
        self.assertEqual(GAPS, digest(docs / "equity-bear-missing.md"))
        self.assertEqual((len(HISTORY), len(GRID)), (39, 72))
        self.assertTrue(DAYS[HISTORY[-1] + 20] < DAYS[GRID[0]])
        self.assertEqual(DAYS[GRID[0]], date(2021, 4, 1))
        self.assertEqual(DAYS[GRID[-1]+20], THROUGH)
        self.assertEqual(set(np.diff(GRID)), {20})
        self.assertEqual({bucket(str(i).zfill(10)) for i in range(40)}, {"A", "B"})
        with self.assertRaisesRegex(ValueError, "invalid_issuer"):
            bucket("123")
        first = dict(symbol="AAA", cik="0000000456")
        for second in (dict(first, symbol="NEW"), dict(first, cik="0000000321")):
            with self.assertRaisesRegex(ValueError, "overlap"):
                check_issuers([first], [second])
        with self.assertRaisesRegex(ValueError, "overlap"):
            check_issuers([], [dict(first, cik="0000320193")])

    def test_removal_and_reentry_and_immutable_tape(self):
        with TemporaryDirectory() as temp:
            root = Path(temp)
            store(root / "sp600_seed.csv", b"ticker,effective_date\nABC,2021-01-01\n")
            store(root / "sp600_current.csv", b"ticker,cik\nABC,0000000100\n")
            changes = root / "sp600_changes.csv"
            body = b"ticker,date,action,name\nABC,2021-06-01,removed,X\nABC,2022-01-01,added,X\n"
            store(changes, body)
            store(changes, body)
            with self.assertRaisesRegex(ValueError, "replace_history"):
                store(changes, b"changed")
            _, observed, _ = membership(root)
            issuer = {"membership": observed["ABC"]}
            self.assertTrue(member(issuer, "2021-05-31"))
            self.assertFalse(member(issuer, "2021-06-01"))
            self.assertTrue(member(issuer, "2022-01-01"))
            changes.write_bytes(body.replace(b"2022-01-01", b"2021-05-31"))
            with self.assertRaisesRegex(ValueError, "unordered"):
                membership(root)

    def test_finra_lag_calendar_and_sessions(self):
        prior = date(2021, 12, 31)
        self.assertIsNone(settlement([prior], date(2022, 1, 14)))
        self.assertEqual(settlement([prior], date(2022, 1, 18)), prior)
        self.assertIsNone(settlement([prior], date(2022, 2, 10)))
        # Two exchange holidays leave too few sessions despite 15 elapsed days.
        festive = date(2024, 12, 20)
        self.assertIsNone(settlement([festive], date(2025, 1, 4)))
        self.assertEqual(settlement([festive], date(2025, 1, 7)), festive)

    def test_one_common_finra_vintage_no_otc_previous_or_implicit_backfill(self):
        with TemporaryDirectory() as temp:
            folder = Path(temp) / "holdout"
            folder.mkdir()
            schedule = ["2021-12-15", "2021-12-31", "2022-01-14"]
            info = dict(datasetName="ConsolidatedShortInterest", partitionFields=["settlementDate"],
                        availablePartitions=[dict(partitions=[d]) for d in schedule])
            (folder.parent / "parts.json").write_text(json.dumps(info))
            item = dict(symbolCode="A", marketClassCode="NYSE", settlementDate=schedule[1],
                        stockSplitFlag=None, currentShortPositionQuantity=12, averageDailyVolumeQuantity=3,
                        previousShortPositionQuantity=5000, revisionFlag="R")
            data = [item, dict(item, symbolCode="B", marketClassCode="OTC")]
            p = folder / (schedule[1] + ".json.gz")
            p.write_bytes(gzip.compress(json.dumps(data).encode()))
            day = date(2022, 1, 18)
            batch = load_interest(folder, [day])[day]
            self.assertEqual(cover(batch, ["A", "B"])["cover"], 4.)
            self.assertEqual(cover(batch, ["B"])["interestStatus"], "absent")
            for status, extra in [
                ("ambiguous", [item, item]), ("split", [dict(item, stockSplitFlag="S")]),
                ("invalid", [dict(item, averageDailyVolumeQuantity=0)]),
                ("invalid", [dict(item, currentShortPositionQuantity=-1)]),
            ]:
                record = cover((day, {"A": extra}), ["A"])
                self.assertEqual(record["interestStatus"], status)
                self.assertIsNone(record["cover"])
            item["settlementDate"] = schedule[2]
            p.write_bytes(gzip.compress(json.dumps(data).encode()))
            with self.assertRaisesRegex(ValueError, "wrong_settlement"):
                load_interest(folder, [day])

    def test_annual_disclosure_day_and_filing_integrity(self):
        day = date(2024, 3, 6)
        current = annual(2023, day - timedelta(days=1), assets=120)
        before = annual(2022, date(2023, 3, 1))
        revised = annual(2023, day, assets=10000, net=1010)
        rows = [current, before, revised, annual(2023, day - timedelta(days=1), source="demo", assets=9999)]
        result = quality(rows, day)
        self.assertAlmostEqual(result["profit"], .125)
        self.assertAlmostEqual(result["investment"], .20)
        self.assertAlmostEqual(result["accrual"], -.1)
        self.assertEqual(quality(rows, day + timedelta(days=1))["assets"], 10000)
        self.assertIsNone(quality(rows, day + timedelta(days=560))["assets"])
        missing = current.model_copy(update={"cash": None, "assets": 120})
        self.assertIsNone(quality([before, missing], day)["accrual"])
        self.assertIsNone(quality([current], day)["investment"])
        self.assertIsNone(quality([annual(2023, day, filedKnown=False)], day + timedelta(days=2))["profit"])

    def test_no_future_quotes_reports_or_results_used(self):
        day = date(2025, 10, 20)
        i = DAYS.index(day)
        stock, spy = prices(), prices(MARKET)

        def cut(history):
            return history.model_copy(update={"bars": [b for b in history.bars if b.sessionDate <= day]})

        all_reports = filings()
        earlier = [f for f in all_reports if f.filed < day]
        full = timeline(stock, spy, all_reports)
        truncated = timeline(cut(stock), cut(spy), earlier)
        issuer = dict(symbol="XYZ", cik="0000000100", group="A")
        interest = {day: (date(2025, 9, 30), {})}
        row, reason = forecast(full, issuer, all_reports, interest, i)
        self.assertEqual(reason, "eligible")
        self.assertEqual((row, reason), forecast(truncated, issuer, earlier, interest, i))
        self.assertIsNotNone(row["reversal"])
        del full.stock[DAYS[i-245]]
        changed, code = forecast(full, issuer, all_reports, interest, i)
        self.assertEqual(code, "eligible")
        self.assertIsNone(changed["drift"])
        self.assertIsNone(technical(truncated, 251)["reversal"])


class BreadthRanking(TestCase):
    def test_ties_sparse_values_and_scores(self):
        df = cross_section()
        got = rank_factors(df)
        np.testing.assert_allclose(got.cover.iloc[:5], [-1, 0, -1/3, 2/3, 2/3])
        self.assertTrue((got.drop(columns="cover") == 0).all().all())
        self.assertEqual(len(WEIGHTS), 8)
        self.assertAlmostEqual(sum(map(abs, WEIGHTS.values())), 1.)
        res = predict(df)
        self.assertAlmostEqual(res.score.iloc[0], -.25)
        # The lowest numbered CIK wins a tie even if it used to be bullish.
        self.assertEqual(res.positionRemoved.iloc[:5].tolist(),
                         ["bearish", "bearish", "bullish", "neutral", "neutral"])
        self.assertEqual(res.candidate.iloc[5:].iloc[:5].tolist(),
                         ["bullish", "bullish", "bullish", "bearish", "bullish"])
        for key in ["candidate", *(k+"Removed" for k in BLOCKS)]:
            old = df.groupby(["signal", "group"]).original.value_counts().sort_index()
            new = res.groupby(["signal", "group"])[key].value_counts().sort_index()
            pd.testing.assert_series_equal(new, old, check_names=False)

    def test_shuffle_future_changes_do_not_affect_earlier_cohort(self):
        rows = cross_section()
        expected = predict(rows)
        changed = rows.sample(frac=1., random_state=13).copy()
        changed["move"] = 1e6
        changed["status"] = "missing"
        block = (changed.signal > "2024-01-02") | (changed.group != "A")
        changed.loc[block, "profit"] = np.arange(block.sum())
        result = predict(changed).sort_index()
        pd.testing.assert_frame_equal(result.iloc[:5], expected.iloc[:5])
        with self.assertRaisesRegex(ValueError, "repeated_asset"):
            predict(pd.concat([rows, rows.iloc[:1]], ignore_index=True))
        with self.assertRaisesRegex(ValueError, "bad_factor_panel"):
            predict(rows.assign(drift=-np.inf))
        with self.assertRaisesRegex(ValueError, "invalid_quota"):
            assign(rows, pd.Series(range(len(rows)), index=rows.index[::-1]))
