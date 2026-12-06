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


def _copy_archive(source: Path, destination: Path) -> None:
    source = source.expanduser().resolve()
    if not source.is_file():
        raise ArchiveError('Source must be an existing regular SQLite database file.')

    destination = destination.expanduser()
    destination = destination.parent.resolve(strict=True) / destination.name
    _check_destination(destination)
    if destination.name.endswith(('.credentials', *SQLITE_SIDECARS)):
        raise ArchiveError('Choose a destination outside SQLite sidecar and credential paths.')
    configured = getenv('RICHMAN_RESEARCH_DB')
    if configured and destination == Path(configured).expanduser().resolve():
        raise ArchiveError('Choose a new destination separate from the configured research database.')

    with TemporaryDirectory(prefix='.research-', dir=destination.parent) as directory:
        snapshot = Path(directory) / 'archive.sqlite3'
        with closing(sqlite3.connect(snapshot)) as target:
            with closing(sqlite3.connect(f'{source.as_uri()}?mode=ro', uri=True)) as original:
                original.execute('PRAGMA trusted_schema = OFF')
                original.execute('BEGIN')
                original.execute('''
                    SELECT run.id, run.started, run.status, run.data,
                           report.id, report.period, report.created, report.data, report.sources,
                           evidence.id, evidence.data, prediction.id, prediction.data,
                           position.instrument_id, position.data
                    FROM research_run AS run, research_report AS report, research_evidence AS evidence,
                         prediction, portfolio_position AS position
                    LIMIT 0
                ''')
                original.backup(target)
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
    backup.add_argument('--source', type=Path, default=getenv('RICHMAN_RESEARCH_DB') or None,
                        help='Research database file (defaults to RICHMAN_RESEARCH_DB).')
    restore = commands.add_parser('restore', help='Restore an archive to a fresh path for offline recovery.')
    restore.add_argument('source', type=Path, help='Research backup file.')
    restore.add_argument('destination', type=Path, help='New database file in an existing directory.')
    args = parser.parse_args(argv)
    if args.source is None:
        backup.error('set RICHMAN_RESEARCH_DB or pass --source')
    try:
        _copy_archive(args.source, args.destination)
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
