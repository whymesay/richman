from datetime import timedelta
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch

from fastapi.testclient import TestClient

from backend.app import create_app
from backend.demo import DemoUsEquityProvider
from backend.research_alert_impact import projection, symbol_for
from backend.research_metrics import PositionAnalysis
from backend.research_store import ResearchStore
from backend.tests.test_research_grid import NOW

PATH = "/api/v1/research/portfolio/alert-impact"
HEADERS = {"X-Richman-Action": "research"}


def position(symbol, value, leverage=1., currency="USD", status="fresh"):
    return PositionAnalysis(instrumentId="XNAS:"+symbol, quantity=153., status=status,
                            currency=currency, priceDate=NOW.date(), marketValue=value,
                            sector="do not disclose", thesisId="private", leverage=leverage, entryPrice=12.34)


class ImpactTest(TestCase):
    def test_matched_exposure_includes_unmatched_fresh_denominators_only(self):
        rows = [position("MU", 50., 2.), position("NVDA", 150.), position("MSFT", 5000., status="stale"),
                position("AAPL", 800., currency="CAD"), position("QQQ", 4000., status="demo"),
                position("AMD", None, status="missing"), position("Z", 435.)]
        rows[-1].priceDate += timedelta(days=1)
        result = projection(rows, {"MU", "AAPL", "MSFT"}, NOW)
        self.assertEqual(result.matched, ["AAPL", "MSFT", "MU"])
        self.assertEqual(result.unavailable, 4)
        self.assertEqual([(s.symbol, s.currency, s.weight, s.leverageAdjusted) for s in result.shares],
                         [("MU","USD",.25,.50), ("AAPL","CAD",1,1)])
        for sensitive in ("private", "NVDA", "demo", "5000", "do not disclose", "entryPrice", "quantity", "marketValue"):
            self.assertNotIn(sensitive, result.model_dump_json())
        self.assertEqual(symbol_for("CRYPTO:BTC-USD"), "BTC")
        self.assertIsNone(symbol_for("OTHER:MU"))

    def test_only_paired_local_user_can_request_projection(self):
        self.enterContext(patch.dict(os.environ, {
            "RICHMAN_DATA_MODE": "live",
        }, clear=True))
        root = Path(self.enterContext(TemporaryDirectory()))
        public = ResearchStore(root / "public.sqlite3")
        personal = ResearchStore(root / "personal.sqlite3")
        app = create_app(provider=DemoUsEquityProvider(), research_store=personal, public_research_store=public)
        with TestClient(app, base_url="http://127.0.0.1", client=("127.0.0.1", 4900)) as session:
            with patch.object(personal,"priced_ledger", return_value=(SimpleNamespace(positions=[]),{})) as read:
                self.assertEqual(session.get(PATH+"?symbols=MU").status_code, 403)
                self.assertEqual(session.get(PATH+"?symbols=MU", headers={**HEADERS,"Origin":"https://example.org"}).status_code, 403)
                self.assertEqual(session.get(PATH+"?symbols=some%20note", headers=HEADERS).status_code, 422)
                radar = "/api/v1/research/radar"
                self.assertTrue(session.get(radar).raise_for_status().json()["localImpactAvailable"])
                read.assert_not_called()
                response = session.get(PATH + "?symbols=MU,NVDA", headers=HEADERS)
                self.assertEqual(response.status_code, 200)
                self.assertEqual(response.json()["shares"], [])
                self.assertEqual(response.headers["cache-control"],"no-store")
                read.assert_called_once()
                with patch.object(app.state.research, "public_store", personal):
                    self.assertFalse(session.get(radar).raise_for_status().json()["localImpactAvailable"])
                    self.assertEqual(session.get(PATH+"?symbols=MU", headers=HEADERS).status_code, 409)
                read.assert_called_once()
