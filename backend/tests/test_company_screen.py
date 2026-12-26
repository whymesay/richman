"""Exercise public statement shapes, scope, shared download limits and cash definitions."""

import json
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from os import getenv
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase, skipUnless
from unittest.mock import patch

import httpx
from fastapi.testclient import TestClient

from backend.app import create_app
from backend.company_financials import parse_facts, sync
from backend.company_quality import company_quality, quality_history
from backend.company_records import Rationale, first_versions, save
from backend.demo import DemoUsEquityProvider
from backend.research_public import _Meter, _QuotaReached
from backend.research_store import ResearchStore
from backend.tests.test_company_rolling import apple
from backend.tests.test_company_sec_cash import (
    CIK,
    NOW,
    TAGS,
    parse,
    quality,
    statements,
)

ALT = "PaymentsToAcquireProductiveAssets"
ROOT = "/api/v1/research/companies"
HEADERS = {"X-Richman-Action": "research", "Origin": "http://127.0.0.1:5173"}
AAPL = "XNAS:AAPL"


class StatementScopeTest(TestCase):
    def test_notebook_batches_only_cited_originals_without_losing_prior_versions(self):
        self.enterContext(patch.dict("os.environ", {"RICHMAN_DATA_MODE": "demo"}, clear=True))
        store = ResearchStore(Path(self.enterContext(TemporaryDirectory())) / "notes.sqlite")
        app = create_app(provider=DemoUsEquityProvider(), research_store=store)
        app.state.research.now = lambda: NOW
        client = self.enterContext(TestClient(app))
        scope = True, AAPL
        original = Rationale(kind="rationale", title="test", indicator="sales", note="original", due=NOW.date(),
                             invalidation="loss", status="watch", url=None)
        keys = []
        for i in range(10):
            with store.connect() as db:
                entry = save(db, scope, NOW, 2 * i, data=original.model_copy(update={"title": str(i)}))
            keys.append(entry.id)
            with store.connect() as db:
                save(db, scope, NOW, 2 * i + 1, data=original.model_copy(update={"note": "amended"}), record_id=entry.id)
        with store.connect() as db:
            log = []
            db.set_trace_callback(log.append)
            values = first_versions(db, scope, keys)
            self.assertEqual(len(log), 1)
            self.assertEqual([values[k].revision for k in keys], list(range(1, 20, 2)))
            self.assertEqual(first_versions(db, (False, AAPL), keys), {})
            self.assertEqual(first_versions(db, (True, "XNAS:MSFT"), keys), {})
        with patch("backend.company_records.first_versions", wraps=first_versions) as batch, \
                patch.object(store, "positions", wraps=store.positions) as positions:
            page = client.get(ROOT, params={"instrument": AAPL}).raise_for_status().json()
        self.assertEqual(batch.call_count, 1)
        self.assertEqual(batch.call_args.args[2], keys[::-1][:5])
        self.assertEqual(positions.call_count, 1)
        self.assertEqual(len(page["records"]), 10)
        self.assertEqual([v["title"] for v in page["evidence"] if v["title"].startswith("最初判断")],
                         [f"最初判断 · {i}" for i in range(9, 4, -1)])

    def test_peer_rolling_evidence_is_scoped_to_each_instrument(self):
        self.enterContext(patch.dict("os.environ", {"RICHMAN_DATA_MODE": "demo"}, clear=True))
        store = ResearchStore(Path(self.enterContext(TemporaryDirectory())) / "peers.sqlite")
        app = create_app(research_store=store)
        app.state.research.now = lambda: datetime(2026, 12, 1, 16, tzinfo=UTC)
        client = self.enterContext(TestClient(app))
        peer = "XNAS:GOOGL"
        with patch("backend.company_financials.collect", side_effect=AssertionError("unexpected fetch")):
            selected = client.get(ROOT, params={"instrument": AAPL, "peer": peer}).raise_for_status().json()
            alone = client.get(ROOT, params={"instrument": peer, "peer": ""}).raise_for_status().json()
            without = client.get(ROOT, params={"instrument": AAPL, "peer": ""}).raise_for_status().json()
        self.assertIsNone(alone["peerQuality"])
        self.assertEqual(selected["peerQuality"]["instrumentId"], peer)
        self.assertEqual(selected["peerQuality"]["rollingEvidence"], alone["quality"]["rollingEvidence"])
        self.assertEqual(selected["peerQuality"]["rolling"], alone["quality"]["rolling"])
        self.assertEqual(selected["quality"]["rolling"], without["quality"]["rolling"])
        self.assertEqual(selected["context"], without["context"])
        self.assertNotEqual(selected["quality"]["rolling"], selected["peerQuality"]["rolling"])

    def test_missing_gross_is_distinct_from_one_conflicting_or_missing_column(self):
        data = statements()
        del data["GrossProfit"]
        result = quality(parse(data))
        self.assertEqual(result.bridge.cashChange, 187)
        self.assertIsNone(result.current.secCash.cumulative.gross)
        self.assertIsNone(result.bridge.grossMarginEffect)
        data["GrossProfit"] = statements()["GrossProfit"]
        data["GrossProfit"]["units"]["USD"].pop()
        self.assertIsNone(quality(parse(data)).bridge.cashChange)

    def test_alternative_purchase_concept_must_be_consistent_across_all_columns(self):
        data = statements()
        data[ALT] = data.pop(TAGS[-1])
        result = quality(parse(data))
        self.assertEqual(result.bridge.cashChange, 187)
        self.assertEqual(result.bridge.purchaseBasis, "productivePurchases")
        self.assertEqual(result.current.secCash.purchaseBasis, "productivePurchases")
        self.assertIsNone(result.current.capex)
        data[TAGS[-1]] = {"units": {"USD": [data[ALT]["units"]["USD"].pop()]}}
        self.assertIsNone(quality(parse(data)).bridge.cashChange)

        rows = apple()
        latest = next(r for r in rows if r.end.isoformat() == "2024-09-28")
        latest.productivePurchases, latest.capex = latest.capex, None
        result = quality(rows)
        self.assertIsNone(result.rolling.cashChange)
        self.assertIsNone(result.rolling.purchaseBasis)
        self.assertEqual(result.rolling.operatingChange, 9124)
        self.assertIsNone(result.rollingEvidence.current.capex)

    def test_direct_quarter_and_ytd_disclosures_coexist_without_overwriting_either(self):
        data = statements()
        for tag, values in zip(TAGS[-2:], [(23952, 22690), (3071, 1996)]):
            series = data[tag]["units"]["USD"]
            for i, value in enumerate(values):
                series.append({**series[2 + i], "start": ("2024-12-29", "2023-12-31")[i], "val": value * 1_000_000})
        result = quality(parse(data))
        self.assertEqual(result.bridge.cashBasis, "direct")
        self.assertEqual(result.current.cash, 23952)
        self.assertIsNone(result.current.secCash)
        self.assertEqual(result.current.secYtd.cash, 53887)
        self.assertEqual(result.current.secYtd.revenue, 219659)

    def test_sec_throttle_pauses_other_symbols_and_counts_only_real_downloads(self):
        self.enterContext(patch.dict("os.environ", {"RICHMAN_PUBLIC_REQUESTS_PER_DAY": "10"}, clear=True))
        store = ResearchStore(Path(self.enterContext(TemporaryDirectory())) / "meter.sqlite")
        self.addCleanup(store.close)
        config = SimpleNamespace(_sec_user_agent="Test Research test@example.org", filing_vendors=["sec_edgar"],
                                 _companies={CIK: [AAPL, "XNAS:OTHER"]})
        body = json.dumps({"cik": 320193, "facts": {"us-gaap": statements()}}).encode()
        calls = []

        def respond(request):
            calls.append(request.url.path)
            if len(calls) == 1:
                return httpx.Response(429, headers={"Retry-After": "3600"})
            return httpx.Response(200, stream=httpx.ByteStream(body))

        def fetch(key, when):
            meter = _Meter(store, "sec:company", when, single_document=True)
            return sync(store, config, key, when, meter=meter)

        with patch("backend.company_financials._client", side_effect=lambda: httpx.Client(transport=httpx.MockTransport(respond))):
            with self.assertRaises(_QuotaReached):
                fetch(AAPL, NOW)
            with self.assertRaises(_QuotaReached):
                fetch("XNAS:OTHER", NOW + timedelta(minutes=59, seconds=55))
            with store.connect() as db:
                self.assertIsNone(db.execute("SELECT attempted FROM company_sync WHERE instrument='XNAS:OTHER'").fetchone())
            self.assertEqual(len(calls), 1)
            self.assertEqual(fetch("XNAS:OTHER", NOW + timedelta(minutes=60, seconds=1)), 4)
        with store.connect() as db:
            counts = db.execute("SELECT attempts, body_bytes FROM public_request_usage WHERE source_key='sec:company'").fetchone()
            self.assertEqual(counts, (2, len(body)))

    def test_manual_sync_uses_shared_budget_and_only_lists_eligible_instruments(self):
        self.enterContext(patch.dict("os.environ", {
            "RICHMAN_DATA_MODE": "live", "RICHMAN_PUBLIC_REQUESTS_PER_DAY": "1",
        }, clear=True))
        store = ResearchStore(Path(self.enterContext(TemporaryDirectory())) / "screen.sqlite")
        app = create_app(provider=DemoUsEquityProvider(), research_store=store)
        engine = app.state.research
        engine.now = lambda: NOW
        client = self.enterContext(TestClient(app, base_url="http://127.0.0.1:8000", client=("127.0.0.1", 61000)))
        with patch("backend.company_financials.sec_identity", side_effect=lambda _, key: CIK if key == AAPL else None), \
                patch("backend.company_financials.collect", return_value=apple()) as collect:
            initial = client.get(ROOT + "/quality").raise_for_status().json()
            self.assertEqual(initial["secSyncIds"], [AAPL])
            self.assertFalse(initial["readOnly"])
            self.assertEqual(collect.call_count, 0)
            url = ROOT + "/XNAS%3AAAPL/sync"
            self.assertEqual(client.post(url).status_code, 403)
            self.assertGreater(client.post(url, headers=HEADERS).raise_for_status().json()["added"], 0)
            self.assertEqual(client.post(url, headers=HEADERS).json()["detail"], "company_sync_wait")
            engine.now = lambda: NOW + timedelta(minutes=3)
            blocked = client.post(url, headers=HEADERS)
            self.assertEqual((blocked.status_code, blocked.json()["detail"]), (429, "company_sec_quota"))
            with store.connect() as db:
                saved = db.execute("SELECT attempted, succeeded FROM company_sync WHERE instrument=?", (AAPL,)).fetchone()
                self.assertEqual(saved, (NOW.isoformat(), NOW.isoformat()))
            after = client.get(ROOT + "/quality").raise_for_status().json()
            match = next(r for r in after["rows"] if r["instrumentId"] == AAPL)
            self.assertEqual(match["rolling"]["operatingChange"], 9124)
            history = ROOT + "/XNAS%3AAAPL/quality/history"
            series = client.get(history + "?source=sec").raise_for_status().json()
            self.assertEqual(series["source"], "sec")
            self.assertEqual(series["rows"][0]["rolling"], match["rolling"])
            self.assertEqual(series["rows"][0]["current"]["end"], "2025-03-29")
            self.assertEqual(series["rows"][2]["current"]["end"], "2024-09-28")
            self.assertEqual(client.get(history + "?source=yahoo").json()["rows"], [])
            self.assertEqual(client.get(history + "?source=demo").json()["rows"], [])
            self.assertEqual(client.get(history + "?source=bad").status_code, 422)
            self.assertEqual(client.get(ROOT + "/ARCX%3ASPY/quality/history").status_code, 404)
            self.assertEqual(collect.call_count, 1)
            with patch.object(store, "read_only", True):
                self.assertEqual(client.get(ROOT + "/quality").raise_for_status().json()["secSyncIds"], [])


# Freeze the cutoff, independently read original USD contexts and reconcile
# the two rolling statements without consuming data from newer accessions.
PERIODS = {
    "0000320193": ("2025-01-31", "2025-05-02", "2025-08-01", "2025-10-31", "2026-01-30"),
    "0000723125": ("2025-03-21", "2025-06-26", "2025-10-03", "2025-12-18", "2026-03-19"),
    "0000789019": ("2025-01-29", "2025-04-30", "2025-07-30", "2025-10-29", "2026-01-28"),
    "0001018724": ("2025-02-07", "2025-05-02", "2025-08-01", "2025-10-31", "2026-02-06"),
    "0001045810": ("2025-02-26", "2025-05-28", "2025-08-27", "2025-11-19", "2026-02-25"),
    "0001652044": ("2025-02-05", "2025-04-25", "2025-07-24", "2025-10-30", "2026-02-05"),
}


@skipUnless(getenv("RICHMAN_SEC_FACTS_DIR"), "Supply local SEC Company Facts snapshots for the six issuers")
class PublicStatementTest(TestCase):
    def test_reported_amounts_and_trailing_comparisons(self):
        for cik, days in PERIODS.items():
            body = (Path(getenv("RICHMAN_SEC_FACTS_DIR")) / f"CIK{cik}.json").read_bytes()
            facts = json.loads(body)["facts"]["us-gaap"]
            purchase = ALT if cik in ("0001018724", "0001045810") else TAGS[-1]
            fields = (("Revenues", TAGS[0]), (TAGS[2],), (TAGS[4],), (purchase,))
            for day in days:
                with self.subTest(cik=cik, day=day):
                    now = datetime.fromisoformat(day).replace(hour=23, tzinfo=UTC)
                    result = company_quality(cik, parse_facts(body, cik, now.date(), now), now, False)
                    self.assertIsNotNone(result.rolling)
                    self.assertEqual(result.rolling.purchaseBasis, "productivePurchases" if purchase == ALT else "capex")
                    windows = []
                    for window in (result.rollingEvidence.current, result.rollingEvidence.prior):
                        totals = [Decimal(0)] * 4
                        for term in window.terms:
                            self.assertLessEqual(term.available, now.date())
                            for i, names in enumerate(fields):
                                values = {r["val"] for tag in names for r in facts.get(tag, {}).get("units", {}).get("USD", [])
                                          if r["accn"] == term.reference.split()[-1] and r.get("start") == str(term.start)
                                          and r["end"] == str(term.end) and r["filed"] <= day}
                                self.assertEqual(len(values), 1)
                                totals[i] += Decimal(str(values.pop())) * (-1 if term.subtract else 1) / 1_000_000
                        self.assertEqual(list(map(float, totals)), [window.revenue, window.operating, window.cash, window.capex])
                        windows.append(totals)
                    (rev, op, cash, capex), (base, old_op, old_cash, old_capex) = windows
                    self.assertAlmostEqual(result.rolling.marginChangePp, float((op/rev - old_op/base) * 100))
                    self.assertAlmostEqual(result.rolling.operatingChange, float(op - old_op))
                    self.assertAlmostEqual(result.rolling.cashChange, float(cash - capex - old_cash + old_capex))

    def test_history_matches_eight_independently_truncated_archives_per_issuer(self):
        for cik, dates in PERIODS.items():
            body = (Path(getenv("RICHMAN_SEC_FACTS_DIR")) / f"CIK{cik}.json").read_bytes()
            now = datetime.fromisoformat(dates[-1]).replace(hour=23, tzinfo=UTC)
            history = quality_history(cik, parse_facts(body, cik, now.date(), now), now, False)
            self.assertEqual(history.source, "sec")
            self.assertEqual(len({row.current.end for row in history.rows}), 8)
            for row in history.rows:
                with self.subTest(cik=cik, end=row.current.end):
                    filed = row.current.filed
                    then = datetime.combine(filed, now.timetz())
                    direct = company_quality(cik, parse_facts(body, cik, filed, then), then, False)
                    self.assertEqual(row.current.reference, direct.current.reference)
                    self.assertEqual(row.rolling, direct.rolling)
                    self.assertEqual(row.bridge, direct.bridge)
                    self.assertLessEqual(row.rolling.comparisonAfter, filed)
                    self.assertTrue(all(term.observed == now for term in row.rollingEvidence.prior.terms))
                    if cik == "0001045810" and str(row.current.end) in ("2024-04-28", "2024-07-28"):
                        self.assertIsNone(row.rolling.cashChange)
                        self.assertIsNotNone(row.rolling.operatingChange)
