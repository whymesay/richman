import io
import json
import os
import sqlite3
from contextlib import redirect_stdout
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from backend.research_macro_events import Release, Value, select_snapshot
from backend.research_macro_import import import_file, main
from backend.research_store import ResearchStore


BLS = "https://www.bls.gov/news.release/archives/cpi_12102026.htm"
SCOTIA = ("https://www.scotiabank.com/content/dam/scotiabank/sub-brands/scotiabank-economics/english/"
          "documents/daily-points/dailypoints20261210.pdf#page=1")
SMBC = ("https://www.smbcgroup.com/americas/getmedia/4c98246b-9e55-4711-9c39-88b6c08d10db/"
        "US%20Rates%20Weekly%2020261204.pdf#page=6")
RELEASED = datetime(2026, 12, 10, 13, 30, tzinfo=UTC)
IMPORTED = datetime(2026, 12, 12, 12, tzinfo=UTC)
METRICS = ("headline_mom", "headline_yoy", "core_mom", "core_yoy")
INITIAL = ("-0.1", "3.7", "0.2", "2.9")
HEADER = "DateTime,Currency,Impact,Event,Actual,Forecast,Previous,Detail\n"
CSV_ROW = "2026-12-10 17:00:00+0330,USD,High Impact Expected,CPI m/m,9.9%,-0.1%,0.4%,note\n"


def released(month="2026-11", instant=RELEASED):
    digest = sha256(str((month, INITIAL)).encode()).hexdigest()
    url = BLS if month == "2026-11" else f"https://example.test/synthetic/{month}"
    return Release(
        reference_month=month, status="released", released_at=instant, known_at=instant, time_precision="instant",
        content_hash=digest, source_url=url,
        values=[Value(metric=m, value_pp=Decimal(x), source_url=url, content_hash=digest, known_at=instant)
                for m, x in zip(METRICS, INITIAL, strict=True)],
    )


def manual(**updates):
    return {
        "referenceMonth": "2026-11", "metric": "headline_mom", "provider": "scotiabank",
        "kind": "consensus", "forecast": "-0.1%", "sourceColumn": "Consensus",
        "sourceUrl": SCOTIA, "sourceRecordId": "Daily Points 2026-12-10 07:30 EST p.1",
        "publishedAt": "2026-12-10T12:30:00Z", "versionVerified": True,
        "evidenceNote": "On Deck · US CPI · Nov · original dated issue",
        **updates,
    }


class MacroImportTest(TestCase):
    def setUp(self):
        self.folder = Path(self.enterContext(TemporaryDirectory()))
        self.path = self.folder / "input"
        self.db = self.folder / "research.sqlite3"
        self.store = ResearchStore(self.db)
        self.addCleanup(self.store.close)
        self.event = released()
        self.store.save_cpi_release(self.event, IMPORTED)

    def write(self, rows, *, provider="manual_verified", apply=True, now=IMPORTED):
        if isinstance(rows, list):
            rows = "\n".join(map(json.dumps, rows))
        self.path.write_text(rows, encoding="utf-8-sig")
        return import_file(self.store, provider, self.path, apply=apply, clock=lambda: now)

    def pick(self, provider="scotiabank", metric="headline_mom", kind="consensus", mode="strict_archive"):
        return select_snapshot(self.store.cpi_snapshots(self.event.id), released_at=RELEASED,
                               metric=metric, provider=provider, kind=kind, mode=mode)[0]

    def test_separate_bank_survey_columns_against_bls_table_a(self):
        # Two distinct, manually reviewed public issues. The BNS column is a
        # house forecast. SMBC has only a cover date, not a publication clock.
        rows = []
        for metric, consensus, house, median in zip(
                METRICS, INITIAL, ("0.0", "3.8", "0.3", "3.0"), ("0.0", "3.8", "0.2", "2.9"), strict=True):
            rows.append(manual(
                metric=metric, forecast=consensus + "%", sourceVersionAt="2026-12-10T07:45:20-05:00",
                documentSha256="c31b640727b2936393d25c61692e9118a749a5fd5fdd3f22c68eba715ab68aef",
            ))
            rows.append(manual(metric=metric, forecast=house + "%", sourceColumn="BNS"))
            rows.append(manual(
                metric=metric, forecast=median + "%", provider="smbc", sourceColumn="Market Consensus (Median)",
                sourceUrl=SMBC, sourceRecordId="US Rates Strategy Weekly 2026-12-04 p.6 Table 1",
                publishedAt="2026-12-04", sourceTimezone="America/New_York",
                sourceVersionAt="2026-12-04T08:17:04-05:00",
                documentSha256="016f02be48cb7339380e6aabc805122ce2dbe788cd05c1c68d99886db4c6583c",
                evidenceNote="Table 1 · November US CPI · original dated issue",
            ))
        report = self.write(rows)
        self.assertEqual((report["accepted"], report["rejected"]), (8, 4))
        self.assertEqual({x["reason"] for x in report["quarantine"]}, {"wrong_column"})
        actual = {v.metric: v.value_pp for v in self.store.cpi_releases()[0].values}
        for source, url, column, surprises in (
            ("scotiabank", SCOTIA, "Consensus", ["0", "0", "0", "0"]),
            ("smbc", SMBC, "Market Consensus (Median)", ["-0.1", "-0.1", "0", "0"]),
        ):
            with self.subTest(source=source):
                picks = [self.pick(source, metric) for metric in METRICS]
                self.assertEqual([actual[s.metric] - s.value_pp for s in picks], list(map(Decimal, surprises)))
                for item in picks:
                    self.assertEqual((item.source_url, item.captured_at, item.quality), (url, IMPORTED, "verified_archive"))
                    self.assertIn(column, item.evidence_note)
                    self.assertIn("documentSha256=", item.evidence_note)
                    self.assertIsNone(self.pick(source, item.metric, mode="as_operated"))
                if source == "scotiabank":
                    self.assertEqual((picks[0].time_precision, picks[0].published_at), ("instant", RELEASED - timedelta(hours=1)))
                    self.assertEqual(picks[0].known_at, datetime(2026, 12, 10, 12, 45, 20, tzinfo=UTC))
                else:
                    self.assertEqual((picks[0].time_precision, picks[0].published_at), ("date", None))
                    self.assertEqual(picks[0].known_at, datetime(2026, 12, 5, 4, 59, 59, 999999, UTC))
        for metric in report["coverage"]["metrics"].values():
            self.assertEqual([entry["nComparable"] for entry in metric["expectations"]], [1, 1])
            self.assertEqual([entry["nHeldBeforeRelease"] for entry in metric["expectations"]], [0, 0])

    def test_forex_is_unverified_and_idempotent_preserves_raw_and_null(self):
        missing = [CSV_ROW.replace("CPI m/m", name).replace("-0.1%", value)
                   for name, value in zip(("CPI y/y", "Core CPI y/y", "Core CPI m/m"), ("—", "N/A", ""), strict=True)]
        rows = HEADER + CSV_ROW * 2 + "".join(missing)
        dry_run = self.write(rows, provider="forex_factory", apply=False)
        self.assertEqual(self.store.cpi_snapshots(self.event.id), [])
        self.assertEqual((dry_run["accepted"], dry_run["duplicates"], dry_run["missingForecast"]), (4, 1, 3))
        report = self.write(rows, provider="forex_factory")
        self.assertEqual(report["fileSha256"], sha256(self.path.read_bytes()).hexdigest())
        study = report["coverage"]["metrics"]["headline_mom"]["expectations"][0]
        self.assertEqual(study["nStrict"], 0)
        self.assertEqual(study["versionsByQuality"]["historical_unverified"], {"eligible": 0, "excluded": 1})
        again = self.write(rows, provider="forex_factory", now=IMPORTED + timedelta(days=1))
        self.assertEqual((again["accepted"], again["duplicates"]), (0, 5))
        self.assertIsNone(self.pick("forex_factory"))
        forecast = self.pick("forex_factory", mode="exploratory")
        self.assertEqual((forecast.value_pp, forecast.known_at, forecast.captured_at), (Decimal("-0.1"), None, IMPORTED))
        self.assertIn("+0330", forecast.raw_record)
        self.assertIn("match=instant", forecast.evidence_note)
        self.assertIn(report["fileSha256"], forecast.evidence_note)
        self.assertEqual(sum(s.value_pp is None for s in self.store.cpi_snapshots(self.event.id)), 3)
        self.assertEqual(self.store.cpi_releases()[0].values[0].value_pp, Decimal("-0.1"))

    def test_ambiguous_and_invalid_rows_quarantined_including_forecast_unit(self):
        self.store.save_cpi_release(released("2026-10"), IMPORTED)
        cases = [
            CSV_ROW, CSV_ROW.replace("USD", "CAD"), CSV_ROW.replace("CPI m/m", "Regional CPI m/m"),
            CSV_ROW.replace("+0330", ""), CSV_ROW.replace("2026-12-10", "2026-02-31"),
            CSV_ROW.replace("2026-12-10", "2026-11-10"),
        ]
        report = self.write(HEADER + "".join(cases), provider="forex_factory")
        self.assertEqual((report["ambiguous"], report["ignored"], report["rejected"], report["accepted"]), (1, 2, 3, 0))
        self.assertEqual([r["line"] for r in report["quarantine"]], [2, 5, 6, 7])
        rows = [manual(forecast=value) for value in ("0", "-0.1", "0.1pp", "NaN%", "+inf%", "1e-1%", False)]
        rows += [manual(sourceUrl="https://public.example.test/report?api_key=do-not-log"),
                 manual(publishedAt="2026-12-09"), manual(publishedAt="2026-12-10T08:00"),
                 manual(publishedAt="2026-12-09", sourceTimezone="BAD_ZONE"),
                 manual(knownAt="2026-12-10T12:00:00Z"), manual(capturedAt="2026-12-10T12:00:00Z"),
                 manual(seasonality="NSA"), manual(periodMonths=12), manual(unit="ratio"),
                 manual(versionVerified=False), manual(sourceRecordId=None), manual(evidenceNote=""),
                 manual(referenceMonth="2026-13"), manual(publishedAt="2026-12-15T13:45:00Z")]
        report = self.write(rows)
        self.assertEqual(report["rejected"], len(rows))
        self.assertNotIn("do-not-log", json.dumps(report))
        self.assertEqual(self.store.cpi_snapshots(self.event.id), [])

    def test_historical_release_date_is_not_the_forecast_publication_time(self):
        old = released("2023-11", datetime(2023, 12, 12, 13, 30, tzinfo=UTC))
        self.store.save_cpi_release(old, IMPORTED)
        row = CSV_ROW.replace("2026-12-10 17:00", "2023-12-12 16:59")
        report = self.write(HEADER + row, provider="forex_factory")
        self.assertEqual(report["accepted"], 1)
        records = self.store.cpi_snapshots(old.id)
        self.assertIn("match=date", records[0].evidence_note)
        self.assertEqual((records[0].published_at, records[0].known_at, records[0].captured_at),
                         (None, None, IMPORTED))
        for mode in ("strict_archive", "as_operated", "exploratory"):
            selected, _ = select_snapshot(records, released_at=old.released_at, metric="headline_mom",
                                          provider="forex_factory", kind="consensus", mode=mode)
            self.assertEqual(selected is not None, mode == "exploratory")

    def test_date_precision_same_day_and_late_nowcast_excluded(self):
        self.write([
            manual(publishedAt="2026-12-10", sourceTimezone="America/New_York"),
            manual(provider="revised", sourceVersionAt="2026-12-10T14:00:00Z"),
            manual(provider="cleveland", sourceColumn="Nowcast", kind="nowcast", forecast="+0.13%",
                   publishedAt="2026-12-10T10:00:00-05:00"),
        ])
        self.assertIsNone(self.pick())
        self.assertIsNone(self.pick("revised"))
        self.assertIsNone(self.pick("cleveland", kind="nowcast"))
        self.write([manual(provider="cleveland", sourceColumn="Nowcast", kind="nowcast", forecast="+0.11%",
                           publishedAt="2026-12-09T10:00:00-05:00")])
        self.assertEqual(self.pick("cleveland", kind="nowcast").value_pp, Decimal("0.11"))
        self.assertIsNone(self.pick("cleveland", kind="consensus", mode="exploratory"))

    def test_manual_does_not_trust_an_export_and_conflicts_are_preserved(self):
        late = self.write([manual(sourceVersionAt="2026-12-10T14:00:00Z")], provider="manual")
        self.assertEqual(late["quarantine"], [{"line": 1, "reason": "post_release_version"}])
        self.write([manual()], provider="manual")
        self.assertIsNone(self.pick())
        self.assertEqual(self.pick(mode="exploratory").quality, "historical_unverified")
        self.write([manual(provider="audit")])
        report = self.write([manual(provider="audit", forecast="0.2%")])
        self.assertIsNone(self.pick("audit"))
        self.assertEqual(len(self.store.cpi_snapshots(self.event.id)), 3)
        study = report["coverage"]["metrics"]["headline_mom"]["expectations"][0]
        self.assertEqual((study["provider"], study["nStrict"], study["nComparable"]), ("audit", 0, 0))

    def test_cli_dry_run_and_report_do_not_create_or_migrate_archives(self):
        self.path.write_text(HEADER + CSV_ROW)
        old = self.folder / "old.sqlite3"
        with patch.dict(os.environ, {"RICHMAN_RESEARCH_DB": str(old)}):
            with redirect_stdout(io.StringIO()) as output:
                main(["--provider", "forex_factory", "--file", str(self.path), "--dry-run"])
            self.assertEqual(json.loads(output.getvalue())["accepted"], 0)
            self.assertFalse(old.exists())
            db = sqlite3.connect(old)
            db.execute("CREATE TABLE old (id TEXT PRIMARY KEY)")
            db.close()
            before = old.read_bytes()
            with redirect_stdout(io.StringIO()) as output:
                main(["--report"])
            self.assertEqual(json.loads(output.getvalue())["nReleased"], 0)
            self.assertEqual(old.read_bytes(), before)

    def test_cli_size_limits_and_malformed_csv_fail_before_any_writes(self):
        with patch("backend.research_macro_import._MAX_BYTES", 10), self.assertRaisesRegex(ValueError, "file_too_large"):
            self.write(HEADER + CSV_ROW, provider="forex_factory")
        with self.assertRaisesRegex(ValueError, "invalid_headers"):
            self.write(HEADER.replace("Actual", "Forecast") + CSV_ROW, provider="forex_factory")
        self.assertEqual(self.store.cpi_snapshots(self.event.id), [])
