from datetime import timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from fastapi.testclient import TestClient

from backend.app import create_app
from backend.company_records import Citation
from backend.company_valuation import valuation_inputs
from backend.demo import DEMO_FETCHED_AT, DemoUsEquityProvider
from backend.equity_opinions import OpinionReferences
from backend.equity_outlook import equity_outlook
from backend.market import overview_for
from backend.research_store import ResearchStore

NOW = DEMO_FETCHED_AT
ID = "XNAS:AAPL"
ROOT = "/api/v1/research/equity-opinions"
DETAIL = ROOT + "/XNAS%3AAAPL"
OVERVIEW = "/api/v1/instruments/XNAS%3AAAPL/overview"


class AnchoredOpinionTest(TestCase):
    def setUp(self):
        self.enterContext(patch.dict("os.environ", {"RICHMAN_DATA_MODE": "demo"}, clear=True))
        self.path = Path(self.enterContext(TemporaryDirectory())) / "personal.sqlite"
        self.provider = DemoUsEquityProvider()
        self.app = create_app(provider=self.provider, research_store=ResearchStore(self.path))
        self.app.state.research.now = lambda: NOW
        self.body = {"demo": True, "revision": 0, "direction": "bullish", "note": "Review operating leverage"}

    def test_only_displayed_reference_is_accepted_never_calls_provider_on_save_and_reopens(self):
        with TestClient(self.app) as client:
            view = client.get(OVERVIEW).raise_for_status().json()
            body = {**self.body, "snapshotId": view["snapshotId"]}
            with patch.object(self.provider, "snapshot", side_effect=AssertionError("no new data for a private note")):
                item = client.put(DETAIL, json=body).raise_for_status().json()
                anchor = item["anchor"]
                self.assertEqual(anchor, {"snapshotId": view["snapshotId"], "source": "demo",
                                             "currency": "USD", "signal": view["outlook"]["signal"]})
                self.assertEqual(anchor["signal"]["direction"], "bearish")
                self.assertEqual(item["direction"], "bullish")
                listing = client.get(ROOT).raise_for_status().json()["entries"]
                self.assertEqual(listing, [{**item, "note": None, "anchor": None}])
                self.assertEqual(client.put(DETAIL, json=body).json()["detail"], "opinion_changed")
            self.assertNotIn(self.body["note"], client.get(OVERVIEW).text)
        reopened = create_app(provider=self.provider, research_store=ResearchStore(self.path))
        with TestClient(reopened) as client:
            history = client.get(ROOT, params={"instrument": ID}).raise_for_status().json()
            self.assertEqual(history["entries"], [item])
            # The historical anchor persists. A new revision needs its own display.
            stale = client.put(DETAIL, json={**body, "revision": 1})
            self.assertEqual((stale.status_code, stale.json()["detail"]), (409, "opinion_snapshot_changed"))
            cleared = client.put(DETAIL, json={"demo": True, "revision": 1, "direction": None})
            self.assertIsNone(cleared.raise_for_status().json()["anchor"])

    def test_rejects_arbitrary_price_other_symbol_wrong_snapshot_or_a_cleared_direction(self):
        with TestClient(self.app) as client:
            view = client.get(OVERVIEW).raise_for_status().json()
            body = {**self.body, "snapshotId": view["snapshotId"]}
            for path, fields in [(ROOT + "/ARCX%3ASPY", {}), (DETAIL, {"snapshotId": "a" * 64})]:
                result = client.put(path, json={**body, **fields})
                self.assertEqual((result.status_code, result.json()["detail"]), (409, "opinion_snapshot_changed"))
            for extra in ({"anchor": view["outlook"]["signal"]}, {"price": 60}, {"snapshotId": "x"},
                          {"direction": None, "note": None}):
                self.assertEqual(client.put(DETAIL, json={**body, **extra}).status_code, 422)
            self.assertEqual(client.get(ROOT).json()["entries"], [])
            legacy = client.put(DETAIL, json=self.body).raise_for_status().json()
            with self.app.state.research.store.connect() as db:
                db.execute("UPDATE equity_opinion SET data=json_remove(data, '$.anchor')")
            self.assertEqual(client.get(ROOT, params={"instrument": ID}).json()["entries"], [legacy])
            self.assertIsNone(legacy["anchor"])

    def test_rejects_rolled_session_missing_signal_and_wrong_mode(self):
        quotes = OpinionReferences()
        view = overview_for(self.provider.instruments()[0], self.provider.snapshot(ID))
        view.marketMeta.source = "test"
        outlook = equity_outlook(view, None, NOW)
        quotes.remember(view, outlook)
        self.assertIsNotNone(quotes.resolve(ID, view.snapshotId, False, NOW))
        self.assertIsNone(quotes.resolve(ID, view.snapshotId, True, NOW))
        self.assertIsNone(quotes.resolve(ID, view.snapshotId, False, NOW + timedelta(days=1)))
        quotes.remember(view, None)
        self.assertIsNone(quotes.resolve(ID, view.snapshotId, False, NOW))

    def test_demo_valuation_uses_actual_fixture_close_and_does_not_leak_live_inputs(self):
        with TestClient(self.app) as client:
            view = client.get(OVERVIEW).raise_for_status().json()
            last = view["bars"][-1]
            page = client.get("/api/v1/research/companies", params={"instrument": ID}).raise_for_status().json()
            self.assertEqual(page["valuationInputs"], {
                "price": {"value": last["close"], "source": "demo", "date": last["sessionDate"], "url": None},
                "trailingEps": None,
            })

    def test_only_recent_same_company_valid_dollar_observations_are_eligible(self):
        store = self.app.state.research.store
        self.addCleanup(store.close)
        with store.connect() as db:
            def put(key, value, day=NOW, observed=NOW, source="Yahoo Finance"):
                item = Citation(id=key, title="Sample", date=day.date(), source=source, url=None, detail=value)
                db.execute("INSERT OR REPLACE INTO company_source VALUES(?,?,?,?)",
                           (ID, key, observed.isoformat(), item.model_dump_json()))

            put("quote", "100")
            put("eps", "5")
            result = valuation_inputs(db, (False, ID), NOW)
            self.assertEqual((result.price.value, result.trailingEps.value), (100, 5))
            self.assertIsNone(valuation_inputs(db, (False, "XNAS:MSFT"), NOW).price)
            self.assertIsNone(valuation_inputs(db, (True, ID), NOW).trailingEps)
            self.assertIsNone(valuation_inputs(db, (True, ID), NOW - timedelta(days=2)).price)
            self.assertIsNone(valuation_inputs(db, (False, ID), NOW + timedelta(days=8)).price)
            put("quote", "10", observed=NOW + timedelta(minutes=1))
            self.assertIsNone(valuation_inputs(db, (False, ID), NOW).price)
            for value in ("", "0", "-3", "nan", "Infinity", "not a number"):
                put("eps", value)
                self.assertIsNone(valuation_inputs(db, (False, ID), NOW).trailingEps)
            put("eps", "8", source="other")
            self.assertIsNone(valuation_inputs(db, (False, ID), NOW).trailingEps)
            put("eps", "9", day=NOW + timedelta(days=2))
            self.assertIsNone(valuation_inputs(db, (False, ID), NOW).trailingEps)
