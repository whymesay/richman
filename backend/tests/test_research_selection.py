from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from fastapi.testclient import TestClient
import polars as pl

from backend import alphapilot, company_agent
from backend.app import create_app
from backend.demo import DemoUsEquityProvider
from backend.market import US_EQUITY_INSTRUMENTS
from backend.research_selection import collect_selections
from backend.research_sources import SourceBatch
from backend.research_store import ResearchStore
from backend.tests.test_research_model import completion, model_server, observation


NOW = datetime(2026, 12, 1, 17, tzinfo=UTC)
MU = next(item for item in US_EQUITY_INSTRUMENTS if item.symbol == "MU")
ROOT = "/api/v1/research"


class ResearchSelectionTest(TestCase):
    def setUp(self):
        self.dir = Path(self.enterContext(TemporaryDirectory()))
        self.env = self.enterContext(patch.dict("os.environ", {
            "RICHMAN_DATA_MODE": "live", "RICHMAN_EQUITY_VENDORS": "yfinance,alphapilot",
            "RICHMAN_RESEARCH_INSTRUMENTS": MU.id,
        }, clear=True))
        self.paths = {}
        self.partition = self.enterContext(patch.object(alphapilot, "_partition", side_effect=self.file))
        self.save("ciks/us", symbol=["MU", "MU"], cik=["OLD", "NEW"],
                  **{"from": [datetime(2024, 1, 1), datetime(2026, 1, 1)], "to": [datetime(2025, 12, 31), datetime(2026, 11, 30)]})
        self.save("index_members/us", index=["sp500", "nasdaq100", "dowjones"], symbol=["MU"] * 3,
                  start=[NOW.date(), date(2025, 1, 1), date(2026, 1, 1)], end=[None, NOW.date(), None])
        self.save("financials/us/2026", cik=["NEW"] * 4 + ["OLD", "NEW"],
                  item=["revenue", "net_income", "operating_cash_flow", "net_income", "revenue", "revenue"],
                  start=[date(2026, 1, 1)] * 3 + [date(2026, 7, 1)] * 3, end=[date(2026, 9, 30)] * 6,
                  span=["9M"] * 3 + ["Q"] * 3, unit=["USD"] * 6, form=["10-Q"] * 5 + ["10-Q/A"],
                  accn=["original"] * 4 + ["other", "future"], value=[100., 25., -25., 800., 900., 700.],
                  available=[datetime(2026, 11, 1)] * 4 + [datetime(2026, 11, 2), datetime(2026, 12, 1, 18)])

    def save(self, key, **columns):
        path = self.dir / (key.replace("/", "_") + ".parquet")
        pl.DataFrame(columns).write_parquet(path)
        self.paths[key] = path

    def file(self, key):
        if key not in self.paths:
            raise OSError("offline")
        return self.paths[key]

    def test_filing_cutoff_period_consistency_and_index_boundaries(self):
        selections, evidence, limits = collect_selections([MU], NOW)
        self.assertFalse(limits)
        row = selections[MU.id]
        self.assertEqual(row.membersOf, ["标普500", "道指"])
        self.assertEqual((row.profitPoints, row.cashFlowPoints, row.indexPoints, row.score), (12, -10, 5, 57))
        self.assertIn("original", evidence[0].detail)
        self.assertNotIn("800", evidence[0].detail)
        self.assertNotIn("future", evidence[0].detail)
        self.assertEqual(evidence[0].id, row.evidenceId)

    def test_independent_failures_no_index_only_score_or_zero_filled_financials(self):
        path = self.paths.pop("index_members/us")
        rows, _, limits = collect_selections([MU], NOW)
        self.assertEqual(rows[MU.id].score, 52)
        self.assertEqual(rows[MU.id].checkedIndexes, [])
        self.assertEqual(len(limits), 3)
        self.paths["index_members/us"] = path
        del self.paths["financials/us/2026"]
        rows, _, limits = collect_selections([MU], NOW)
        self.assertIsNone(rows[MU.id].score)
        self.assertIn("暂停", limits[0])
        self.assertEqual(collect_selections([], NOW), ({}, [], []))

    def test_new_year_uses_prior_disclosures_and_same_period_balance_sheet(self):
        self.save("ciks/us", symbol=["MU"], cik=["NEW"],
                  **{"from": [datetime(2026, 1, 1)], "to": [datetime(2027, 1, 5)]})
        path = self.paths["financials/us/2026"]
        frame = pl.read_parquet(path).head(4)
        instant = frame.head(1).with_columns(pl.lit(None, dtype=pl.Date).alias("start"), pl.lit("I").alias("span"),
                                            pl.lit("total_assets").alias("item"), pl.lit(850.).alias("value"))
        pl.concat([frame, instant]).write_parquet(path)
        future = frame.with_columns(pl.lit(datetime(2027, 1, 6)).alias("available"))
        future.write_parquet(self.dir / "next.parquet")
        self.paths["financials/us/2027"] = self.dir / "next.parquet"
        rows, evidence, _ = collect_selections([MU], datetime(2027, 1, 5, tzinfo=UTC))
        self.assertEqual(rows[MU.id].availableAt.year, 2026)
        self.assertEqual(rows[MU.id].score, 57)
        self.assertIn("总资产 850", evidence[0].detail)

    def test_no_scoring_with_expired_period_or_inconsistent_currency(self):
        path = self.paths["financials/us/2026"]
        frame = pl.read_parquet(path)
        frame.with_columns(pl.when(pl.col("item") == "net_income").then(pl.lit("EUR"))
                           .otherwise(pl.col("unit")).alias("unit")).write_parquet(path)
        rows, evidence, _ = collect_selections([MU], NOW)
        self.assertIsNone(rows[MU.id].score)
        self.assertIn("口径冲突", evidence[0].detail)
        frame.with_columns(pl.lit(date(2026, 2, 1)).alias("end")).write_parquet(path)
        self.assertIsNone(collect_selections([MU], NOW)[0][MU.id].score)

    def start(self):
        provider = DemoUsEquityProvider()
        snapshot = provider.snapshot(MU.id)
        meta = snapshot.market_meta.model_copy(update={"source": "yfinance", "through": NOW, "fetchedAt": NOW})
        provider._snapshots[MU.id] = replace(snapshot, market_meta=meta, news=[])
        app = create_app(provider, research_store=ResearchStore(self.dir / "local.db"))
        self.engine = app.state.research
        self.engine.now = lambda: NOW
        self.engine.use_derivatives = False
        self.enterContext(patch.object(self.engine, "_collect_sources", return_value=SourceBatch()))
        self.client = self.enterContext(TestClient(app))

    def test_monitor_model_archive_company_and_action_score_share_evidence(self):
        with model_server(observation(), (200, completion('{"edits":[]}'))) as server:
            self.env.update(RICHMAN_LOCAL_MODEL_URL=f"http://127.0.0.1:{server.server_port}/v1", RICHMAN_LOCAL_MODEL="fixture")
            self.start()
            monitor = self.client.post(f"{ROOT}/monitors", json={"name": "美股", "instruments": [MU.id]}).raise_for_status().json()
            report = self.client.post(f"{ROOT}/monitors/{monitor['id']}/run").raise_for_status().json()
            self.assertEqual(report["method"], "local_model")
            payload = json.loads(server.requests[0][2]["messages"][1]["content"])
            self.assertIn("AlphaPilot", payload["question"])
            self.assertIn("标普500", payload["evidence"][0]["title"])
            self.assertIn("经营现金流", payload["evidence"][0]["detail"])
            self.assertEqual(len(server.requests), 2)
            review = json.loads(server.requests[1][2]["messages"][1]["content"])
            self.assertEqual([item["ref"] for item in review["evidence"]], ["E1"])
            self.assertTrue(all(item["refs"] == ["E1"] for item in review["items"]))
            self.assertNotIn("max_tokens", server.requests[1][2])
        selection = report["stockSelections"][MU.id]
        ref = selection["evidenceId"]
        self.assertEqual(report["reading"]["summary"][0]["evidenceIds"], [ref])
        self.paths.clear()
        self.partition.reset_mock()
        screen = self.client.get(f"{ROOT}/screener", params={"reportId": report["id"]}).raise_for_status().json()
        self.assertEqual(screen["rows"][0]["selection"], selection)
        dashboard = self.client.get(f"{ROOT}/autopilot").raise_for_status().json()
        action = next(a for a in dashboard["actions"] if a["instrumentId"] == MU.id)
        self.assertIn(ref, action["reportEvidenceIds"])
        self.assertIn("+1.4", action["rationale"])
        with patch("backend.research_autopilot.archived_selections", return_value={}):
            baseline = self.client.get(f"{ROOT}/autopilot").raise_for_status().json()
        original = next(a for a in baseline["actions"] if a["instrumentId"] == MU.id)
        self.assertEqual(action["action"], original["action"])
        self.assertAlmostEqual(action["score"] - original["score"], 1.4, places=2)
        with patch.object(company_agent.feeds, "refresh", return_value=[]), patch.object(company_agent, "suggested_peer", return_value=None):
            facts, _, assessment, *_ = company_agent._prepare(self.engine, MU.id, NOW)
            citation = next(item for item in facts if item.source == "AlphaPilot")
            self.assertIn("original", citation.detail)
            self.assertTrue(any(citation.id in point.refs for point in assessment.points))
        self.partition.assert_not_called()
        self.engine.now = lambda: NOW + timedelta(days=8)
        action = self.client.get(f"{ROOT}/autopilot").raise_for_status().json()["actions"][0]
        self.assertEqual(action["action"], "review")
        self.assertNotIn(ref, action["reportEvidenceIds"])

    def test_rules_and_opt_out(self):
        self.start()
        result = self.client.post(f"{ROOT}/run", json={"period": "close"}).raise_for_status().json()
        self.assertTrue(any("AlphaPilot" in item["text"] for item in result["reading"]["summary"]))
        self.partition.reset_mock()
        self.env["RICHMAN_EQUITY_VENDORS"] = "yfinance"
        result = self.client.post(f"{ROOT}/run", json={"period": "weekly"}).raise_for_status().json()
        self.assertEqual(result["stockSelections"], {})
        self.env.update(RICHMAN_DATA_MODE="demo", RICHMAN_EQUITY_VENDORS="alphapilot")
        self.assertFalse(self.engine.alphapilot_enabled())
        self.partition.assert_not_called()
