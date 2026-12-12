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
