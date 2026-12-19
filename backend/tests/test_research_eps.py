from datetime import UTC, date, datetime, timedelta
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from fastapi.testclient import TestClient

from backend.app import create_app
from backend.demo import DemoUsEquityProvider
from backend.research_claude import ClaudeError, Packet, _parse
from backend.research_eps import SUBJECT, eps_facts, valid_eps
from backend.research_public import PublicBatch, PublicFact, refresh_feed
from backend.research_public_mcp import _snapshot
from backend.research_share_rows import ShareRow, apple_shares, read_shares
from backend.research_store import ResearchStore


NOW = datetime(2026, 12, 18, tzinfo=UTC)
ROOT = "/api/v1/research/claude"


def sample(source="apple_ir"):
    return PublicBatch(fingerprint="test", sharesChecked=True,
        facts=[PublicFact(label="净利润", basis="单季 · 未审计", date=date(year, 9, 30), unit="USD",
                          value=amount * 1e6, source=source, url="https://example.org/quarter")
               for year, amount in [(2026, 300), (2025, 200)]],
        shares=(ShareRow(basicShares=115000000, dilutedShares=120000000, basicCents=261, dilutedCents=250),
                ShareRow(basicShares=99000000, dilutedShares=100000000, basicCents=202, dilutedCents=200)))


class EpsTests(TestCase):
    def test_announcement_precision_and_micron_column(self):
        rows = [["Earnings per share"], ["Basic", "41.64", "8.34", "4.66"], ["Diluted", "41.19", "8.12", "4.60"],
                ["Number of shares used in per share calculations"], ["Basic", "1,134", "1,133", "1,125"],
                ["Diluted", "1,146", "1,144", "1,138"]]
        pair = read_shares("micron_ir", rows, 3)
        self.assertEqual(pair[1].dilutedShares, 1138000000)
        batch = sample("micron_ir")
        batch.shares = tuple(pair)
        batch.facts[0].value, batch.facts[1].value = 47211e6, 5240e6
        block = eps_facts("XNAS:MU", batch, NOW.date())
        self.assertTrue(valid_eps(block))
        self.assertEqual([f.value for f in block[-4:]], [36.8814, -.2896, -.0018, 36.59])
        self.assertEqual(read_shares("micron_ir", rows + [rows[-1]], 3), [])
        rows[1][1] = "41.641"
        self.assertEqual(read_shares("micron_ir", rows, 3), [])
        self.assertEqual(apple_shares(["", "", "In millions"], 2), [])

    def test_reject_ambiguous_or_inconsistent_denominators(self):
        batch = sample()
        block = eps_facts("XNAS:AAPL", batch, NOW.date())
        self.assertEqual([f.value for f in block[-4:]], [1, -.5, 0, .5])
        for update in ({"basicCents": 259}, {"basicCents": 260, "dilutedShares": 120400000}, {"dilutedShares": 119000000}, {"basicShares": 115000001},
                       {"basicShares": 121000000}, {"dilutedCents": 260}, {"dilutedShares": 120000}):
            changed = sample()
            changed.shares = (changed.shares[0].model_copy(update=update), changed.shares[1])
            with self.subTest(update=update):
                self.assertFalse(eps_facts("XNAS:AAPL", changed, NOW.date()))
        for change in ({"unit": "EUR"}, {"basis": "单季 · 非 GAAP"}, {"date": NOW.date() + timedelta(days=1)},
                       {"url": None}, {"start": date(2026, 1, 1)}, {"source": "micron_ir"}, {"value": -300e6}):
            changed = sample()
            changed.facts[0] = changed.facts[0].model_copy(update=change)
            self.assertFalse(eps_facts("XNAS:AAPL", changed, NOW.date()))
        self.assertFalse(valid_eps(block + block))
        for i in range(14):
            edited = block.copy()
            edited[i] = block[i].model_copy(update={"value": block[i].value + .0001})
            self.assertFalse(valid_eps(edited))

    def test_same_company_refs_and_prompt(self):
        packet = Packet(subject=SUBJECT, focus="perShare", demo=False,
                        facts=eps_facts("XNAS:AAPL", sample(), NOW.date()))
        self.assertIn("至少", packet.evidence_issue())
        packet.facts += eps_facts("XNAS:MU", sample("micron_ir"), NOW.date())
        self.assertIsNone(packet.evidence_issue())
        self.assertNotIn("example.org", packet.prompt())
        claim = {"text": "股数变化抵消了部分利润带来的增幅。", "refs": ["E11", "E12"]}
        payload = {"modelUsage": {"vendor/test": {}}, "structured_output": {
            "observation": claim, "counterpoint": claim, "nextCheck": claim,
        }}
        self.assertEqual(_parse(payload, packet, "id", NOW).reading.observation.refs, claim["refs"])
        for citations in (["E11", "E26"], ["E11", "E14"], ["E1", "E2"]):
            claim["refs"] = citations
            with self.assertRaisesRegex(ClaudeError, "claude_invalid_citations"):
                _parse(payload, packet, "id", NOW)

    def test_local_only_preview(self):
        store = ResearchStore(Path(self.enterContext(TemporaryDirectory())) / "archive.db")
        self.enterContext(patch.dict("os.environ", {
            "RICHMAN_DATA_MODE": "live", "RICHMAN_RESEARCH_AUTO": "0", "RICHMAN_POLYMARKET_MODE": "demo",
            "RICHMAN_PUBLIC_REQUESTS_PER_DAY": "0",
        }, clear=True))
        app = create_app(provider=DemoUsEquityProvider(), research_store=store)
        app.state.research.now = lambda: NOW
        for key in ("apple_ir", "micron_ir"):
            with patch("backend.research_public.fetch_public", return_value=sample(key)):
                refresh_feed(store, key, NOW)
        self.enterContext(patch("backend.research_public.fetch_public", side_effect=AssertionError("network")))
        self.enterContext(patch("backend.research_claude._invoke", side_effect=AssertionError("model")))
        with TestClient(app, base_url="http://127.0.0.1", client=("127.0.0.1", 1234)) as client:
            preview = client.get(ROOT + "/preview?focus=perShare").raise_for_status().json()
            self.assertTrue(preview["eligible"])
            self.assertFalse(preview["refreshable"])
            self.assertEqual(len(preview["packet"]["facts"]), 28)
            self.assertEqual(preview["publicUsage"]["maxRequests"], 0)
            self.assertEqual(client.post(ROOT + "/refresh", json={"focus": "perShare"},
                                         headers={"X-Richman-Action": "research"}).json(), preview)
            self.assertEqual(client.get(ROOT + "/preview?focus=perShare&instrument=XNAS:MU").status_code, 422)
            self.assertEqual(_snapshot(store, "perShare", NOW)["evidence"], json.loads(preview["prompt"]))
