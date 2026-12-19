from datetime import date, timedelta
import json
from unittest import TestCase
from unittest.mock import patch

from fastapi.testclient import TestClient

from backend.app import create_app
from backend.demo import DemoUsEquityProvider
from backend.research_balance import Balance
from backend.research_claude import ClaudeError, Packet, _parse
from backend.research_profit import ISSUERS
from backend.research_public import PublicBatch, PublicFact, balance_facts, refresh_feed
from backend.research_public_mcp import _snapshot
from backend.research_store import ResearchStore
from backend.research_working_capital import SUBJECT, coverage_facts, valid_working_capital
from backend.tests.test_research_claude import HEADERS, NOW, ROOT, result


def sample(company):
    def sheet(year, due):
        return Balance(asOf=date(year, 9, 30), cash=10_000_000, receivables=15_000_000, inventories=25_000_000,
                       currentAssets=75_000_000, currentLiabilities=due, assets=200_000_000,
                       liabilities=125_000_000, equity=75_000_000)

    pair = (sheet(2026, 50_000_000), sheet(2025, 100_000_000))
    anchor = PublicFact(label="营业收入", source=ISSUERS[company], basis="单季", value=100_000_000, unit="USD",
                        date=pair[0].asOf, url="https://example.org/quarter")
    return PublicBatch(facts=[anchor], balanceChecked=True, balance=pair, fingerprint="test")


def packet():
    facts = [f for issuer in sorted(ISSUERS) for f in coverage_facts(issuer, balance_facts(sample(issuer)))]
    return Packet(subject=SUBJECT, focus="workingCapital", demo=False, facts=facts)


class WorkingCapitalTest(TestCase):
    def test_roundtrip_projection_and_amounts_on_both_dates(self):
        view = packet()
        self.assertIsNone(view.evidence_issue(NOW))
        facts = view.facts
        self.assertEqual(len(facts), 56)
        self.assertEqual([f.value for f in facts[4:7]], [25e6, 1.5, .7])
        self.assertEqual([f.value for f in facts[11:14]], [-25e6, .75, .35])
        self.assertEqual(facts[30].label, "MU · 应收款项")
        self.assertLess(len(view.prompt().encode()), 6000)
        self.assertNotIn("https:", view.prompt())
        rows = []
        for group in json.loads(view.prompt())["groups"]:
            columns = group.pop("columns")
            for values in group.pop("rows"):
                rows.append({**group, **dict(zip(columns, values, strict=True))})
        self.assertEqual(rows, view.public_rows())
        self.assertIsNotNone(view.model_copy(update={"facts": facts[:14]}).evidence_issue(NOW))

    def test_recompute_all_derived_fields_and_refuse_injected_and_misaligned_columns(self):
        facts = packet().facts
        for index, entry in enumerate(facts):
            for update in ({"label": "arbitrary note"}, {"value": entry.value + 1}, {"basis": "extra"},
                           {"unit": "EUR"}, {"date": entry.date + timedelta(days=1)}):
                altered = list(facts)
                altered[index] = entry.model_copy(update=update)
                self.assertFalse(valid_working_capital(altered), (index, update))
        self.assertFalse(valid_working_capital(facts[1:]))
        self.assertFalse(valid_working_capital(facts + facts))
        self.assertFalse(coverage_facts("XNAS:MU", balance_facts(sample("XNAS:MSFT"))))

    def test_citations_require_both_latest_ratios_for_two_issuers(self):
        view, payload = packet(), result()
        for refs in (["E6", "E7"], ["E6", "E7", "E13", "E14"], ["E6", "E7", "E20", "E19"],
                     ["E6", "E7", "E27", "E28"]):
            payload["structured_output"]["observation"]["refs"] = refs
            with self.assertRaisesRegex(ClaudeError, "claude_invalid_citations"):
                _parse(payload, view, "call", NOW)
        payload["structured_output"]["observation"]["refs"] = ["E6", "E7", "E48", "E49"]
        self.assertEqual(_parse(payload, view, "call", NOW).model, "vendor/actual-model")

    def test_mcp_api_and_board_have_same_cached_only_inputs(self):
        with patch.dict("os.environ", {"RICHMAN_DATA_MODE": "live", "RICHMAN_POLYMARKET_MODE": "demo",
                                      "RICHMAN_RESEARCH_AUTO": "0", "RICHMAN_PUBLIC_REQUESTS_PER_DAY": "0"}, clear=True):
            store = ResearchStore()
            app = create_app(provider=DemoUsEquityProvider(), research_store=store)
            app.state.research.now = lambda: NOW
            with TestClient(app, base_url="http://127.0.0.1", client=("127.0.0.1", 1234)) as client:
                for issuer, key in ISSUERS.items():
                    with patch("backend.research_public.fetch_public", return_value=sample(issuer)):
                        refresh_feed(store, key, NOW)
                self.enterContext(patch("backend.research_public.fetch_public", side_effect=AssertionError))
                self.enterContext(patch("backend.research_claude._invoke", side_effect=AssertionError))
                view = client.get(ROOT + "/preview?focus=workingCapital").raise_for_status().json()
                self.assertTrue(view["eligible"])
                self.assertFalse(view["refreshable"])
                self.assertEqual(view["publicUsage"]["maxRequests"], 0)
                self.assertEqual(client.post(ROOT + "/refresh", headers=HEADERS, json={"focus": "workingCapital"}).json(), view)
                self.assertEqual(client.get(ROOT + "/preview?focus=workingCapital&instrument=XNAS:MU").status_code, 422)
                self.assertEqual(_snapshot(store, "workingCapital", NOW)["evidence"], json.loads(view["prompt"]))
                board = client.get(ROOT + "/board").raise_for_status().json()
                row = next(r for r in board["topics"] if r["id"] == "workingCapital")
                self.assertEqual(row["packet"], view["packet"])
