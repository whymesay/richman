"""Local comparison list. Reuse only derived metrics from unchanged immutable filing versions."""

import json
from datetime import UTC, datetime
from sqlite3 import Connection
from threading import Lock

from .company_financials import add_issuer_statements, local_statements, screen_filings
from .company_quality import EarningsDate, QualityRow, company_quality
from .market import NEW_YORK
from .research_profit import ISSUERS
from .research_store import ResearchStore

type Version = tuple[str | None, str | None, int, int]


def _versions(db: Connection, ciks: dict[str, str | None], now: datetime) -> dict[str, Version]:
    # company_filing is append-only, including corrections to the same accession.
    # The covering index includes the rowid. Read the version and the new inputs
    # in the very same snapshot so a concurrent sync cannot poison the next read.
    args = (json.dumps(list(ciks)),)
    saved = dict(db.execute("""
        SELECT instrument, cik FROM company_sync WHERE instrument IN (SELECT value FROM json_each(?))
    """, args))
    versions = {k: (cik, saved.get(k), 0, 0) for k, cik in ciks.items()}
    for key, count, last in db.execute("""
        SELECT instrument, count(*), max(rowid) FROM company_filing
        WHERE instrument IN (SELECT value FROM json_each(?)) AND observed <= ? GROUP BY instrument
    """, (*args, now.astimezone(UTC).isoformat())):
        versions[key] = (ciks[key], saved.get(key), count, last)
    # These have private revisions or independent public feed snapshots.
    # Re-evaluate them on every request and never cache their derived rows.
    for key in ISSUERS:
        versions.pop(key, None)
    for key, in db.execute("""
        SELECT DISTINCT instrument FROM company_record
        WHERE demo=0 AND kind='statement' AND instrument IN (SELECT value FROM json_each(?))
    """, args):
        versions.pop(key, None)
    return versions


class QualityIndex:
    """Keep one version per eligible stock, scoped to a single engine and archive."""

    def __init__(self):
        self._lock = Lock()
        self._checked: datetime | None = None
        self._scope = None
        self._rows: dict[str, tuple[Version, QualityRow]] = {}

    def read(self, store: ResearchStore, public: ResearchStore, ciks: dict[str, str | None],
             now: datetime, demo: bool, dates: dict[str, EarningsDate]) -> list[QualityRow]:
        scope = store, demo, now.astimezone(NEW_YORK).date(), now.date()
        with self._lock:
            cached = self._rows if scope == self._scope and self._checked and self._checked <= now else {}
        if demo:
            versions = {k: (None, None, 0, 0) for k in ciks}
            missing = {k: None for k in ciks if k not in cached}
            statements = screen_filings(store, public, missing, now, True)
        else:
            with store.connect() as db:
                db.execute("BEGIN")
                versions = _versions(db, ciks, now)
                missing = {k: cik for k, cik in ciks.items() if k not in cached or cached[k][0] != versions.get(k)}
                statements = local_statements(db, missing, now) if missing else {}
            add_issuer_statements(public, statements, now)

        rows = {k: QualityRow.from_company(company_quality(k, statements[k], now, demo))
                if k in statements else cached[k][1] for k in ciks}
        cache = {k: (v, rows[k]) for k, v in versions.items()}
        with self._lock:
            self._scope, self._checked, self._rows = scope, now, cache
        return [row.model_copy(update={"nextEarnings": dates.get(key)}) for key, row in rows.items()]
