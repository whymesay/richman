import json
from datetime import UTC, datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import IsolatedAsyncioTestCase
from unittest.mock import Mock, patch

from backend.market import US_EQUITY_INSTRUMENTS
from backend.polymarket import PredictionMarkets
from backend.polymarket_source import DEMO_OPEN, DemoPolymarket
from backend.research import ResearchEngine
from backend.research_mcp import financial_events, market_research, research_history
from backend.research_models import MonitorDraft, PolymarketTracking
from backend.research_sources import SourceBatch, SourceDocument
from backend.research_store import ResearchStore
from backend.research_tools import EmptyArguments, LimitArguments, ToolContext, _history, _latest_report


NOW = datetime(2026, 12, 1, 15, tzinfo=UTC)
MU, AMD = "XNAS:MU", "XNAS:AMD"


class ReportScopeTest(IsolatedAsyncioTestCase):
    def setUp(self):
        database = Path(self.enterContext(TemporaryDirectory())) / "research.sqlite3"
        self.enterContext(patch.dict("os.environ", {
            "RICHMAN_RESEARCH_DB": str(database), "RICHMAN_RESEARCH_INSTRUMENTS": MU,
        }, clear=True))
        self.store = ResearchStore(database)
        self.addCleanup(self.store.close)
        self.markets = PredictionMarkets(DemoPolymarket(), now=lambda: NOW)
        instruments = {item.id: item for item in US_EQUITY_INSTRUMENTS if item.id in (MU, AMD)}
        self.sources = Mock(collect=Mock(return_value=SourceBatch()))
        self.engine = ResearchEngine(self.store, instruments, Mock(return_value=None),
                                     sources=self.sources, clock=lambda: NOW)

    async def test_demo_quote_hides_local_association_until_mcp_is_authorized(self):
        reason = "用户填写的关联依据"
        self.sources.collect.return_value = SourceBatch(documents=[SourceDocument(
            id="private", title="自定义订阅的消息", source="rss:private", kind="report", publisher="example",
            publishedAt=NOW, url="https://example.test/news", instruments=[AMD],
        )])
        monitor = self.store.save_monitor(MonitorDraft(
            name="自定义任务", trigger="probability", conditionId=DEMO_OPEN, instruments=[AMD],
            polymarketTracking=PolymarketTracking(associationReason=reason),
        ), NOW)
        report = await self.engine.run(monitor.period, self.markets, monitor)
        public = market_research()
        quote, = public["evidence"]
        self.assertEqual((quote["id"], quote["value"]), (public["marks"][0]["evidenceId"], public["marks"][0]["value"]))
        self.assertEqual(quote["polymarket"]["conditionId"], DEMO_OPEN)
        self.assertIsNone(quote["polymarket"]["association"])
        self.assertEqual(quote["instruments"], [])
        self.assertNotIn(reason, json.dumps(public, ensure_ascii=False))
        self.assertEqual(financial_events(), [])
        with patch.dict("os.environ", {"RICHMAN_MCP_LOCAL_DATA": "1"}):
            local = market_research()
            self.assertEqual(local, report.model_dump(mode="json", exclude={"modelDiagnostic"}))
            full = next(item for item in local["evidence"] if item["id"] == quote["id"])
            self.assertEqual(full["polymarket"]["association"]["reason"], reason)
            self.assertIn(reason, full["detail"])
            self.assertEqual(full["instruments"], [AMD])
            self.assertEqual(financial_events()[0]["title"], "自定义订阅的消息")

    async def test_model_diagnostics_stay_out_of_mcp_and_research_tool_inputs(self):
        report = await self.engine.run("intraday", self.markets)
        summary, = self.store.history(1)
        self.assertIsNotNone(summary.modelDiagnostic)
        context = ToolContext(self.engine, frozenset(), NOW)
        for access in ("0", "1"):
            with patch.dict("os.environ", {"RICHMAN_MCP_LOCAL_DATA": access}):
                for item in (research_history()[0], market_research(), _history(context, LimitArguments()).data[0],
                             _latest_report(context, EmptyArguments()).data):
                    self.assertEqual(item["id"], report.id)
                    self.assertNotIn("modelDiagnostic", item)

    async def test_scheduled_report_accounts_for_all_failed_targets_once(self):
        self.store.follow_instrument(MU)
        for instruments in ([], [AMD], [MU]):
            with self.subTest(instruments=instruments):
                monitor = self.store.save_monitor(MonitorDraft(name="定时任务", instruments=instruments), NOW)
                report = await self.engine.run(monitor.period, self.markets, monitor, scheduled=True)
                unavailable = [item.venue for item in self.store.report(report.id).sources
                               if item.source == "instrument" and item.status == "unavailable"]
                self.assertCountEqual(unavailable, {MU, *instruments})
