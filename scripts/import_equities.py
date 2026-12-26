"""Fill absent equity histories and SEC disclosures from a trusted local validation export."""

import argparse
import json
import sqlite3
from contextlib import closing
from datetime import UTC, datetime
from hashlib import sha256
from pathlib import Path

from backend.company_financials import CATALOG_CIKS, Filing
from backend.equity_history import unpack
from backend.market import NEW_YORK
from backend.research_analysis import BENCHMARK_ID
from backend.research_sources import _SEC_ACCESSION, _SEC_PERIODIC_FORMS, _sec_archive
from backend.research_store import ResearchStore
from scripts.validate_equities import export_info


def _read_export(source: Path, now: datetime):
    """Read only the three public-data tables, retaining observation times and row order."""
    with ResearchStore(source, read_only=True).connect() as db:
        db.execute("PRAGMA trusted_schema = OFF")
        db.execute("BEGIN")
        through, created = export_info(db)
        if not created.tzinfo or created > now:
            raise ValueError("invalid_export_time")
        prices = db.execute("SELECT instrument,through,fetched,version,data FROM company_price_history").fetchall()
        issuers = db.execute("SELECT instrument,cik,attempted,succeeded FROM company_sync").fetchall()
        facts = db.execute("""
            SELECT instrument,cik,filing,observed,data FROM company_filing ORDER BY observed,rowid
        """).fetchall()
    identifiers = {key for key, *_ in issuers}
    if (not identifiers or len(identifiers) != len(issuers) or len(prices) != len(issuers) + 1
            or {p[0] for p in prices} != identifiers | {BENCHMARK_ID}):
        raise ValueError("incomplete_equity_export")
    for key, end, fetched, version, blob in prices:
        series = unpack(key, version, blob)
        if (not series or series.through.isoformat() != end or end != through or series.fetchedAt > created
                or series.fetchedAt.isoformat() != fetched):
            raise ValueError("invalid_exported_series")
    stamp = created.isoformat()
    for key, cik, attempted, succeeded in issuers:
        if key not in CATALOG_CIKS or CATALOG_CIKS[key] != cik or attempted != stamp or succeeded not in (None, stamp):
            raise ValueError("invalid_exported_issuer")
    sync = [row for row in issuers if row[3]]
    if {row[0] for row in facts} != {row[0] for row in sync}:
        raise ValueError("inconsistent_exported_filings")
    for key, cik, version, observed, raw in facts:
        item = Filing.model_validate_json(raw)
        form, _, accession = item.reference.partition(" · ")
        if (CATALOG_CIKS[key] != cik or item.source != "sec" or not item.filedKnown or not item.start
                or item.observed != created or observed != stamp or item.filed >= created.astimezone(NEW_YORK).date()
                or form not in _SEC_PERIODIC_FORMS or not _SEC_ACCESSION.fullmatch(accession)
                or item.url != f"{_sec_archive(cik, accession)}{accession}-index.htm"):
            raise ValueError("invalid_exported_filing")
        # Each standalone export starts with a single observation per accession and column.
        exclude = {"observed"} | {k for k in ("secCash", "secYtd", "cumulativeEps", "productivePurchases")
                                  if getattr(item, k) is None}
        if sha256(item.model_dump_json(exclude=exclude).encode()).hexdigest() != version:
            raise ValueError("inconsistent_exported_filing_id")
    return through, prices, sync, facts


def fill(source: Path, target: Path, now: datetime, *, apply: bool = False) -> dict:
    if not source.is_file() or not target.is_file() or target.samefile(source):
        raise ValueError("choose_distinct_existing_databases")
    through, prices, sync, facts = _read_export(source, now)
    # Do not create, migrate, clear or attach any database on this path. Recheck
    # destinations under the write lock. A failed insert rolls back the full batch.
    uri = target.resolve().as_uri() + ("?mode=rw" if apply else "?mode=ro")
    with closing(sqlite3.connect(uri, uri=True, timeout=10)) as db, db:
        db.execute("PRAGMA trusted_schema = OFF")
        db.execute("PRAGMA foreign_keys = ON")
        db.execute("BEGIN IMMEDIATE" if apply else "BEGIN")
        tables = {k for k, in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        required = {"company_filing", "company_sync", "company_price_history", "research_report"}
        if "equity_study_export" in tables or not required.issubset(tables):
            raise ValueError("expected_initialized_research_database")
        occupied = {key for key, in db.execute("SELECT instrument FROM company_price_history")}
        known = {key for key, in db.execute("""
            SELECT instrument FROM company_sync UNION SELECT instrument FROM company_filing WHERE cik!='yahoo'
        """)}
        new_prices = [row for row in prices if row[0] not in occupied]
        new_sync = [row for row in sync if row[0] not in known]
        new_facts = [row for row in facts if row[0] not in known]
        if apply:
            db.executemany("""
                INSERT INTO company_price_history(instrument,through,fetched,version,data) VALUES(?,?,?,?,?)
            """, new_prices)
            db.executemany("INSERT INTO company_sync(instrument,cik,attempted,succeeded) VALUES(?,?,?,?)", new_sync)
            db.executemany("INSERT INTO company_filing(instrument,cik,filing,observed,data) VALUES(?,?,?,?,?)", new_facts)
    return {"applied": apply, "through": through, "priceSeries": len(new_prices), "issuers": len(new_sync),
            "financialRows": len(new_facts), "existingSeries": len(prices) - len(new_prices),
            "existingIssuers": len(sync) - len(new_sync)}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path, help="An export from scripts.validate_equities")
    parser.add_argument("--target", type=Path, required=True, help="Existing initialized Richman research database")
    parser.add_argument("--apply", action="store_true", help="Commit missing public data. Default is read-only")
    args = parser.parse_args()
    try:
        result = fill(args.source.expanduser(), args.target.expanduser(), datetime.now(UTC), apply=args.apply)
    except (ValueError, OSError, sqlite3.Error, OverflowError, TypeError):
        parser.exit(1, "导入未完成。请核对本机验证库、申报和日线版本、目标研究库路径与写入权限。\n")
    print(json.dumps(result))


if __name__ == "__main__":
    main()
