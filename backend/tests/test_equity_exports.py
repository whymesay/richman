"""Exercise local study export, replay and the read-only stock viewer."""

import csv
import io
import json
import sqlite3
from collections import Counter
from datetime import UTC, datetime
from os import getenv
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase, skipUnless
from unittest.mock import patch

from fastapi.testclient import TestClient

from backend.research_store import ResearchStore
from backend.tests.test_company_sec_cash import CIK, statements
from backend.tests.test_equity_judgment import MARKET, NOW, STUDY, prices
from scripts.import_equities import fill
from scripts.preview_equities import ArchiveFeed, preview
from scripts.validate_equities import CIKS, run


class ExportTest(TestCase):
    def setUp(self):
        self.folder = Path(self.enterContext(TemporaryDirectory()))
        (self.folder / "facts").mkdir()
        (self.folder / "market").mkdir()
        (self.folder / "facts" / f"CIK{CIK}.json").write_text(json.dumps({
            "cik": int(CIK), "facts": {"us-gaap": statements()},
        }))
        (self.folder / "market/AAPL.json").write_text(prices().model_dump_json())
        (self.folder / "market/SPY.json").write_text(prices(MARKET).model_dump_json())
        self.path = self.folder / "export.sqlite3"

    def ingest(self):
        store = ResearchStore(self.path)
        self.addCleanup(store.close)
        result = run(self.folder, store, ["AAPL"], NOW)
        store.close()
        return result

    def test_read_only_replay_has_the_original_cutoff_and_provenance_without_raw_files(self):
        initial = self.ingest()
        self.assertEqual(initial["through"], str(NOW.date()))
        self.assertEqual(len(initial["inputSha256"]), 3)
        store = ResearchStore(self.path, read_only=True)
        self.addCleanup(store.close)
        before = self.path.read_bytes()
        replay = run(self.path, store, None, datetime(2027, 1, 10, tzinfo=UTC))
        self.assertEqual(initial, replay)
        self.assertEqual(before, self.path.read_bytes())
        with self.assertRaisesRegex(ValueError, "choose_distinct_companies"):
            run(self.path, store, ["AAPL", "AAPL"], NOW)
        with self.assertRaisesRegex(ValueError, "invalid_archived_market"):
            run(self.path, store, ["MSFT"], NOW)

    def test_preview_blocks_writes_and_streams_and_serves_deep_links(self):
        self.ingest()
        self.enterContext(patch.dict("os.environ", {"RICHMAN_DATA_MODE": "live"}, clear=True))
        static = self.folder / "web"
        static.mkdir()
        (static / "index.html").write_text("test UI")
        with patch("scripts.preview_equities.DIST", static), TestClient(preview(self.path)) as client:
            self.assertEqual(client.get("/").text, "test UI")
            self.assertEqual(client.head("/stocks?view=judgment").status_code, 200)
            self.assertEqual(client.get("/stocks", headers={"Accept": "application/json"}).status_code, 404)
            self.assertEqual(client.get("/assets/unknown.js").status_code, 404)
            response = client.get("/stocks/XNAS%3AAAPL?study=judgment", headers={"Accept": "text/html"})
            self.assertEqual(response.text, "test UI")
            self.assertEqual(client.get("/api/invalid").status_code, 404)
            self.assertEqual(client.get("/api/invalid", headers={"Accept": "text/html"}).status_code, 404)
            page = client.get(STUDY).raise_for_status().json()
            self.assertTrue(page["readOnly"])
            self.assertFalse(page["demo"])
            self.assertFalse(page["canUpdatePrices"])
            self.assertEqual(page["row"]["current"]["sessionDate"], "2026-11-30")
            self.assertEqual(page["expected"], str(NOW.date()))
            self.assertEqual(datetime.fromisoformat(page["checkedAt"]), NOW)
            self.assertNotEqual(page["row"]["current"]["issue"], "stale")
            self.assertEqual(client.post(STUDY + "/prices").json(), {"detail": "read_only_preview"})
            with client.websocket_connect("/api/v1/live/instruments/XNAS%3AAAPL") as connection:
                self.assertEqual(connection.receive()["code"], 1008)
        self.assertFalse(list(self.folder.glob("*.vapid")))

    def test_invalid_series_and_non_export_database_are_rejected(self):
        store = ResearchStore(self.path)
        self.addCleanup(store.close)
        (self.folder / "market/SPY.json").write_text(prices().model_dump_json())
        with self.assertRaisesRegex(ValueError, "invalid_market_export"):
            run(self.folder, store, ["AAPL"], NOW)
        with self.assertRaisesRegex(ValueError, "expected_validate_equities_export"):
            ArchiveFeed(store)

    def target(self):
        store = ResearchStore(self.folder / "terminal.sqlite3")
        self.addCleanup(store.close)
        with store.connect() as db:
            db.execute("INSERT INTO company_filing VALUES(?,?,?,?,?)",
                       ("XNAS:AAPL", "yahoo", "kept", NOW.isoformat(), "{}"))
        return store

    def test_local_fill_previews_without_writing_and_preserves_prior_rows(self):
        self.ingest()
        target = self.target()
        plan = fill(self.path, target.path, NOW)
        self.assertEqual((plan["applied"], plan["priceSeries"], plan["issuers"]), (False, 2, 1))
        self.assertGreater(plan["financialRows"], 0)
        with target.connect() as db:
            self.assertEqual(db.execute("SELECT count(*) FROM company_price_history").fetchone(), (0,))
            self.assertEqual(db.execute("SELECT count(*) FROM company_filing").fetchone(), (1,))
        result = fill(self.path, target.path, NOW, apply=True)
        self.assertEqual(result, {**plan, "applied": True})
        with target.connect() as db:
            self.assertEqual(db.execute("SELECT filing FROM company_filing WHERE cik='yahoo'").fetchone(), ("kept",))
            self.assertEqual(db.execute("SELECT count(*) FROM company_filing WHERE cik=?", (CIK,)).fetchone(),
                             (plan["financialRows"],))
            self.assertEqual(db.execute("SELECT count(*) FROM company_price_history").fetchone(), (2,))
            self.assertFalse(db.execute("SELECT 1 FROM sqlite_master WHERE name='equity_study_export'").fetchone())
            db.execute("UPDATE company_sync SET attempted='preserve'")
        again = fill(self.path, target.path, NOW, apply=True)
        self.assertEqual((again["priceSeries"], again["issuers"], again["financialRows"]), (0, 0, 0))
        with target.connect() as db:
            self.assertEqual(db.execute("SELECT attempted FROM company_sync").fetchone(), ("preserve",))

    def test_local_fill_rejects_wrong_targets_and_invalid_facts_before_inserting(self):
        self.ingest()
        target = self.target()
        for path in (self.path, self.folder / "does-not-exist"):
            with self.assertRaisesRegex(ValueError, "distinct_existing"):
                fill(self.path, path, NOW, apply=True)
        with sqlite3.connect(self.path) as db:
            db.execute("""UPDATE company_filing SET data=json_set(data,'$.url','https://example.com/wrong')""")
        with self.assertRaisesRegex(ValueError, "invalid_exported_filing"):
            fill(self.path, target.path, NOW, apply=True)
        with target.connect() as db:
            self.assertEqual(db.execute("SELECT count(*) FROM company_price_history").fetchone(), (0,))

    def test_local_fill_rolls_back_the_whole_batch_if_a_filing_cannot_be_written(self):
        self.ingest()
        target = self.target()
        with target.connect() as db:
            db.execute("""CREATE TRIGGER stop_fill BEFORE INSERT ON company_filing
                BEGIN SELECT RAISE(ABORT,'blocked'); END""")
        with self.assertRaises(sqlite3.IntegrityError):
            fill(self.path, target.path, NOW, apply=True)
        with target.connect() as db:
            for table in ("company_sync", "company_price_history"):
                self.assertEqual(db.execute(f"SELECT count(*) FROM {table}").fetchone(), (0,))
            self.assertEqual(db.execute("SELECT count(*) FROM company_filing").fetchone(), (1,))

    @skipUnless(getenv("RICHMAN_EQUITY_VALIDATION_DIR"), "Optional folder of SEC and market snapshots")
    def test_local_public_reference_set_reconciles_to_every_completed_window(self):
        root = Path(getenv("RICHMAN_EQUITY_VALIDATION_DIR"))
        output = io.StringIO()
        store = ResearchStore(self.path)
        self.addCleanup(store.close)
        report = run(root, store, list(CIKS), datetime.now(UTC), output)
        rows = list(csv.DictReader(io.StringIO(output.getvalue())))
        self.assertGreater(len(rows), 0)
        self.assertTrue(all(s["filed"] <= s["financial_date"] < s["signal"] < s["entry"] < s["exit"] for s in rows))
        for h, panel in report["rollup"].items():
            rated = [s for s in rows if s["horizon"] == str(h) and s["correct"]]
            full = panel["full"]
            self.assertEqual(full["accuracy"]["count"], len(rated))
            self.assertEqual(full["alwaysUp"]["hits"], sum(float(s["close"]) > float(s["open"]) for s in rated))
            self.assertEqual(full["accuracy"]["hits"], sum(
                (float(s["close"]) - float(s["open"])) * (1 if s["direction"] == "bullish" else -1) > 0
                for s in rated
            ))
            self.assertEqual(sum(y["hits"] for y in full["annual"]), full["accuracy"]["hits"])
            self.assertEqual(full["scheduled"], sum(full["skipped"].values()) + full["neutral"] + len(rated))
            for group, stats in panel.items():
                selected = [s for s in rows if s["horizon"] == str(h) and (group == "full" or
                            group == "early" and s["exit"] < "2022-01-01" or
                            group == "recent" and s["signal"] >= "2022-01-01")]
                days = Counter()
                counts, wins = Counter(), Counter()
                sign = {"bullish": 1, "bearish": -1, "neutral": 0}
                for s in selected:
                    change = float(s["close"]) - float(s["open"])
                    if s["correct"]:
                        days[s["signal"]] += (s["correct"] == "True") - (change > 0)
                    else:
                        price = sign[s["trend"]] + sign[s["strength"]]
                        if price:
                            key = "unconfirmedBullish" if price > 0 else "unconfirmedBearish"
                            counts[key] += 1
                            wins[key] += price * change > 0
                self.assertEqual(stats["signalDays"], len(days))
                self.assertEqual(stats["daysAhead"], sum(x > 0 for x in days.values()))
                self.assertEqual(stats["daysBehind"], sum(x < 0 for x in days.values()))
                for key in ("unconfirmedBullish", "unconfirmedBearish"):
                    self.assertEqual((stats[key]["count"], stats[key]["hits"]), (counts[key], wins[key]))
