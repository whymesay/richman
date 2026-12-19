import sqlite3
from contextlib import closing, redirect_stderr
from datetime import UTC, datetime
from io import StringIO
from pathlib import Path
from stat import S_IMODE
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from fastapi.testclient import TestClient

from backend.app import create_app
from backend.research_backup import main
from backend.research_macro_events import CpiSourceStatus
from backend.research_store import SCHEMA, ResearchStore


ROOT = '/api/v1/research'
INSTRUMENT = 'XNAS:MU'
NOW = datetime(2026, 12, 2, 16, tzinfo=UTC)


class ResearchBackupTest(TestCase):
    def setUp(self):
        self.directory = Path(self.enterContext(TemporaryDirectory()))
        self.database = self.directory / 'research ?#.sqlite3'
        self.backup = self.directory / 'snapshot ?#.sqlite3'
        self.restored = self.directory / 'restored.sqlite3'
        self.enterContext(patch.dict('os.environ', {
            'RICHMAN_DATA_MODE': 'demo', 'RICHMAN_POLYMARKET_MODE': 'demo',
            'RICHMAN_RESEARCH_INSTRUMENTS': INSTRUMENT, 'RICHMAN_RESEARCH_DB': str(self.database),
        }, clear=True))

    def make_app(self, path, *, read_only=False):
        app = create_app(research_store=ResearchStore(path, read_only=read_only))
        app.state.research.now = lambda: NOW
        return app

    def rejected(self, *args):
        with redirect_stderr(StringIO()) as stderr, self.assertRaises(SystemExit) as raised:
            main(list(map(str, args)))
        self.assertEqual(raised.exception.code, 1)
        return stderr.getvalue()

    def test_online_wal_backup_opens_report_citation_prediction_and_position_offline(self):
        with TestClient(self.make_app(self.database)) as client:
            client.get(f'{ROOT}/status').raise_for_status()
            client.put(f'{ROOT}/settings/credentials/openai', json={'key': 'synthetic-credential'}).raise_for_status()
            with closing(sqlite3.connect(self.database)) as writer:
                writer.execute('PRAGMA wal_checkpoint(TRUNCATE)')
                report = client.post(f'{ROOT}/run', json={'period': 'premarket'}).raise_for_status().json()
                citation = report['evidence'][0]
                record = client.post(f'{ROOT}/lab/predictions', json={
                    'instrumentId': INSTRUMENT, 'horizon': 5, 'direction': 'bullish', 'probability': 0.65,
                    'evidenceIds': [citation['id']], 'evidenceReportId': report['id'],
                }).raise_for_status().json()
                position = client.put(f'{ROOT}/portfolio/positions', json={
                    'instrumentId': INSTRUMENT, 'quantity': 2, 'entryPrice': 80,
                }).raise_for_status().json()
                self.assertGreater(self.database.with_name(self.database.name + '-wal').stat().st_size, 0)
                writer.execute("UPDATE portfolio_position SET data = json_set(data, '$.quantity', 99)")
                main(['backup', str(self.backup)])

        main(['restore', str(self.backup), str(self.restored)])
        for archive in (self.backup, self.restored):
            self.assertEqual(S_IMODE(archive.stat().st_mode), 0o600)
            self.assertFalse(archive.with_name(archive.name + '-wal').exists())
            self.assertFalse(archive.with_name(archive.name + '.credentials').exists())

        with TestClient(self.make_app(self.restored, read_only=True)) as offline:
            detail = offline.get(f'{ROOT}/history/{report["id"]}').raise_for_status().json()
            self.assertEqual(detail, report)
            evidence_path = f'{ROOT}/evidence/{citation["id"]}'
            self.assertEqual(offline.get(evidence_path, params={'reportId': detail['id']}).raise_for_status().json(), citation)
            self.assertEqual(offline.get(evidence_path).raise_for_status().json(), citation)
            prediction = record['prediction']
            result = offline.get(f'{ROOT}/lab/predictions/{prediction["id"]}').raise_for_status().json()
            self.assertEqual(result['prediction'], prediction)
            self.assertEqual(offline.get(f'{ROOT}/portfolio').raise_for_status().json()['positions'], [position])
            self.assertEqual(offline.get(f'{ROOT}/settings').raise_for_status().json()['credentials'], [])

    def test_readiness_detects_a_corrupt_research_database(self):
        self.database.write_bytes(b'not a SQLite file')
        with TestClient(self.make_app(self.database), raise_server_exceptions=False) as client:
            self.assertEqual(client.get('/api/v1/instruments').status_code, 200)
            self.assertEqual(client.get(f'{ROOT}/status').status_code, 500)

    def test_public_only_wal_export_retains_charges_and_omits_private_tables_and_freed_pages(self):
        from backend.research_claude import analyze
        from backend.research_public_check import check
        from backend.research_public_packets import public_packet
        from backend.tests.test_public_mcp import seed
        from backend.tests.test_research_claude import CONFIG, result

        public = self.directory / 'public #?.sqlite3'
        seed(public)
        store = ResearchStore(public)
        self.addCleanup(store.close)
        _, packet = public_packet(store, 'curve', NOW)
        with patch('backend.research_claude._invoke', return_value=result()):
            recorded = analyze(store, CONFIG, packet, NOW)
        with closing(sqlite3.connect(public)) as writer, patch.dict('os.environ', {
                'RICHMAN_PUBLIC_RESEARCH_DB': str(public)}):
            writer.executescript("""
                PRAGMA secure_delete=OFF;
                INSERT INTO portfolio_position VALUES ('XNAS:MU', 'holding-never-copy');
                INSERT INTO research_thesis VALUES ('private', 1, 'personal-never-copy');
                INSERT INTO personal_notes VALUES ('deleted-never-copy');
                DELETE FROM personal_notes WHERE note='deleted-never-copy';
                INSERT INTO public_source_pause VALUES ('fred','2026-12-03T10:00:00+00:00');
                INSERT INTO public_request_hold VALUES ('hold','2026-12-02','2026-12-02T16:01:00+00:00',1);
                INSERT INTO public_request_usage VALUES ('2026-12-02','treasury',2,1234);
                INSERT INTO radar_chip_basis VALUES ('market','{}',0);
                INSERT INTO radar_chip_rates VALUES ('rates','{}');
                INSERT INTO radar_reserve_funding VALUES ('reserves','{}');
                INSERT INTO radar_gateway_state VALUES (1,1,'host-never-copy','host-never-copy');
            """)
            writer.execute("UPDATE public_request_usage SET attempts=9")
            main(['backup', '--public-only', str(self.backup)])
        self.assertFalse(self.database.exists())
        main(['restore', str(self.backup), str(self.restored)])
        for path in (self.backup, self.restored):
            self.assertEqual(S_IMODE(path.stat().st_mode), 0o600)
            self.assertFalse(path.with_name(path.name + '-wal').exists())
            raw = path.read_bytes()
            self.assertNotIn(b'never-copy', raw)
            self.assertNotIn(b'unrelated private text', raw)
            with closing(sqlite3.connect(path)) as archive:
                for name, key in (('chip_basis', 'market'), ('chip_rates', 'rates'), ('reserve_funding', 'reserves')):
                    self.assertEqual(archive.execute(f'SELECT event FROM radar_{name}').fetchall(), [(key,)])
            summary = check(path, CONFIG, NOW)
            self.assertEqual(summary['reports'], {'verified': 1, 'invalid': 0})
            self.assertTrue(summary['topics']['curve']['reusable'])
            self.assertEqual(summary['daily']['pendingRequests'], 1)
            self.assertEqual(summary['daily']['requests'], 2)
            self.assertEqual(summary['daily']['responseBytes'], 1234)
            self.assertEqual(summary['daily']['estimatedUsd'], recorded.estimatedUsd)
            with closing(sqlite3.connect(path)) as db:
                self.assertFalse(db.execute('SELECT * FROM portfolio_position').fetchall())
                self.assertFalse(db.execute('SELECT * FROM research_thesis').fetchall())
                self.assertEqual(db.execute('SELECT provider FROM public_source_pause').fetchall(), [('fred',)])
        with patch('backend.research_claude._invoke', side_effect=AssertionError('duplicate charge')):
            restored = ResearchStore(self.restored)
            self.addCleanup(restored.close)
            reopened = analyze(restored, CONFIG, packet, NOW)
            self.assertTrue(reopened.cached)
            self.assertEqual(reopened.id, recorded.id)

    def test_public_restore_retains_history_and_cash_bases_without_another_request(self):
        from backend.research_apple_import import attach
        from backend.research_public import quarter_key, refresh_feed
        from backend.research_quarters import quarter_series
        from backend.tests.test_research_apple_cash import batch

        store = ResearchStore(self.database)
        self.addCleanup(store.close)
        for q in (4, 2, 1):
            item = batch(q)
            key = 'apple_ir' if q == 4 else quarter_key('apple_ir', item.facts[0].date)
            with patch('backend.research_public.fetch_public', return_value=item):
                refresh_feed(store, key, NOW)
        with patch('backend.research_apple_import.apple_report', return_value=batch(3)):
            attach(self.database, b'fixture', NOW)
        with patch('backend.research_public.fetch_public', side_effect=AssertionError):
            original = quarter_series(store, 'XNAS:AAPL', NOW)
            self.assertTrue(original.continuous)
            self.assertTrue(original.rows[1].imported)
            self.assertTrue(all(row.cash for row in original.rows))
            main(['backup', '--source', str(self.database), '--public-only', str(self.backup)])
            main(['restore', str(self.backup), str(self.restored)])
            restored = ResearchStore(self.restored, read_only=True)
            self.addCleanup(restored.close)
            self.assertEqual(quarter_series(restored, 'XNAS:AAPL', NOW), original)

    def test_public_only_refuses_overwrite_and_missing_ledger(self):
        with ResearchStore(self.database).connect() as db:
            db.execute('DROP TABLE claude_research_call')
        self.assertIn('Missing public research', self.rejected(
            'backup', '--public-only', '--source', self.database, self.backup))
        self.assertFalse(self.backup.exists())
        with patch.dict('os.environ', {'RICHMAN_PUBLIC_RESEARCH_DB': str(self.backup)}):
            self.assertIn('configured research database', self.rejected('backup', self.backup))
        self.assertFalse(self.backup.exists())

    def test_read_only_restore_before_cpi_migration_remains_usable_and_unchanged(self):
        with closing(sqlite3.connect(self.database)) as db:
            db.executescript(SCHEMA)
            db.execute('PRAGMA user_version = 2')
        main(['backup', str(self.backup)])
        main(['restore', str(self.backup), str(self.restored)])
        before = self.restored.read_bytes()
        app = self.make_app(self.restored, read_only=True)
        reader = app.state.research.store
        with TestClient(app) as offline:
            settings = offline.get(f'{ROOT}/settings').raise_for_status().json()
            self.assertEqual(settings['cpiProviders'], [])
            self.assertEqual([s['status'] for s in settings['cpiStudySources']], ['empty'] * 4)
            self.assertEqual(offline.post(f'{ROOT}/lab/cpi-sync').raise_for_status().json()['status'], 'offline')
            self.assertEqual(offline.post(f'{ROOT}/lab/cpi-study').raise_for_status().json()['expectedSamples'], 0)
            self.assertEqual(reader.cpi_snapshots('US:CPI:2026-10'), [])
        self.assertEqual(self.restored.read_bytes(), before)
        state = CpiSourceStatus(source='bls:cpi', status='unavailable', fetchedAt=None, through=None)
        ResearchStore(self.restored).save_cpi_state(state)
        self.assertEqual(reader.cpi_state(state.source), state)

    def test_partial_cpi_schema_is_not_treated_as_an_old_backup(self):
        with closing(sqlite3.connect(self.database)) as db:
            db.executescript(SCHEMA + 'CREATE TABLE macro_sync_state (source TEXT);')
        reader = ResearchStore(self.database, read_only=True)
        with self.assertRaises(sqlite3.OperationalError):
            reader.cpi_state('bls:cpi')
        with self.assertRaises(sqlite3.OperationalError):
            reader.cpi_releases()

    def test_rejects_existing_destination_and_sidecar_and_configured_database(self):
        with ResearchStore(self.database).connect():
            pass
        self.restored.write_bytes(b'existing database')
        self.assertIn('already exist', self.rejected('restore', self.database, self.restored))
        self.assertIn('already exist', self.rejected('backup', self.restored))
        self.assertEqual(self.restored.read_bytes(), b'existing database')

        sidecar = self.backup.with_name(self.backup.name + '-wal')
        sidecar.write_bytes(b'existing WAL')
        self.assertIn('already exist', self.rejected('restore', self.database, self.backup))
        self.assertEqual(sidecar.read_bytes(), b'existing WAL')
        self.assertFalse(self.backup.exists())

        unused = self.directory / 'configured.sqlite3'
        with patch.dict('os.environ', {'RICHMAN_RESEARCH_DB': str(unused)}):
            self.assertIn('configured research database', self.rejected('restore', self.database, unused))
        self.assertFalse(unused.exists())

    def test_rejects_missing_corrupt_and_unrelated_sources_without_publishing(self):
        missing = self.directory / 'missing.sqlite3'
        corrupt = self.directory / 'corrupt.sqlite3'
        corrupt.write_bytes(b'not a SQLite file')
        credentials = self.directory / 'unrelated.credentials'
        with closing(sqlite3.connect(credentials)) as db, db:
            db.execute('CREATE TABLE credential (key TEXT)')
            db.execute("INSERT INTO credential VALUES ('synthetic-credential')")
        for source in (missing, self.directory, corrupt, credentials):
            with self.subTest(source=source.name):
                error = self.rejected('restore', source, self.restored)
                self.assertNotIn('synthetic-credential', error)
                self.assertFalse(self.restored.exists())
                self.assertEqual(list(self.directory.glob('.research-*')), [])
        self.assertFalse(missing.exists())
