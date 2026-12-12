import json
import os
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import Mock, patch

from backend.research_cpi_local import configured_provider
from backend.research_cpi_sources import Discovery
from backend.research_macro_events import Release, select_snapshot
from backend.research_macro_sync import CpiSync
from backend.research_store import ResearchStore


RELEASE = datetime(2027, 1, 13, 13, 30, tzinfo=UTC)
CHECKED = RELEASE - timedelta(minutes=3)


def forecast(**changes):
    return {
        "provider": "survey", "referenceMonth": "2026-12", "metric": "headline_mom", "kind": "consensus",
        "forecast": "-0.1%", "sourceUrl": "https://forecast.example/issue/1", "sourceColumn": "Consensus",
        "sourceRecordId": "issue-1", "publishedAt": "2027-01-13T07:30:00-05:00",
        "sourceVersionAt": "2027-01-13T12:42:00Z", "versionVerified": True,
        "evidenceNote": "US December CPI, survey median", **changes,
    }


class LocalExpectationTest(TestCase):
    def setUp(self):
        self.path = Path(self.enterContext(TemporaryDirectory())) / "forecast.jsonl"
        self.write(forecast())
        self.env = {"RICHMAN_CPI_LIVE_FILE": str(self.path), "RICHMAN_CPI_LIVE_PROVIDER": "survey",
                    "RICHMAN_CPI_LIVE_AUTHORIZED": "1", "RICHMAN_DATA_MODE": "live"}
        self.enterContext(patch.dict(os.environ, self.env, clear=True))
        self.event = Release(reference_month="2026-12", status="scheduled", scheduled_at=RELEASE,
                             source_url="https://www.bls.gov/schedule/news_release/cpi.htm",
                             content_hash="a" * 64, time_precision="instant")
        self.store = ResearchStore()
        self.addCleanup(self.store.close)
        self.store.save_cpi_release(self.event, CHECKED - timedelta(days=1))

    def write(self, *rows):
        self.path.write_text("\n".join(map(json.dumps, rows)), encoding="utf-8-sig")

    def provider(self):
        return configured_provider(lambda: CHECKED)

    def test_requires_process_authorization_and_one_provider(self):
        for key, value in (
            ("RICHMAN_CPI_LIVE_AUTHORIZED", ""), ("RICHMAN_CPI_LIVE_AUTHORIZED", "true"),
            ("RICHMAN_CPI_LIVE_PROVIDER", ""), ("RICHMAN_CPI_LIVE_PROVIDER", "survey,second"),
            ("RICHMAN_CPI_LIVE_FILE", ""), ("RICHMAN_CPI_LIVE_FILE", "https://example.org/data"),
        ):
            with self.subTest(key=key, value=value), patch.dict(os.environ, {key: value}):
                self.assertIsNone(self.provider())

    def test_engine_uses_live_configuration_without_touching_the_file_in_demo(self):
        from backend.research import ResearchEngine

        with patch.dict(os.environ, {"RICHMAN_DATA_MODE": "demo"}), patch(
            "backend.research_cpi_local._regular", side_effect=AssertionError("demo inspected the live file"),
        ):
            demo = ResearchEngine(self.store, {}, Mock(), clock=lambda: CHECKED)
            self.assertIsNone(demo.cpi_sync.provider)
            self.assertEqual(demo.cpi_sync.run(manual=True), "offline")
        live = ResearchEngine(self.store, {}, Mock(), clock=lambda: CHECKED)
        with patch("backend.research_macro_sync.discover", return_value=Discovery([self.event], [], [])):
            self.assertEqual(live.cpi_sync.run(manual=True, start_month="2026-12"), "synced")
        rows = self.store.cpi_snapshots(self.event.id)
        self.assertEqual([(r.provider, r.captured_at) for r in rows], [("survey", CHECKED)])

    def test_rejects_invalid_paths_at_startup_and_after_rotation(self):
        provider = self.provider()
        for path in (self.path.parent, self.path.with_suffix(".link"), self.path.with_suffix(".fifo")):
            if path.suffix == ".link":
                path.symlink_to(self.path)
            if path.suffix == ".fifo":
                os.mkfifo(path)
            with self.subTest(path=path), patch.dict(os.environ, {"RICHMAN_CPI_LIVE_FILE": str(path)}):
                self.assertIsNone(self.provider())
        self.path.write_bytes(b" " * (256 * 1024 + 1))
        self.assertIsNone(self.provider())
        with self.assertRaises(ValueError):
            provider.observe(self.event)
        self.path.rename(self.path.with_suffix(".old"))
        self.path.symlink_to(self.path.with_suffix(".old"))
        with self.assertRaises(ValueError):
            provider.observe(self.event)

    def test_scope_evidence_and_clock_are_checked_before_accepting_the_batch(self):
        provider = self.provider()
        for changes in (
            {"referenceMonth": "2026-11"}, {"provider": "other"}, {"sourceColumn": "BNS"},
            {"kind": "nowcast"}, {"sourceColumn": "Nowcast"}, {"forecast": "0.1"}, {"seasonality": "NSA"},
            {"sourceUrl": "https://forecast.example/?api_key=secret"}, {"versionVerified": False},
            {"sourceRecordId": None}, {"evidenceNote": ""}, {"publishedAt": "2027-01-13T12:30:00"},
            {"publishedAt": "2027-01-12", "sourceTimezone": "America/New_York"},
            {"sourceVersionAt": CHECKED.isoformat()}, {"publishedAt": RELEASE.isoformat()},
            {"capturedAt": CHECKED.isoformat()}, {"knownAt": CHECKED.isoformat()},
        ):
            with self.subTest(changes=changes):
                self.write(forecast(), forecast(**changes))
                with self.assertRaises(ValueError):
                    provider.observe(self.event)

    def test_capture_uses_completion_time_preserves_evidence_and_separates_kinds(self):
        self.write(forecast(), forecast(kind="nowcast", sourceColumn="Nowcast", forecast="+0.15%"))
        raw = self.path.read_bytes()
        received = CHECKED + timedelta(seconds=2)
        sync = CpiSync(self.store, Mock(), lambda: received, offline=False, provider=self.provider())
        sync._capture(self.event)
        sync._capture(self.event)
        self.assertEqual(self.path.read_bytes(), raw)
        snapshots = self.store.cpi_snapshots(self.event.id)
        self.assertEqual(len(snapshots), 2)
        for kind, value in (("consensus", "-0.1"), ("nowcast", "0.15")):
            item, _ = select_snapshot(snapshots, released_at=RELEASE, metric="headline_mom",
                                      kind=kind, provider="survey", mode="as_operated")
            self.assertEqual((item.value_pp, item.quality), (Decimal(value), "live_pre_release"))
            self.assertEqual((item.known_at, item.captured_at), (received, received))
            self.assertEqual(item.published_at, RELEASE - timedelta(hours=1))
            self.assertEqual(item.source_record_id, "issue-1")
            self.assertEqual(item.raw_hash, sha256(item.raw_record.encode()).hexdigest())
            self.assertIn(sha256(raw).hexdigest(), item.evidence_note)
            self.assertIn("sourceVersionAt=2027-01-13T12:42:00Z", item.evidence_note)
        self.write(forecast(sourceUrl="https://forecast.example/?api_key=secret"))
        sync._capture(self.event)
        state = self.store.cpi_state("expectation:survey")
        self.assertEqual((state.status, state.errorCode), ("stale", "expectation_unavailable"))
        self.assertNotIn("secret", state.model_dump_json())
        self.assertEqual(self.store.cpi_snapshots(self.event.id), snapshots)

    def test_capture_finishing_at_release_is_not_live(self):
        clock = Mock(side_effect=[CHECKED, RELEASE, RELEASE])
        sync = CpiSync(self.store, Mock(), clock, offline=False, provider=self.provider())
        sync._capture(self.event)
        self.assertEqual(self.store.cpi_snapshots(self.event.id), [])
        self.assertEqual(self.store.cpi_state("expectation:survey").status, "unavailable")

    def test_rotated_issue_is_a_new_version_and_repeated_reads_keep_first_receipt(self):
        now = CHECKED
        provider = configured_provider(lambda: now)
        sync = CpiSync(self.store, Mock(), lambda: now, offline=False, provider=provider)
        sync._capture(self.event)
        now += timedelta(seconds=10)
        sync._capture(self.event)
        replacement = self.path.with_suffix(".next")
        replacement.write_text(json.dumps(forecast(
            forecast="0.2%", sourceRecordId="issue-2", sourceVersionAt=now.isoformat(),
        )))
        replacement.replace(self.path)
        now += timedelta(seconds=10)
        sync._capture(self.event)
        snapshots = self.store.cpi_snapshots(self.event.id)
        self.assertEqual([(r.source_record_id, r.captured_at) for r in snapshots],
                         [("issue-1", CHECKED), ("issue-2", now)])
        picked, _ = select_snapshot(snapshots, released_at=RELEASE, metric="headline_mom",
                                    kind="consensus", provider="survey", mode="as_operated")
        self.assertEqual(picked.value_pp, Decimal("0.2"))
