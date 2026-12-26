"""Reproduce four-factor equity diagnostics offline with SEC and unadjusted-for-dividends price exports."""

import argparse
import csv
import json
from datetime import UTC, datetime, timedelta
from hashlib import sha256
from pathlib import Path
from sqlite3 import Connection
from tempfile import TemporaryDirectory
from typing import TextIO

from pydantic import TypeAdapter

from backend.company_financials import CATALOG_CIKS, Filing, append_sec, parse_facts
from backend.equity_composite import RULE, CompositeCall, timeline
from backend.equity_history import EquityHistory, read_csv, save_history, unpack
from backend.equity_validation import Accuracy, pool, validate
from backend.market import NEW_YORK, US_EQUITY_INSTRUMENTS
from backend.research_analysis import BENCHMARK_ID
from backend.research_store import ResearchStore

# Fixed evaluation universe, independent of prices, users' portfolios and outcomes.
CIKS = {key.split(":")[1]: cik for key, cik in CATALOG_CIKS.items()}
IDS = {item.symbol: item.id for item in US_EQUITY_INSTRUMENTS}
HORIZONS = (5, 20, 60)
_CALL = TypeAdapter(CompositeCall)


def _history(root: Path, symbol: str, now: datetime, hashes: dict) -> EquityHistory:
    path = root / "market" / f"{symbol}.json"
    if path.exists():
        tape = EquityHistory.model_validate_json(path.read_bytes())
    else:
        path = path.with_suffix(".csv")
        tape = read_csv(path, IDS[symbol], now)
    if tape.instrumentId != IDS[symbol] or tape.source != "yfinance" or tape.fetchedAt > now:
        raise ValueError("invalid_market_export: " + symbol)
    hashes[str(path.relative_to(root))] = sha256(path.read_bytes()).hexdigest()
    return tape


def _compact(result: Accuracy) -> dict:
    # Do not pool a binomial interval across correlated stocks.
    data = result.model_dump(mode="json")
    for part in data.values():
        if isinstance(part, dict):
            part.pop("low95Pct", None)
            part.pop("high95Pct", None)
    return data


def export_info(db: Connection) -> tuple[str, datetime]:
    if not db.execute("SELECT 1 FROM sqlite_master WHERE name='equity_study_export'").fetchone():
        raise ValueError("expected_validate_equities_export")
    rule, cutoff, created = db.execute("SELECT rule, through, created FROM equity_study_export").fetchone()
    if rule != RULE:
        raise ValueError("equity_export_rule_mismatch")
    return cutoff, datetime.fromisoformat(created)


def _ingest(root: Path, store: ResearchStore, symbols: list[str], now: datetime) -> None:
    hashes = {}
    spy = _history(root, "SPY", now, hashes)
    with store.connect() as db:
        save_history(db, spy)
    for symbol in symbols:
        key, cik = IDS[symbol], CIKS[symbol]
        history = _history(root, symbol, now, hashes)
        if history.through != spy.through:
            raise ValueError("unaligned_cutoff: " + symbol)
        path = root / "facts" / f"CIK{cik}.json"
        raw = path.read_bytes()
        hashes[str(path.relative_to(root))] = sha256(raw).hexdigest()
        rows = parse_facts(raw, cik, now.astimezone(NEW_YORK).date() - timedelta(days=1), now)
        with store.connect() as db:
            save_history(db, history)
            db.execute("INSERT INTO company_sync VALUES(?,?,?,NULL)", (key, cik, now.isoformat()))
        if rows:
            append_sec(store, key, cik, now, rows)
    with store.connect() as db:
        db.execute("CREATE TABLE equity_study_export(rule TEXT NOT NULL, through TEXT NOT NULL, created TEXT NOT NULL)")
        db.execute("INSERT INTO equity_study_export VALUES(?,?,?)", (RULE, spy.through.isoformat(), now.isoformat()))
        db.execute("CREATE TABLE equity_study_inputs(file TEXT PRIMARY KEY, digest TEXT NOT NULL)")
        db.executemany("INSERT INTO equity_study_inputs VALUES(?,?)", hashes.items())


def _archived(db: Connection, key: str, cutoff: str, now: datetime) -> EquityHistory:
    item = db.execute("SELECT version,data FROM company_price_history WHERE instrument=?", (key,)).fetchone()
    history = unpack(key, *item) if item else None
    if not history or history.through.isoformat() != cutoff or history.fetchedAt > now:
        raise ValueError("invalid_archived_market: " + key)
    return history


def _evaluate(db: Connection, symbols: list[str], stream: TextIO | None) -> dict:
    cutoff, now = export_info(db)
    hashes = dict(db.execute("SELECT file,digest FROM equity_study_inputs"))
    spy = _archived(db, BENCHMARK_ID, cutoff, now)
    panels = {h: [] for h in HORIZONS}
    companies = {}
    audit = csv.writer(stream) if stream else None
    if audit:
        audit.writerow(["symbol", "horizon", "signal", "direction", "trend", "strength", "operations", "valuation",
                        "financial_date", "eps", "pe", "percentile", "entry", "open", "exit", "close",
                        "stock_pct", "spy_pct", "correct", "low_pct", "high_pct", "period_end",
                        "filed", "growth_pct", "margin_change_pp", "operating_change_usd_m", "accession"])
    for symbol in symbols:
        key, cik = IDS[symbol], CIKS[symbol]
        history = _archived(db, key, cutoff, now)
        if not db.execute("SELECT 1 FROM company_sync WHERE instrument=? AND cik=?", (key, cik)).fetchone():
            raise ValueError("issuer_mismatch: " + symbol)
        rows = [Filing.model_validate_json(raw) for raw, in db.execute(
            "SELECT data FROM company_filing WHERE instrument=? AND cik=? AND observed<=? ORDER BY observed, rowid",
            (key, cik, now.isoformat()))]
        line = timeline(history, spy, rows)
        call = line.calls[history.through]
        figures = line.filings.get(call.financialDate)
        company = companies[symbol] = {
            "cik": cik, "start": str(history.bars[0].sessionDate), "bars": len(history.bars),
            "asOfLastClose": _CALL.dump_python(call, mode="json"), "filing": figures.url if figures else None,
            "windows": {},
        }
        for h in HORIZONS:
            result = validate(line, h)
            panels[h].append(result)
            company["windows"][h] = _compact(result.full)
            if audit:
                for sample in reversed(result.samples):
                    c = sample.call
                    report = line.filings[c.financialDate]
                    audit.writerow([symbol, h, c.sessionDate, c.direction, c.trend, c.strength, c.operations, c.valuation,
                                    c.financialDate, line.filings[c.financialDate].eps, c.pe, c.peRankPct,
                                    sample.entryDate, sample.entryOpen, sample.endDate, sample.endClose,
                                    sample.returnPct, sample.spyReturnPct, sample.correct,
                                    sample.lowPct, sample.highPct, report.end, report.filed, report.growthPct,
                                    report.marginChangePp, report.operatingChange,
                                    report.reference if report.reference.startswith(("10-K", "10-Q")) else ""])
    return {
        "rule": RULE, "through": str(spy.through), "benchmark": BENCHMARK_ID,
        "generatedAt": now.isoformat(),
        "rollup": {h: {g: _compact(pool(group, g)) for g in ("full", "early", "recent")}
                   for h, group in panels.items()},
        "companies": companies, "inputSha256": hashes,
    }


def run(root: Path, store: ResearchStore, symbols: list[str] | None, now: datetime, stream: TextIO | None = None) -> dict:
    if symbols is not None and (len(set(symbols)) != len(symbols) or not symbols):
        raise ValueError("choose_distinct_companies")
    if not store.read_only:
        _ingest(root, store, symbols or list(CIKS), now)
    with store.connect() as db:
        db.execute("BEGIN")
        export_info(db)
        available = dict(db.execute("SELECT instrument, cik FROM company_sync"))
        selected = symbols or [s for s, cik in CIKS.items() if available.get(IDS[s]) == cik]
        if not selected:
            raise ValueError("empty_equity_export")
        return _evaluate(db, selected, stream)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path, help="A facts/ and market/ input folder or a saved SQLite validation export")
    parser.add_argument("--symbols", nargs="+", choices=list(CIKS))
    parser.add_argument("--archive", type=Path, help="Optional NEW SQLite research archive, never an existing database")
    parser.add_argument("--windows", type=Path, help="Write each eligible window to a NEW CSV")
    args = parser.parse_args()
    with TemporaryDirectory() as folder:
        replay = args.root.is_file()
        if replay and args.archive:
            parser.error("An exported archive is opened for replay only")
        if not replay and not args.root.is_dir():
            parser.error("Missing inputs")
        path = args.root if replay else args.archive or Path(folder) / "study.sqlite3"
        if (not replay and path.exists()) or (args.windows and args.windows.exists()):
            parser.error("Outputs must be new files")
        if not replay:
            path.touch(mode=0o600, exist_ok=False)
        store = ResearchStore(path, read_only=replay)
        stream = args.windows.open("x", encoding="utf-8", newline="") if args.windows else None
        try:
            result = run(args.root, store, args.symbols, datetime.now(UTC), stream)
        finally:
            if stream:
                stream.close()
            store.close()
        print(json.dumps(result, indent=2, ensure_ascii=False, allow_nan=False))


if __name__ == "__main__":
    main()
