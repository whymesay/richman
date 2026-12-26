"""Independent companyfacts-shaped examples based on two Apple 10-Q filings."""

import json
from datetime import UTC, date, datetime, timedelta
from os import getenv
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase, skipUnless
from unittest.mock import patch

from fastapi.testclient import TestClient

from backend.app import create_app
from backend.company_financials import parse_facts, screen_filings, sync
from backend.company_quality import company_quality
from backend.demo import DemoUsEquityProvider
from backend.research_store import ResearchStore

CIK = "0000320193"
NOW = datetime(2025, 5, 5, 12, tzinfo=UTC)
TODAY = NOW.date()
TAGS = (
    "RevenueFromContractWithCustomerExcludingAssessedTax", "GrossProfit", "OperatingIncomeLoss",
    "NetIncomeLoss", "NetCashProvidedByUsedInOperatingActivities", "PaymentsToAcquirePropertyPlantAndEquipment",
)
FIRST = "0000320193-25-000008"
SECOND = "0000320193-25-000057"


def statements():
    # USD millions. Operating and cash flow statements, both comparative columns.
    # https://www.sec.gov/Archives/edgar/data/320193/000032019325000008/aapl-20241228.htm
    # https://www.sec.gov/Archives/edgar/data/320193/000032019325000057/aapl-20250329.htm
    facts = {tag: {"units": {"USD": []}} for tag in TAGS}

    def add(fp, start, end, values):
        for tag, value in zip(TAGS, values):
            facts[tag]["units"]["USD"].append({
                "accn": FIRST if fp == "Q1" else SECOND, "fy": 2025, "fp": fp, "form": "10-Q",
                "filed": "2025-01-31" if fp == "Q1" else "2025-05-02",
                "start": start, "end": end, "val": value * 1_000_000,
            })

    add("Q1", "2024-09-29", "2024-12-28", (124300, 58275, 42832, 36330, 29935, 2940))
    add("Q1", "2023-10-01", "2023-12-30", (119575, 54855, 40373, 33916, 39895, 2392))
    add("Q2", "2024-09-29", "2025-03-29", (219659, 103142, 72421, 61110, 53887, 6011))
    add("Q2", "2023-10-01", "2024-03-30", (210328, 97126, 68273, 57552, 62585, 4388))
    add("Q2", "2024-12-29", "2025-03-29", (95359, 44867, 29589, 24780))
    add("Q2", "2023-12-31", "2024-03-30", (90753, 42271, 27900, 23636))
    return facts


def parse(facts, cutoff=TODAY):
    body = json.dumps({"cik": 320193, "facts": {"us-gaap": facts}}).encode()
    return parse_facts(body, CIK, cutoff, NOW)


def quality(rows):
    return company_quality("XNAS:AAPL", rows, NOW, False)


class CashReconciliationTest(TestCase):
    @skipUnless(getenv("RICHMAN_AAPL_FACTS_JSON"), "Supply a local SEC Company Facts snapshot for CIK 0000320193")
    def test_public_apple_companyfacts_different_cutoffs(self):
        body = Path(getenv("RICHMAN_AAPL_FACTS_JSON")).read_bytes()
        for day, method, operating_change, cash_change in (
            ("2025-05-03", "secDifference", 1689, 187),
            ("2025-08-03", "secDifference", 2850, -2302),
            ("2025-11-03", "direct", 9834, -10040),
        ):
            with self.subTest(day=day):
                cutoff = date.fromisoformat(day)
                now = datetime.fromisoformat(day).replace(hour=15, tzinfo=UTC)
                rows = parse_facts(body, CIK, cutoff, now)
                result = company_quality("XNAS:AAPL", rows, now, False)
                self.assertEqual(result.bridge.cashBasis, method)
                self.assertEqual(result.bridge.operatingChange, operating_change)
                self.assertEqual(result.bridge.cashChange, cash_change)
                self.assertTrue(all(row.filed <= cutoff for row in rows))

    def test_saved_proof_survives_reopen_but_raw_quarter_does_not_claim_reported_cash(self):
        self.enterContext(patch.dict("os.environ", {"RICHMAN_DATA_MODE": "live"}, clear=True))
        path = Path(self.enterContext(TemporaryDirectory())) / "cash.sqlite3"
        store = ResearchStore(path)
        with patch("backend.company_financials.sec_identity", return_value=CIK), \
                patch("backend.company_financials.collect", return_value=parse(statements())):
            self.assertEqual(sync(store, None, "XNAS:AAPL", NOW), 4)
            self.assertEqual(sync(store, None, "XNAS:AAPL", NOW + timedelta(minutes=2)), 0)
        store.close()
        app = create_app(provider=DemoUsEquityProvider(), research_store=ResearchStore(path))
        app.state.research.now = lambda: NOW + timedelta(minutes=3)
        base = "/api/v1/research/companies"
        with TestClient(app) as client, patch("backend.company_financials.collect", side_effect=AssertionError):
            compact = client.get(base + "/XNAS%3AAAPL/quality").raise_for_status().json()
            listing = client.get(base + "/quality").raise_for_status().json()
            full = client.get(base, params={"instrument": "XNAS:AAPL"}).raise_for_status().json()
            row = next(r for r in listing["rows"] if r["instrumentId"] == "XNAS:AAPL")
            self.assertEqual(compact, full["quality"])
            self.assertEqual(row["bridge"], compact["bridge"])
            self.assertEqual(row["bridge"]["cashBasis"], "secDifference")
            self.assertEqual(row["bridge"]["cashChange"], 187)
            self.assertIsNone(compact["current"]["cash"])
            self.assertIsNone(compact["current"]["capex"])
            self.assertEqual(compact["current"]["secCash"]["cash"], 23952)
            self.assertNotIn("secCash", str(full["evidence"]))

    def test_apple_quarterly_free_cash_change_is_positive_despite_first_half_decline(self):
        rows = parse(statements())
        self.assertEqual(len(rows), 4)
        result = quality(rows)
        self.assertIsNone(result.current.cash)
        self.assertIsNone(result.current.capex)
        self.assertIsNone(result.prior.cash)
        self.assertEqual(result.current.revenue, 95359)
        proof = result.current.secCash
        self.assertEqual(proof.previousEnd, date(2024, 12, 28))
        self.assertEqual((proof.cumulative.cash, proof.previous.cash), (53887, 29935))
        self.assertEqual((proof.cumulative.capex, proof.previous.capex), (6011, 2940))
        self.assertIn(FIRST, proof.previousUrl)
        self.assertIn(SECOND, result.current.url)
        self.assertEqual((proof.cash, proof.capex), (23952, 3071))
        self.assertEqual((result.prior.secCash.cash, result.prior.secCash.capex), (22690, 1996))
        self.assertEqual(result.bridge.cashBasis, "secDifference")
        self.assertEqual((result.bridge.freeCashFlow, result.bridge.priorFreeCashFlow), (20881, 20694))
        self.assertEqual(result.bridge.cashChange, 187)
        self.assertEqual((53887 - 6011) - (62585 - 4388), -10321)
        old = quality(parse(statements(), date(2025, 2, 1)))
        self.assertEqual(old.bridge.cashBasis, "direct")
        self.assertEqual(old.current.end, date(2024, 12, 28))

    def test_a_later_correction_can_withdraw_and_restore_an_existing_proof(self):
        store = ResearchStore(Path(self.enterContext(TemporaryDirectory())) / "versions.sqlite3")
        self.addCleanup(store.close)
        key = "XNAS:AAPL"
        supplied = parse(statements())
        # Older archives can already contain the plain reported quarters. A
        # subsequent failed reconciliation must not leave a stale proof active.
        raw = [row.model_copy(update={"secCash": None}) for row in supplied]
        results = []
        with patch("backend.company_financials.sec_identity", return_value=CIK):
            for i, (data, expected) in enumerate(((raw, 4), (supplied, 2), (raw, 2), (raw, 0), (supplied, 2))):
                now = NOW + timedelta(minutes=2*i)
                observed = [r.model_copy(update={"observed": now}) for r in data]
                with patch("backend.company_financials.collect", return_value=observed):
                    self.assertEqual(sync(store, None, key, now), expected)
                results.append(now)
        for when, expected in zip(results, [None, 187, None, None, 187], strict=True):
            rows = screen_filings(store, store, {key: CIK}, when, False)[key]
            self.assertEqual(company_quality(key, rows, when, False).bridge.cashChange, expected)
        self.assertEqual(len(rows), 10)

    def test_any_unreconciled_comparative_column_blocks_both_sides(self):
        for i, changes in (
            (0, {"val": 100}), (1, {"val": 0}), (2, {"end": "2025-03-20"}),
            (3, {"start": "2023-10-02"}), (0, {"end": "2024-12-27"}), (4, {"val": 0}), (5, {"val": 45}),
            (1, {"fy": 2024}), (0, {"fp": "Q3"}), (1, {"form": "10-Q/A"}),
            (2, {"form": "10-Q/A"}), (3, {"filed": "2025-06-01"}), (1, {"val": .5}),
        ):
            with self.subTest(index=i, changes=changes):
                facts = statements()
                facts[TAGS[2]]["units"]["USD"][i].update(changes)
                rows = parse(facts)
                self.assertFalse(any(r.secCash for r in rows))
                self.assertIsNone(quality(rows).bridge.cashChange)
        for name in TAGS:
            with self.subTest(name=name):
                facts = statements()
                units = facts[name]["units"]
                units["EUR"] = [units["USD"].pop(1)]
                self.assertFalse(any(r.secCash for r in parse(facts)))

    def test_ambiguous_amendments_and_partial_direct_amounts_are_never_filled(self):
        for extra in ("conflict", "revised", "negative", "direct", "missing"):
            with self.subTest(extra=extra):
                facts = statements()
                capex = facts[TAGS[-1]]["units"]["USD"]
                if extra == "conflict":
                    capex.append({**capex[0], "val": 0})
                if extra == "revised":
                    capex.append({**capex[0], "accn": "0000320193-25-000028", "form": "10-Q/A"})
                if extra == "negative":
                    capex[-1]["val"] = 1
                if extra == "direct":
                    capex.append({**capex[2], "start": "2024-12-29", "val": 3071_000_000})
                if extra == "missing":
                    capex.clear()
                rows = parse(facts)
                self.assertFalse(any(r.secCash for r in rows))
                self.assertIsNone(quality(rows).bridge.cashChange)

    def test_reconciled_amounts_are_not_joined_to_a_different_accession(self):
        pair = quality(parse(statements()))
        other = pair.prior.model_copy(update={"url": "https://example.org/different"})
        mismatched = quality([pair.current, other])
        self.assertIsNone(mismatched.bridge.cashChange)
        self.assertIsNone(mismatched.bridge.cashBasis)
        self.assertEqual(mismatched.bridge.operatingChange, 1689)
