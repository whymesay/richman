"""Build issuer-disjoint development and later test panels from local, public data only."""

import csv
import gzip
import io
import json
import re
from bisect import bisect_left, bisect_right
from collections import Counter
from contextlib import ExitStack, contextmanager
from datetime import UTC, date, datetime
from hashlib import sha256
from math import isfinite
from pathlib import Path
from typing import Iterator, TextIO

from pydantic import ValidationError

from backend.company_financials import CATALOG_CIKS, parse_facts
from backend.equity_composite import Timeline, pct, timeline
from backend.equity_downside import FACTORS, TEST_START, features, unseen
from backend.equity_history import FIRST_EVALUATION, EquityHistory, HistoryBar, sessions
from backend.research_analysis import BENCHMARK_ID

THROUGH = date(2026, 12, 24)
AS_OF = datetime(2026, 12, 26, tzinfo=UTC)
PLAN = "0c268a37d12ff04dbad690661fc9757e65130ce1f5c9c070733c20d3f90bfc8c"
ROSTER = "35a2f382dbc40db6be91e0d9002ee5130b722cfd8920f40db04ea9411f9e2369"
CALENDAR = sessions(THROUGH.year)
DAYS = CALENDAR[:bisect_right(CALENDAR, THROUGH)]
FIRST = bisect_left(DAYS, FIRST_EVALUATION)
CUTOFF = bisect_left(DAYS, TEST_START)
HORIZONS = (20, 5, 60)
SIGNALS = ["symbol", "cik", "signal", "original", "trend", "strength", "operations", "valuation",
           "price", "growth", "margin", "multiple", "rank", "financialDate", "filed", "accession", *FACTORS]
OUTCOMES = ["horizon", "entry", "exit", "open", "close", "move", "dividendPct", "spyMove", "spyDividendPct"]


def digest(path: Path) -> str:
    with path.open("rb") as stream:
        h = sha256()
        for part in iter(lambda: stream.read(1 << 20), b""):
            h.update(part)
    return h.hexdigest()


def write_json(path: Path, data: object) -> None:
    with path.open("x", encoding="utf-8") as out:
        json.dump(data, out, indent=2, ensure_ascii=False, allow_nan=False)
        out.write("\n")


@contextmanager
def compressed(path: Path) -> Iterator[TextIO]:
    with path.open("xb") as out, gzip.GzipFile(fileobj=out, mode="wb", compresslevel=3, mtime=0) as zipped:
        with io.TextIOWrapper(zipped, encoding="utf-8", newline="") as text:
            yield text


def read_prices(path: Path, key: str) -> tuple[EquityHistory | None, dict[date, float], list[str]]:
    bars, dividends, errors = [], {}, []
    # A vendor sometimes reports an impossible OHLC bar. Leave a hole. Never
    # clip it to the range or carry the previous price into the missing day.
    with path.open(encoding="utf-8-sig", newline="") as stream:
        for row in csv.DictReader(stream):
            day = date.fromisoformat(row["Date"][:10])
            if day > THROUGH:
                continue
            if day in dividends:
                raise ValueError("duplicate_market_date")
            try:
                bar = HistoryBar(sessionDate=day, open=row["Open"], high=row["High"], low=row["Low"],
                                 close=row["Close"], volume=row["Volume"] or None, split=row["Stock Splits"])
            except ValidationError:
                if float(row["Stock Splits"]) != 0:
                    raise ValueError("invalid_action_day") from None
                errors.append(str(day))
                continue
            if not bar.volume:
                if bar.split:
                    raise ValueError("invalid_action_day")
                errors.append(str(day))
                continue
            dividend = float(row["Dividends"])
            if not isfinite(dividend) or dividend < 0:
                raise ValueError("invalid_dividend")
            dividends[day] = dividend
            bars.append(bar)
    history = EquityHistory(instrumentId=key, source="yfinance", fetchedAt=AS_OF, bars=bars) if bars else None
    return history, dividends, errors


def inputs(root: Path, issuer: dict, spy: EquityHistory, info: dict) -> tuple[Timeline | None, dict]:
    symbol, cik = issuer["symbol"], issuer["cik"]
    tape = root / "market" / f"{symbol}.csv"
    facts = root / "facts" / f"CIK{cik}.json.gz"
    if not tape.exists():
        info["status"] = "missingPrice"
        return None, {}
    meta = json.loads(tape.with_suffix(".meta").read_text())
    # The 2026 Yahoo symbol PARA belongs to Parabolic Technologies, not
    # Paramount (CIK 813828). Both have USD listings and overlap in dates.
    if symbol == "PARA":
        info.update(status="reusedTicker", priceSha=digest(tape), priceName=meta.get("longName"))
        return None, {}
    if (meta["symbol"] != symbol.replace(".", "-") or meta["currency"] != "USD" or
            meta["instrumentType"] != "EQUITY" or meta["exchangeTimezoneName"] != "America/New_York"):
        raise ValueError(f"price_identity: {symbol}")
    history, cash, invalid = read_prices(tape, symbol)
    info.update(priceSha=digest(tape), priceName=meta.get("longName") or meta.get("shortName"), invalid=invalid)
    if not history or len(history.bars) < 253:
        info["status"] = "shortTape"
        return None, {}
    info.update(first=str(history.bars[0].sessionDate), last=str(history.through), bars=len(history.bars))
    if not facts.exists():
        info["status"] = "missingFacts"
        return None, {}
    data = gzip.decompress(facts.read_bytes())
    info.update(factsSha=sha256(data).hexdigest(), filingName=json.loads(data)["entityName"])
    try:
        filings = parse_facts(data, cik, THROUGH, AS_OF)
    except ValueError as exc:
        if str(exc) != "company_taxonomy":
            raise
        filings = []
    if not filings:
        info["status"] = "noFilings"
        return None, {}
    info.update(status="available", filings=len(filings))
    return timeline(history, spy, filings), cash


def member(issuer: dict, day: str) -> bool:
    return any(start <= day and (not end or day < end) for start, end in issuer["membership"])


def as_of(line: Timeline, i: int, issuer: dict) -> tuple[list | None, str]:
    day = DAYS[i]
    call = line.calls.get(day)
    if not call or call.issue:
        return None, call.issue if call else "prices"
    vector = features(line, i)
    if vector is None:
        return None, "shortLookback"
    report = line.filings[call.financialDate]
    if not report.filed <= report.available < day:
        raise ValueError("disclosure_lookahead")
    return [issuer["symbol"], issuer["cik"], day, call.direction, call.trend, call.strength,
            call.operations, call.valuation, call.close, report.growthPct, report.marginChangePp, call.pe,
            call.peRankPct, call.financialDate, report.filed, report.reference, *vector], "eligible"


def outcome(line: Timeline, i: int, horizon: int, cash: dict, spy_cash: dict) -> list | None:
    held = DAYS[i + 1:i + horizon + 1]
    if len(held) != horizon or any(d not in line.stock or d not in line.spy for d in held):
        return None
    first, last = held[0], held[-1]
    entry, close = line.stock[first].open, line.stock[last].close
    spy_entry = line.spy[first].open
    # Buyers at the open on the ex-date do not receive the dividend.
    return [horizon, first, last, entry, close, pct(entry, close), 100 * sum(cash[d] for d in held[1:]) / entry,
            pct(spy_entry, line.spy[last].close), 100 * sum(spy_cash[d] for d in held[1:]) / spy_entry]


def collect(issuer: dict, info: dict, line: Timeline | None, cash: dict, spy_cash: dict, writers: dict) -> None:
    """Never ask whether a company will be in the index on the exit date."""
    held_out = unseen(issuer["cik"])
    reasons = Counter()
    info.update(heldOut=held_out, current="outside")
    for i in range(FIRST, len(DAYS)):
        if not member(issuer, DAYS[i].isoformat()):
            continue
        phase = (i - FIRST) % 20
        if i == len(DAYS) - 1:
            values, status = as_of(line, i, issuer) if line else (None, info["status"])
            info["current"] = status
            if values:
                writers["current"].writerow(values)
            continue
        if i < CUTOFF:
            if held_out or phase or i + 20 >= CUTOFF or not line:
                continue
            horizons = [20]
        else:
            horizons = [h for h in HORIZONS if i + h < len(DAYS) and (h == 20 or (i - FIRST) % h == 0)]
            if not horizons:
                continue
        values, status = as_of(line, i, issuer) if line else (None, info["status"])
        for horizon in horizons:
            result = outcome(line, i, horizon, cash, spy_cash) if values else None
            if i >= CUTOFF and horizon == 20 and not phase:
                reasons[status if result or not values else "outcomeGap"] += 1
            if not result:
                continue
            if horizon == 20 and phase:
                writers["offsets"].writerow([phase, DAYS[i], result[5], *values[-len(FACTORS):]])
            else:
                writers["development" if i < CUTOFF else "test"].writerow([*values, *result])
    info["test20"] = dict(reasons)


def interval_counts(roster: Path) -> dict[str, int]:
    """Keep unmatched and duplicated share-class intervals visible in the denominator."""
    signals = [str(DAYS[i]) for i in range(FIRST, len(DAYS) - 20, 20) if i >= CUTOFF]
    groups = Counter()
    with roster.open(encoding="utf-8", newline="") as stream:
        for item in csv.DictReader(stream):
            groups[item["reason"] or "mapped"] += sum(
                item["start"] <= d and (not item["end"] or d < item["end"]) for d in signals)
    return dict(groups)


def build(root: Path, output: Path) -> None:
    if digest(root / "pool.json") != PLAN or digest(root / "roster.csv") != ROSTER:
        raise ValueError("population_changed")
    issuers = json.loads((root / "pool.json").read_text())
    if len(set(r["cik"] for r in issuers)) != len(issuers):
        raise ValueError("duplicate_issuer")
    tape = root / "market/SPY.csv"
    spy, spy_cash, invalid = read_prices(tape, BENCHMARK_ID)
    if invalid or not spy or tuple(b.sessionDate for b in spy.bars) != DAYS:
        raise ValueError("incomplete_spy")
    output.mkdir(mode=0o700, parents=True, exist_ok=False)
    companies = []
    with ExitStack() as stack:
        writers = {}
        for name, header in (("development", SIGNALS + OUTCOMES), ("test", SIGNALS + OUTCOMES),
                             ("current", SIGNALS), ("offsets", ["phase", "signal", "move", *FACTORS])):
            writers[name] = csv.writer(stack.enter_context(compressed(output / f"{name}.csv.gz")))
            writers[name].writerow(header)
        with (output / "spy.csv").open("x", encoding="utf-8", newline="") as out:
            writer = csv.writer(out)
            writer.writerow(["date", "open", "close", "dividend"])
            for b in spy.bars:
                writer.writerow([b.sessionDate, b.open, b.close, spy_cash[b.sessionDate]])
        for n, issuer in enumerate(issuers):
            if issuer["cik"] in CATALOG_CIKS.values() or not re.fullmatch(r"[A-Z][A-Z.]{0,9}", issuer["symbol"]):
                raise ValueError("invalid_issuer")
            info = dict(issuer)
            line, dividends = inputs(root, issuer, spy, info)
            collect(issuer, info, line, dividends, spy_cash, writers)
            companies.append(info)
            if not (n + 1) % 25:
                print(f"assembled {n + 1}/{len(issuers)}", flush=True)
    write_json(output / "inputs.json", {
        "membershipWindows": interval_counts(root / "roster.csv"),
        "plan": PLAN, "roster": ROSTER, "spySha": digest(tape), "through": str(THROUGH),
        "files": {p.name: digest(p) for p in sorted(output.iterdir())}, "companies": companies,
    })
