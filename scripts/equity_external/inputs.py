"""Physical tape validation and dated identity checks for the disclosed-holdings study."""

import csv
import gzip
import json
from bisect import bisect_right
from dataclasses import dataclass
from datetime import date
from math import isfinite, prod
from pathlib import Path
from xml.etree import ElementTree

from pydantic import ValidationError

from backend.company_financials import parse_facts
from backend.equity_composite import timeline
from backend.equity_history import EquityHistory, HistoryBar
from scripts.equity_oos.panel import AS_OF, DAYS, THROUGH, digest
from scripts.equity_oos.rosters import read

from .model import D
from .roster import FILTER, reports

SESSIONS = frozenset(DAYS)


@dataclass
class Tape:
    prices: dict[date, tuple]
    actions: dict[date, float]
    segments: list[list[HistoryBar]]
    invalid: list[str]
    breaks: list[date]


def market(path: Path) -> Tape:
    meta = json.loads(path.with_suffix(".meta").read_bytes())
    if (meta.get("currency") != "USD" or meta.get("instrumentType") != "EQUITY"
            or meta.get("symbol") != path.stem or meta.get("exchangeTimezoneName") != "America/New_York"):
        raise ValueError("issuer_mismatch")
    record = Tape({}, {}, [[]], [], [])
    previous = date.min
    with path.open(encoding="utf-8-sig", newline="") as f:
        for r in csv.DictReader(f):
            day = D(r["Date"][:10])
            if day > THROUGH:
                continue
            if previous >= day:
                raise ValueError("unordered_tape")
            previous = day
            ratio = float(r["Stock Splits"])
            cash = float(r["Dividends"] or "nan")
            if ratio != 0.:
                if not 1e-5 <= ratio <= 1e5:
                    raise ValueError("bad_split_ratio")
                record.actions[day] = ratio
            try:
                bar = HistoryBar(sessionDate=day, open=r["Open"], high=r["High"], low=r["Low"], close=r["Close"],
                                 volume=r["Volume"] or None, split=ratio)
            except ValidationError:
                bar = None
            if not bar or not bar.volume or day not in SESSIONS or not isfinite(cash) or cash < 0:
                record.invalid.append(str(day))
                if ratio:
                    record.breaks.append(day)
                    record.segments.append([])
                continue
            record.segments[-1].append(bar)
            record.prices[day] = (bar.open, bar.close, cash)
    return record


def fund(root: Path) -> dict:
    """Only contemporaneous, uniquely matched portfolio holdings can verify a ticker."""
    manifest = json.loads((root / "pool/filings.json").read_bytes())
    rows = read(root / "pool/identities.csv")
    known = {(r["filed"], r["isin"]): r for r in rows if r["status"] == "included"}
    if len(known) != sum(r["status"] == "included" for r in rows):
        raise ValueError("duplicate_held_security")
    lookup = {}
    for release, record in zip(reports(root / "sources"), manifest, strict=True):
        end, filed = record["asof"], record["filed"]
        file = root / "sources" / (end + ".xml.gz")
        if (release["file_date"] != filed or release["period_ending"] != end
                or digest(file) != record["sha"] or release["adsh"] != record["accession"]):
            raise ValueError("fund_ledger_changed")
        session = DAYS[bisect_right(DAYS, D(end))-1]
        data = ElementTree.fromstring(gzip.decompress(file.read_bytes()))
        for holding in data.findall(".//{*}invstOrSec"):
            if not all(holding.findtext("{*}" + k) == v for k, v in FILTER.items()):
                continue
            identifier = holding.find("{*}identifiers/{*}isin")
            isin = identifier.get("value") if identifier is not None else None
            link = known.get((filed, isin))
            if not link or holding.findtext("{*}name") != link["holding"]:
                continue
            qty, value = float(holding.findtext("{*}balance")), float(holding.findtext("{*}valUSD"))
            price = value/qty if qty > 0 and value > 0 else None
            key = (link["cik"], filed)
            if key in lookup:
                raise ValueError("repeated_fund_price")
            lookup[key] = dict(holdingEnd=end, holdingFiled=filed, holdingRef=record["accession"], isin=isin,
                               holdingSession=str(session), holdingPrice=price)
    if len(lookup) != len(known):
        raise ValueError("missing_asof_holding")
    return lookup


def identity(issuer: dict, day: date, holdings: dict, stock: Tape) -> tuple[dict | None, str]:
    for start, stop in issuer["membership"]:
        if start <= str(day) and (not stop or str(day) < stop):
            filed = date.fromordinal(D(start).toordinal()-1)
            point = holdings[issuer["cik"], str(filed)]
            when = D(point["holdingSession"])
            quote = point["holdingPrice"]
            if not when <= filed < day:
                raise ValueError("future_fund_record")
            if when not in stock.prices or not quote or not isfinite(quote):
                return None, "missingAnchor"
            # Undo split restatements to compare dollars per contemporaneous share.
            basis = prod(ratio for d, ratio in stock.actions.items() if d > when)
            price = stock.prices[when][1] * basis
            diff = (price/quote-1)*100
            if abs(diff) > 2 + 1e-9:
                return None, "mismatchedAnchor"
            return dict(point, anchorPrice=price, anchorDifferencePct=diff), "ok"
    raise ValueError("outside_fund")


def filings(path: Path, cik: str):
    try:
        return parse_facts(gzip.decompress(path.read_bytes()), cik, THROUGH, AS_OF)
    except ValueError as error:
        if str(error) != "company_taxonomy":
            raise
        return []


def histories(tape: Tape, symbol: str, spy: EquityHistory, observations: list):
    # A no-volume action is a break. A new segment cannot inherit pre-break earnings or averages.
    # Earlier quotes in Yahoo are already on final share units. Convert them back to the segment's
    # last share units before matching historical EPS. No fabricated bars are inserted.
    lines = {}
    for segment in tape.segments:
        if len(segment) < 253:
            continue
        divisor = prod(v for d, v in tape.actions.items() if d > segment[-1].sessionDate)
        first = segment[0].sessionDate
        if divisor != 1:
            segment = [b.model_copy(update={k: getattr(b, k)*divisor for k in ("open", "close", "low", "high")})
                       for b in segment]
        history = EquityHistory(instrumentId=symbol, source="yfinance", fetchedAt=AS_OF, bars=segment)
        line = timeline(history, spy, observations)
        for d in tape.prices:
            if first <= d <= history.through:
                lines[d] = line, divisor
    return lines
