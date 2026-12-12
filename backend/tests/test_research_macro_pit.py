import sqlite3
import zlib
from contextlib import closing
from datetime import timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase

from backend.research_cpi_sources import ICS, SCHEDULE, parse_release
from backend.research_macro_events import Release, select_snapshot
from backend.research_store import ResearchStore
from backend.tests.test_research_cpi import NOW, T, snapshot
from backend.tests.test_research_macro_sources import NOVEMBER, report


class PitArchiveTest(TestCase):
    def setUp(self):
        self.path = Path(self.enterContext(TemporaryDirectory())) / "research.db"
        self.store = ResearchStore(self.path)
        self.addCleanup(self.store.close)
        self.event = parse_release(report(), NOVEMBER)

    def test_date_only_proof_does_not_block_later_verification_or_backdate_capture(self):
        provisional = parse_release(report(embargo="Thursday, December 10, 2026"), NOVEMBER)
        self.store.save_cpi_release(provisional, T + timedelta(hours=12))
        self.store.save_cpi_release(self.event, NOW)
        earlier, = self.store.cpi_releases(NOW - timedelta(seconds=1), operated=True)
        self.assertEqual((earlier.time_precision, earlier.values), ("date", []))
        verified, = self.store.cpi_releases(T)
        self.assertEqual(verified.time_precision, "instant")
        self.assertEqual([v.fetched_at for v in verified.values], [NOW] * 4)
        with self.store.connect() as db:
            self.assertEqual(db.execute("SELECT count(*) FROM macro_release_version").fetchone(), (2,))
            doc, = db.execute("SELECT html_zlib FROM macro_release_document WHERE content_hash=?",
                              (self.event.content_hash,)).fetchone()
            self.assertEqual(zlib.decompress(doc), report())

    def test_visibility_gate_does_not_resolve_conflicting_values_or_reorder_old_snapshots(self):
        known = T - timedelta(minutes=20)
        first = snapshot(self.event, "0.2", known, captured=known)
        second = snapshot(self.event, "0.3", known, captured=known + timedelta(minutes=1))
        older = snapshot(self.event, "0.1", known - timedelta(minutes=10), captured=T - timedelta(seconds=1))
        for mode in ("strict_archive", "as_operated"):
            def pick(items):
                return select_snapshot(items, released_at=T, metric="headline_mom", provider="manual_verified",
                                       mode=mode, kind="consensus")
            self.assertEqual(pick([first, second]), (None, "conflicting_expectations"))
            self.assertEqual(pick([first, older]), (first, None))

    def test_cross_source_restoration_and_release_do_not_rewrite_history(self):
        scheduled = Release(reference_month="2026-11", status="scheduled", source_url=SCHEDULE, content_hash="s",
                            scheduled_at=T, time_precision="instant")
        cancelled = scheduled.model_copy(update={"source_url": ICS, "content_hash": "c", "status": "cancelled"})
        for days, version in [(3, scheduled), (2, cancelled), (1, scheduled), (0, self.event)]:
            self.store.save_cpi_release(version, T - timedelta(days=days))
        self.store.save_cpi_release(cancelled, NOW)
        self.assertEqual(self.store.cpi_releases(T - timedelta(days=4)), [])
        self.assertEqual([self.store.cpi_releases(T - timedelta(days=d))[0].status for d in (3, 2, 1, 0)],
                         ["scheduled", "cancelled", "scheduled", "released"])
        self.assertEqual(self.store.cpi_releases()[0].status, "released")

    def test_migration_preserves_old_archive_and_mcp_never_writes(self):
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("CREATE TABLE workspace_answer (id TEXT PRIMARY KEY, data TEXT NOT NULL)")
            db.execute("INSERT INTO workspace_answer VALUES ('a', 'unchanged')")
            db.execute("PRAGMA user_version=2")
        readonly = ResearchStore(self.path, read_only=True)
        self.addCleanup(readonly.close)
        with readonly.connect() as db:
            self.assertIsNone(db.execute("SELECT 1 FROM sqlite_master WHERE name='macro_release'").fetchone())
        self.store.save_cpi_release(self.event, NOW)
        self.assertEqual(readonly.cpi_releases(), self.store.cpi_releases())
        with readonly.connect() as db:
            self.assertEqual(db.execute("SELECT data FROM workspace_answer").fetchone(), ("unchanged",))
            self.assertEqual(db.execute("PRAGMA foreign_keys").fetchone(), (1,))
            self.assertEqual(db.execute("PRAGMA foreign_key_check").fetchall(), [])
        with self.assertRaises(sqlite3.OperationalError):
            readonly.save_cpi_snapshot(snapshot(self.event, "0.2", T - timedelta(hours=1)))
