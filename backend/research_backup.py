import argparse
import sqlite3
from contextlib import closing
from os import getenv, link
from os.path import lexists
from pathlib import Path
from tempfile import TemporaryDirectory


SQLITE_SIDECARS = ('-wal', '-shm', '-journal')


class ArchiveError(Exception):
    pass


def _check_destination(destination: Path) -> None:
    if lexists(destination) or any(lexists(destination.with_name(destination.name + suffix)) for suffix in SQLITE_SIDECARS):
        raise ArchiveError('Destination or its SQLite sidecars already exist.')


def _copy_public(original: sqlite3.Connection, snapshot: Path) -> None:
    """Rebuild in a fresh database so no unrelated rows or freed pages are copied."""
    from .research_store import ResearchStore

    required = ('public_research_feed', 'claude_research_call')
    # Desktop notification consent belongs to this Mac, not a restored public archive.
    optional = ('public_request_usage', 'public_request_hold', 'public_source_pause', 'public_budget_limits',
                'radar_control', 'radar_source', 'radar_debit', 'radar_event', 'radar_hours', 'radar_weather_hours', 'radar_grid_revision', 'radar_replay',
                'radar_followup', 'radar_balance', 'radar_power_baseline', 'radar_rotation_basis', 'radar_flow_split', 'radar_treasury_test', 'radar_strength', 'radar_uprates', 'radar_grid_inputs', 'radar_grid_pairs', 'radar_grid_early', 'radar_micron_timing', 'radar_position_context', 'radar_position_review', 'radar_collection_check', 'radar_agent_run', 'radar_agent_change',
                'radar_chip_basis', 'radar_chip_rates', 'radar_reserve_funding',
                'radar_agent_supply', 'radar_agent_cross', 'radar_agent_settings', 'radar_web_policy', 'radar_agent_log', 'radar_watch_range', 'radar_agent_basis', 'radar_agent_delivery')
    tables = {name for name, in original.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    if not set(required) <= tables:
        raise ArchiveError('Missing public research cache or model ledger.')
    store = ResearchStore(snapshot)
    try:
        with store.connect() as target:
            target.execute('BEGIN')
            for name in required + optional:
                if name not in tables:
                    continue
                # Only use column names from the local application schema.
                columns = [row[1] for row in target.execute(f'PRAGMA table_info({name})')]
                fields = ','.join(columns)
                marks = ','.join('?' for _ in columns)
                rows = original.execute(f'SELECT {fields} FROM {name} ORDER BY rowid')
                target.executemany(f'INSERT INTO {name} ({fields}) VALUES ({marks})', rows)
    finally:
        store.close()


def _copy_archive(source: Path, destination: Path, *, public_only: bool = False) -> None:
    source = source.expanduser().resolve()
    if not source.is_file():
        raise ArchiveError('Source must be an existing regular SQLite database file.')

    destination = destination.expanduser()
    destination = destination.parent.resolve(strict=True) / destination.name
    _check_destination(destination)
    if destination.name.endswith(('.credentials', *SQLITE_SIDECARS)):
        raise ArchiveError('Choose a destination outside SQLite sidecar and credential paths.')
    for variable in ('RICHMAN_RESEARCH_DB', 'RICHMAN_PUBLIC_RESEARCH_DB'):
        configured = getenv(variable)
        if configured and destination == Path(configured).expanduser().resolve():
            raise ArchiveError('Choose a new destination separate from the configured research database.')

    with TemporaryDirectory(prefix='.research-', dir=destination.parent) as directory:
        snapshot = Path(directory) / 'archive.sqlite3'
        with closing(sqlite3.connect(f'{source.as_uri()}?mode=ro', uri=True)) as original:
            original.execute('PRAGMA trusted_schema = OFF')
            original.execute('BEGIN')
            if public_only:
                _copy_public(original, snapshot)
            else:
                original.execute('''
                    SELECT run.id, run.started, run.status, run.data,
                           report.id, report.period, report.created, report.data, report.sources,
                           evidence.id, evidence.data, prediction.id, prediction.data,
                           position.instrument_id, position.data
                    FROM research_run AS run, research_report AS report, research_evidence AS evidence,
                         prediction, portfolio_position AS position
                    LIMIT 0
                ''')
                with closing(sqlite3.connect(snapshot)) as target:
                    original.backup(target)
        with closing(sqlite3.connect(snapshot)) as target:
            target.execute('PRAGMA trusted_schema = OFF')
            if target.execute('PRAGMA journal_mode = DELETE').fetchone() != ('delete',):
                raise ArchiveError('Could not create a standalone SQLite archive.')
            if target.execute('PRAGMA integrity_check(1)').fetchone() != ('ok',):
                raise ArchiveError('SQLite archive integrity check failed.')
        snapshot.chmod(0o600)
        _check_destination(destination)
        link(snapshot, destination)


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description='Back up or restore only the Richman research SQLite archive.')
    commands = parser.add_subparsers(required=True)
    backup = commands.add_parser('backup', help='Take a consistent snapshot of a research database, including committed WAL data.')
    backup.add_argument('destination', type=Path, help='New backup file in an existing directory.')
    backup.add_argument('--source', type=Path,
                        help='Research database file (defaults to RICHMAN_RESEARCH_DB).')
    backup.add_argument('--public-only', action='store_true',
                        help='Copy just public feeds, reports, usage and cooldowns. Defaults to the public archive.')
    restore = commands.add_parser('restore', help='Restore an archive to a fresh path for offline recovery.')
    restore.add_argument('source', type=Path, help='Research backup file.')
    restore.add_argument('destination', type=Path, help='New database file in an existing directory.')
    args = parser.parse_args(argv)
    public_only = getattr(args, 'public_only', False)
    if args.source is None and public_only:
        args.source = Path(getenv('RICHMAN_PUBLIC_RESEARCH_DB') or '~/.cache/richman/research-public.sqlite3')
    elif args.source is None and getenv('RICHMAN_RESEARCH_DB'):
        args.source = Path(getenv('RICHMAN_RESEARCH_DB'))
    if args.source is None:
        backup.error('set RICHMAN_RESEARCH_DB or pass --source')
    try:
        _copy_archive(args.source, args.destination, public_only=public_only)
    except ArchiveError as error:
        parser.exit(1, f'error: {error}\n')
    except FileExistsError:
        parser.exit(1, 'error: Destination or its SQLite sidecars already exist.\n')
    except sqlite3.Error:
        parser.exit(1, 'error: Could not copy a valid Richman research SQLite archive.\n')
    except (OSError, RuntimeError):
        parser.exit(1, 'error: Could not access the paths or publish the archive. The destination directory must support hard links.\n')


if __name__ == '__main__':
    main()
