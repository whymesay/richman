"""Read AlphaPilot's public Parquet files. No symbol leaves this machine."""

from datetime import UTC, date, datetime, time, timedelta
from email.utils import formatdate, parsedate_to_datetime
from math import isfinite
import os
from pathlib import Path
import re
from tempfile import TemporaryDirectory
from time import monotonic
from typing import Literal

import httpx
import polars as pl
from pydantic import BaseModel, FiniteFloat

from .market import current_price_session, equity_calendar
from .models import DailyBar, Instrument, UtcDatetime
from .quote_vendors import FeedLocks, PriceRow


Market = Literal["us", "crypto"]
IndexName = Literal["sp500", "nasdaq100", "dowjones"]
_FIRST_YEAR = {"us": 2016, "crypto": 2020}
_COLUMNS = ("datetime", "open", "high", "low", "close", "volume")
_SPLITS = ("date", "numerator", "denominator", "spin")
_FACT = ("item", "start", "end", "value")
_MEMBERS = ("index", "symbol", "start", "end")
_TABLES = {
    "splits/us": ("symbol", *_SPLITS),
    "ciks/us": ("symbol", "cik", "from", "to"),
    "financials/us": ("cik", *_FACT, "unit", "form", "accn", "available", "span"),
    "index_members/us": _MEMBERS,
}
_LOCKS = FeedLocks()
_CHECKED: dict[Path, float] = {}
_RETRY: dict[Path, float] = {}


class DailyHistory(BaseModel):
    source: Literal["alphapilot"]
    market: Market
    symbol: str
    year: int
    basis: Literal["unadjusted", "perpetual"]
    bars: list[DailyBar]


def _usable(path: Path, key: str) -> bool:
    required = _TABLES.get("/".join(key.split("/")[:2]), ("coin", *_COLUMNS))
    try:
        frame = pl.scan_parquet(path, glob=False)
        return (set(required).issubset(frame.collect_schema())
                and frame.select(pl.len()).collect().item() > 0)
    except pl.exceptions.PolarsError:
        return False


def _download(path: Path, key: str) -> None:
    # Preserve the server's modification time for conditional GETs across restarts.
    headers = {}
    if path.is_file() and _usable(path, key):
        headers["If-Modified-Since"] = formatdate(path.stat().st_mtime, usegmt=True)
    started = monotonic()
    with httpx.stream("GET", f"https://data.alphapilot.tech/{key}.parquet",
                      headers=headers, timeout=15.0) as response:
        if response.status_code == 304 and headers:
            return
        response.raise_for_status()
        if response.status_code != 200:
            raise ValueError("Incomplete AlphaPilot response")
        modified = parsedate_to_datetime(response.headers["last-modified"])
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        with TemporaryDirectory(dir=path.parent) as temp:
            candidate = Path(temp) / path.name
            with candidate.open("wb") as tmp:
                for chunk in response.iter_bytes(256 * 1024):
                    if tmp.tell() + len(chunk) > 160 * 1024**2 or monotonic() - started > 120:
                        raise ValueError("AlphaPilot partition limit exceeded")
                    tmp.write(chunk)
            if not _usable(candidate, key):
                raise ValueError("Invalid AlphaPilot partition")
            os.utime(candidate, (modified.timestamp(), modified.timestamp()))
            candidate.replace(path)


def _partition(key: str) -> Path:
    root = os.getenv("RICHMAN_ALPHAPILOT_CACHE") or "~/.cache/richman/alphapilot"
    path = Path(root).expanduser() / f"{key}.parquet"
    with _LOCKS.for_key(path):
        now = monotonic()
        if now < _RETRY.get(path, 0):
            raise OSError("AlphaPilot retry pending")
        if now >= _CHECKED.get(path, 0) or not path.is_file():
            try:
                with _LOCKS.upstream:
                    _download(path, key)
            except (httpx.HTTPError, OSError, ValueError, KeyError, TypeError, OverflowError, pl.exceptions.PolarsError) as exc:
                _RETRY[path] = monotonic() + 60
                raise OSError("AlphaPilot partition unavailable") from exc
            _CHECKED[path] = monotonic() + 1800
    return path


def _select(key: str, where: pl.Expr, columns: tuple[str, ...]) -> pl.DataFrame:
    path = _partition(key)
    try:
        return pl.scan_parquet(path, glob=False).filter(where).select(columns).collect()
    except pl.exceptions.PolarsError as exc:
        _CHECKED.pop(path, None)
        raise OSError("Invalid AlphaPilot data") from exc


def _rows(key: str, symbol: str) -> list[tuple]:
    field, columns = ("symbol", _SPLITS) if key == "splits/us" else ("coin", _COLUMNS)
    return _select(key, pl.col(field) == symbol, columns).sort(columns[0]).rows()


def _raw(market: Market, symbol: str, start: date, end: date) -> list[DailyBar]:
    bars = []
    for year in range(start.year, (end - timedelta(days=1)).year + 1):
        for stamp, open_, high, low, close, volume in _rows(f"kline/1d/{market}/{year}", symbol):
            if not isinstance(stamp, datetime) or stamp.time() != time.min or stamp.year != year:
                raise ValueError("Invalid AlphaPilot session")
            day = stamp.date()
            if not start <= day < end:
                continue
            bar = DailyBar(sessionDate=day, open=open_, high=high, low=low, close=close, volume=volume)
            if (bars and bars[-1].sessionDate >= day
                    or not bar.low <= min(bar.open, bar.close) <= max(bar.open, bar.close) <= bar.high):
                raise ValueError("Invalid AlphaPilot bar")
            bars.append(bar)
    return bars


def equity_prices(instrument: Instrument, start: date, end: date) -> list[PriceRow]:
    symbol = instrument.symbol.replace(".", "-")
    bars = _raw("us", symbol, start, end)
    if not bars:
        return []
    # Apply each action strictly before its effective date, even across missing sessions.
    actions = [row for row in _rows("splits/us", symbol) if start < row[0] < end]
    if len(set(actions)) != len(actions):
        raise ValueError("Duplicate AlphaPilot action")
    prices = []
    factor = volume_factor = 1.0
    for bar in reversed(bars):
        while actions and actions[-1][0] > bar.sessionDate:
            _, numerator, denominator, spin = actions.pop()
            if not all(isfinite(x) and x > 0 for x in (numerator, denominator)) or not isinstance(spin, bool):
                raise ValueError("Invalid AlphaPilot split")
            ratio = numerator / denominator
            factor *= ratio
            # A spin-off changes the parent's reference price, not its share count.
            if not spin:
                volume_factor *= ratio
            if not isfinite(factor) or factor <= 0 or not isfinite(volume_factor) or volume_factor <= 0:
                raise ValueError("Invalid AlphaPilot adjustment")
        prices.append((bar.sessionDate, bar.open / factor, bar.high / factor, bar.low / factor,
                       bar.close / factor, None if bar.volume is None else bar.volume * volume_factor))
    return prices[::-1]


def _symbol(market: Market, symbol: str) -> str:
    symbol = symbol.strip().upper()
    pattern = r"[A-Z0-9][A-Z0-9.-]{0,31}"
    if not re.fullmatch(pattern, symbol):
        raise ValueError("invalid_alphapilot_query")
    return symbol.replace(".", "-") if market == "us" else symbol


def daily_history(market: Market, symbol: str, year: int, now: datetime) -> DailyHistory:
    symbol = _symbol(market, symbol)
    if not _FIRST_YEAR[market] <= year <= now.year:
        raise ValueError("invalid_alphapilot_query")
    if market == "us":
        last = current_price_session("equity", now, completed_equity=True)
    else:
        last = current_price_session("crypto", now)
    start = date(year, 1, 1)
    end = min(date(year + 1, 1, 1), last + timedelta(days=1))
    try:
        bars = _raw(market, symbol, start, end) if start < end else []
        if market == "us":
            sessions = equity_calendar(year)
            bars = [bar for bar in bars if sessions.is_session(bar.sessionDate)]
    except (TypeError, ValueError, OverflowError) as exc:
        raise OSError("Invalid AlphaPilot history") from exc
    return DailyHistory(source="alphapilot", market=market, symbol=symbol, year=year,
                        basis="perpetual" if market == "crypto" else "unadjusted", bars=bars)


class FilingFact(BaseModel):
    item: str
    start: date | None
    end: date
    span: str
    value: FiniteFloat
    unit: str


class AlphaPilotFiling(BaseModel):
    cik: str
    accession: str
    form: str
    availableAt: UtcDatetime
    facts: list[FilingFact]


class FinancialHistory(BaseModel):
    source: Literal["alphapilot"]
    symbol: str
    year: int
    asOf: UtcDatetime
    filings: list[AlphaPilotFiling]


def _filing_filter(symbol: str, year: int, cutoff: datetime) -> pl.Expr | None:
    # The provider timestamps are naive UTC. A ticker can change issuer mid-day.
    stamp = pl.col("available")
    window = (stamp >= datetime(year, 1, 1)) & (stamp <= cutoff)
    if re.fullmatch(r"[0-9]{10}", symbol):
        return window & (pl.col("cik") == symbol)
    mapping = _select("ciks/us", pl.col("symbol") == symbol, _TABLES["ciks/us"])
    issuers = []
    for _, cik, start, end in mapping.iter_rows():
        if not cik or not isinstance(start, datetime) or (end is not None and end < start):
            raise OSError("Invalid AlphaPilot issuer interval")
        if start > cutoff or (end is not None and end.year < year):
            continue
        match = (pl.col("cik") == cik) & (stamp >= start)
        issuers.append(match if end is None else match & (stamp <= end))
    return window & pl.any_horizontal(issuers) if issuers else None


def financial_history(symbol: str, year: int, as_of: date | None, now: datetime) -> FinancialHistory:
    symbol = _symbol("us", symbol)
    now = now.astimezone(UTC)
    day = as_of or now.date()
    if not 2009 <= year <= day.year or day > now.date():
        raise ValueError("invalid_alphapilot_query")
    cutoff = min(now, datetime.combine(min(day, date(year, 12, 31)), time.max, UTC))
    result = FinancialHistory(source="alphapilot", symbol=symbol, year=year, asOf=cutoff, filings=[])
    try:
        where = _filing_filter(symbol, year, cutoff.replace(tzinfo=None))
        if where is None:
            return result
        rows = _select(f"financials/us/{year}", where, _TABLES["financials/us"])
        result.filings = _filings(rows)
    except (TypeError, ValueError, OverflowError, pl.exceptions.PolarsError) as exc:
        raise OSError("Invalid AlphaPilot financials") from exc
    return result


def _filings(rows: pl.DataFrame) -> list[AlphaPilotFiling]:
    try:
        # Keep amendments and comparative periods with their actual filing.
        filings: dict[str, AlphaPilotFiling] = {}
        for cik, item, start, end, value, unit, form, accession, available, span in rows.iter_rows():
            if not all((cik, item, unit, form, accession, span)) or not isinstance(available, datetime):
                raise ValueError("Invalid filing")
            stamp = available.replace(tzinfo=UTC)
            if end > stamp.date() or (start is not None and start > end):
                raise ValueError("Invalid fiscal period")
            if accession not in filings:
                filings[accession] = AlphaPilotFiling(cik=cik, accession=accession, form=form, availableAt=stamp, facts=[])
            filing = filings[accession]
            if (filing.cik, filing.form, filing.availableAt) != (cik, form, stamp):
                raise ValueError("Inconsistent filing metadata")
            filing.facts.append(FilingFact(item=item, start=start, end=end, value=value, unit=unit, span=span))
        return sorted(filings.values(), key=lambda f: (f.availableAt, f.accession), reverse=True)
    except (TypeError, ValueError, OverflowError, pl.exceptions.PolarsError) as exc:
        raise OSError("Invalid AlphaPilot financials") from exc


def recent_filings(symbols: list[str], now: datetime, since: date) -> dict[str, list[AlphaPilotFiling]]:
    """Scan each filing year once for all current issuers, including the January rollover."""
    cutoff = now.astimezone(UTC).replace(tzinfo=None)
    # The last "to" can be the last completed trading day, not an open interval.
    table = _select("ciks/us", pl.lit(True), _TABLES["ciks/us"])
    try:
        latest = table["to"].max()
        covered = min(cutoff, latest) if isinstance(latest, datetime) and cutoff - latest <= timedelta(days=7) else cutoff
        mapping = table.filter(pl.col("symbol").is_in(symbols))
    except (TypeError, pl.exceptions.PolarsError) as exc:
        raise OSError("Invalid AlphaPilot issuer table") from exc
    issuers: dict[str, dict[str, tuple[datetime, datetime]]] = {}
    for symbol, cik, start, end in mapping.iter_rows():
        if not cik or not isinstance(start, datetime) or (end is not None and not isinstance(end, datetime)):
            raise OSError("Invalid AlphaPilot issuer interval")
        if start.tzinfo or (end is not None and (end.tzinfo or end < start)):
            raise OSError("Invalid AlphaPilot issuer interval")
        if start <= cutoff and (end is None or end >= covered):
            issuers.setdefault(symbol, {})[cik] = (start, end or cutoff)
    # An ambiguous or retired mapping must not lend another issuer's results to this ticker.
    current = {symbol: next(iter(matches.items())) for symbol, matches in issuers.items() if len(matches) == 1}
    if not current:
        return {}
    where = (pl.col("cik").is_in(list({cik for cik, _ in current.values()}))
             & (pl.col("available") <= cutoff) & (pl.col("end") >= since)
             & pl.col("form").is_in(["10-Q", "10-K", "20-F", "40-F", "10-Q/A", "10-K/A", "20-F/A", "40-F/A"])
             & pl.col("item").is_in(["revenue", "net_income", "operating_cash_flow", "total_assets", "total_liabilities"]))
    by_cik: dict[str, list[AlphaPilotFiling]] = {}
    for year in range(cutoff.year, since.year - 1, -1):
        rows = _select(f"financials/us/{year}", where, _TABLES["financials/us"])
        for filing in _filings(rows):
            by_cik.setdefault(filing.cik, []).append(filing)
    return {symbol: [f for f in by_cik.get(cik, []) if start <= f.availableAt.replace(tzinfo=None) <= end]
            for symbol, (cik, (start, end)) in current.items()}


class IndexMember(BaseModel):
    symbol: str
    since: date


class IndexSnapshot(BaseModel):
    source: Literal["alphapilot"]
    index: IndexName
    asOf: date
    coverageStart: date
    members: list[IndexMember]


def index_snapshot(index: IndexName, as_of: date, now: datetime) -> IndexSnapshot:
    if as_of > now.astimezone(UTC).date():
        raise ValueError("invalid_alphapilot_query")
    rows = _select("index_members/us", pl.col("index") == index, _MEMBERS)
    if rows.is_empty():
        raise OSError("Missing AlphaPilot index")
    members = {}
    try:
        for _, symbol, start, end in rows.iter_rows():
            if not symbol or not start or (end is not None and end <= start):
                raise ValueError("Invalid membership interval")
            # The exit date is exclusive. Do not expose future removals in historical snapshots.
            if start <= as_of and (end is None or as_of < end):
                if symbol in members and members[symbol].since != start:
                    raise ValueError("Overlapping membership intervals")
                members[symbol] = IndexMember(symbol=symbol, since=start)
        return IndexSnapshot(source="alphapilot", index=index, asOf=as_of, coverageStart=rows["start"].min(),
                             members=sorted(members.values(), key=lambda m: m.symbol))
    except (TypeError, ValueError, OverflowError, pl.exceptions.PolarsError) as exc:
        raise OSError("Invalid AlphaPilot index") from exc
