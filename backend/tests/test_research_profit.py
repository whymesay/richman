from datetime import UTC, date, datetime, timedelta
from pathlib import Path
import random
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from fastapi.testclient import TestClient

from backend.app import create_app
from backend.demo import DemoUsEquityProvider
from backend.research_claude import ClaudeError, Packet, _parse
from backend.research_profit import SUBJECT, bridge_facts
from backend.research_public import PublicBatch, refresh_feed, statement_facts
from backend.research_public_mcp import _snapshot
from backend.research_store import ResearchStore


NOW = datetime(2026, 12, 18, tzinfo=UTC)
ROOT = "/api/v1/research/claude"


def report(symbol="AAPL", current=(120, 78, 48), prior=(100, 60, 30)):
    source, title = {"AAPL": ("apple_ir", "苹果"), "MU": ("micron_ir", "美光")}[symbol]
    facts = []
    for year, values in zip((2026, 2025), (current, prior)):
        facts.extend(statement_facts(
            dict(zip(("营业收入", "毛利润", "营业利润"), values)), None, date(year, 9, 30), None, source,
            "https://example.org/quarter", title + "公告 · 单季 · 未审计",
        ))
    return facts


class ProfitBridgeTest(TestCase):
    def test_identity_including_negative_margins_and_rounding_residual(self):
        block = bridge_facts("XNAS:AAPL", report(), NOW.date())
        self.assertEqual([f.value for f in block], [100, 60, 30, 120, 78, 48, 6, 6, 6, 18])
        self.assertEqual([f.date.year for f in block], [2025] * 3 + [2026] * 7)
        self.assertEqual(block[6].start, block[0].date)
        randomizer = random.Random(2041)
        for _ in range(180):
            r0, r1 = (randomizer.randint(20, 500) for _ in range(2))
            g0, g1, o0, o1 = (randomizer.randint(-400, 400) for _ in range(4))
            sample = report(current=(r1, g1, o1), prior=(r0, g0, o0))
            values = bridge_facts("XNAS:AAPL", sample, NOW.date())
            scale, margin, expense, total = [f.value for f in values[6:]]
            self.assertAlmostEqual(scale, (r1 - r0) * (o0 / r0), delta=.501)
            self.assertAlmostEqual(margin, r1 * (g1 / r1 - g0 / r0), delta=.501)
            self.assertAlmostEqual(expense, r1 * ((g0 - o0) / r0 - (g1 - o1) / r1), delta=1.001)
            self.assertEqual(scale + margin + expense, total)
            self.assertEqual(total, o1 - o0)

    def test_reject_missing_ambiguous_stale_or_mixed_operands(self):
        facts = report()
        for data in (facts[1:], facts + facts[:1], report(current=(0, 60, 50)), report("MU")):
            self.assertEqual(bridge_facts("XNAS:AAPL", data, NOW.date()), [])
        for change in ({"unit": "EUR"}, {"date": NOW.date() + timedelta(days=1)}, {"source": "other"},
                       {"url": "https://example.org/other"}, {"basis": "全年"}, {"start": date(2026, 1, 1)}):
            with self.subTest(change=change):
                changed = [facts[0].model_copy(update=change), *facts[1:]]
                self.assertEqual(bridge_facts("XNAS:AAPL", changed, NOW.date()), [])

    def test_two_company_guard_and_reference_coverage(self):
        facts = bridge_facts("XNAS:AAPL", report(), NOW.date())
        packet = Packet(subject=SUBJECT, focus="profitBridge", demo=False, facts=facts)
        self.assertIn("至少", packet.evidence_issue())
        packet.facts.extend(bridge_facts("XNAS:MU", report("MU"), NOW.date()))
        self.assertIsNone(packet.evidence_issue())
        self.assertNotIn("example.org", packet.prompt())
        claim = {"text": "营业利润随收入增加。", "refs": ["E7", "E17"]}
        payload = {"modelUsage": {"vendor/test": {}}, "structured_output": {
            "observation": claim, "counterpoint": claim, "nextCheck": claim,
        }}
        self.assertEqual(_parse(payload, packet, "id", NOW).reading.observation.refs, claim["refs"])
        for citations in (["E7", "E8"], ["E1", "E11"], ["E7", "E20"]):
            claim["refs"] = citations
            with self.assertRaisesRegex(ClaudeError, "claude_invalid_citations"):
                _parse(payload, packet, "id", NOW)
        for change in ({"value": 9}, {"label": "private note"}, {"unit": "GBP"}, {"basis": "untrusted"}):
            changed = packet.model_copy(deep=True)
            changed.facts[6] = changed.facts[6].model_copy(update=change)
            self.assertTrue(changed.evidence_issue())

    def test_local_preview_and_mcp_agree_without_data_or_model_cost(self):
        folder = Path(self.enterContext(TemporaryDirectory()))
        store = ResearchStore(folder / "archive.db")
        self.enterContext(patch.dict("os.environ", {
            "RICHMAN_DATA_MODE": "live", "RICHMAN_RESEARCH_AUTO": "0", "RICHMAN_POLYMARKET_MODE": "demo",
            "RICHMAN_PUBLIC_REQUESTS_PER_DAY": "0",
        }, clear=True))
        app = create_app(provider=DemoUsEquityProvider(), research_store=store)
        app.state.research.now = lambda: NOW
        for instrument, key in (("AAPL", "apple_ir"), ("MU", "micron_ir")):
            with patch("backend.research_public.fetch_public", return_value=PublicBatch(
                    facts=report(instrument), fingerprint="test")):
                refresh_feed(store, key, NOW)
        self.enterContext(patch("backend.research_public.fetch_public", side_effect=AssertionError("network")))
        self.enterContext(patch("backend.research_claude._invoke", side_effect=AssertionError("model")))
        with TestClient(app, base_url="http://127.0.0.1", client=("127.0.0.1", 1234)) as client:
            preview = client.get(ROOT + "/preview?focus=profitBridge").raise_for_status().json()
            self.assertTrue(preview["eligible"])
            self.assertFalse(preview["refreshable"])
            self.assertEqual(len(preview["packet"]["facts"]), 20)
            self.assertEqual(preview["publicUsage"]["maxRequests"], 0)
            self.assertIn("XNAS:NVDA", str(preview["notices"]))
            self.assertEqual(client.post(ROOT + "/refresh", json={"focus": "profitBridge"},
                                         headers={"X-Richman-Action": "research"}).json(), preview)
            self.assertEqual(client.get(ROOT + "/preview?focus=profitBridge&instrument=XNAS:MU").status_code, 422)
            import json
            self.assertEqual(_snapshot(store, "profitBridge", NOW)["evidence"], json.loads(preview["prompt"]))
