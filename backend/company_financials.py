"""Comparable periods, in USD millions. Never infer a standalone quarter from a YTD amount."""

import json
from collections import defaultdict
from datetime import UTC, date, datetime, timedelta
from hashlib import sha256
from typing import Literal

from pydantic import ValidationError

from .company_records import CompanyRecord, Figures, Statement
from .market import NEW_YORK
from .models import UtcDatetime
from .research_profit import ISSUERS
from .research_quarters import quarter_series
from .research_sources import (
    ResearchSources, _SEC_ACCESSION, _SEC_PERIODIC_FORMS, _client, _fetch, _iso_date, _sec_archive,
)
from .research_store import ResearchStore


class Filing(Figures):
    source: Literal["sec", "issuer", "manual", "demo", "yahoo"]
    # The date of observation is only an upper bound when the publisher omits disclosure time.
    filedKnown: bool = True
    revenueBasis: Literal["total", "operating", "reported"] = "reported"
    reference: str
    url: str | None
    observed: UtcDatetime | None
    start: date | None = None
    baseUrl: str | None = None


_TAGS = {
    "revenue": ("RevenueFromContractWithCustomerExcludingAssessedTax", "Revenues", "SalesRevenueNet"),
    "gross": ("GrossProfit",), "operating": ("OperatingIncomeLoss",), "net": ("NetIncomeLoss",),
    "cash": ("NetCashProvidedByUsedInOperatingActivities",),
    "capex": ("PaymentsToAcquirePropertyPlantAndEquipment",),
    "eps": ("EarningsPerShareDiluted",), "assets": ("Assets",), "liabilities": ("Liabilities",),
}


def parse_facts(body: bytes, cik: str, cutoff: date, now: datetime) -> list[Filing]:
    payload = json.loads(body)
    if not isinstance(payload, dict) or str(payload.get("cik")).zfill(10) != cik:
        raise ValueError("company_identity")
    facts = payload.get("facts")
    gaap = facts.get("us-gaap") if isinstance(facts, dict) else None
    if not isinstance(gaap, dict):
        raise ValueError("company_taxonomy")
    # A statement must be reproducible from a single accession, not a join of
    # line items revised in different filings. Discard conflicting contexts.
    periods = defaultdict(lambda: defaultdict(set))
    for name, tags in _TAGS.items():
        for tag in tags:
            concept = gaap.get(tag)
            units = concept.get("units") if isinstance(concept, dict) else None
            rows = units.get("USD/shares" if name == "eps" else "USD") if isinstance(units, dict) else None
            if not isinstance(rows, list):
                continue
            for item in rows[:20000]:
                if not isinstance(item, dict) or item.get("form") not in _SEC_PERIODIC_FORMS:
                    continue
                start, end, filed = (_iso_date(item.get(k)) for k in ("start", "end", "filed"))
                accession, value = item.get("accn"), item.get("val")
                if (not end or not filed or not end <= filed <= cutoff or not isinstance(accession, str)
                        or not _SEC_ACCESSION.fullmatch(accession)
                        or type(value) not in (float, int) or not abs(value) <= 1e16):
                    continue
                if name in ("assets", "liabilities"):
                    if "start" in item:
                        continue
                elif not start or not (75 <= (end-start).days + 1 <= 105 or 350 <= (end-start).days + 1 <= 380):
                    continue
                key = (end, filed, accession, item["form"], start)
                periods[key][name].add(value if name == "eps" else value / 1_000_000)
    statements = []
    for (end, filed, accession, form, start), items in list(periods.items()):
        if not start or len(items["revenue"]) != 1:
            continue
        annual = (end - start).days > 300
        if annual and not form.startswith("10-K"):
            continue
        balance = periods.get((end, filed, accession, form, None), {})
        values = {k: next(iter(v)) for k, v in (items | balance).items() if len(v) == 1}
        try:
            statements.append(Filing(
                period="annual" if annual else "quarter", start=start, end=end, filed=filed, source="sec",
                reference=f"{form} · {accession}", observed=now,
                url=f"{_sec_archive(cik, accession)}{accession}-index.htm", **values,
            ))
        except ValidationError:
            continue
    return statements


def sec_identity(sources: ResearchSources, instrument: str) -> str | None:
    if "sec_edgar" not in sources.filing_vendors or not sources._sec_user_agent:
        return None
    matches = [cik for cik, ids in sources._companies.items() if instrument in ids]
    return matches[0] if len(matches) == 1 else None


def collect(sources: ResearchSources, cik: str, now: datetime) -> list[Filing] | None:
    cutoff = now.astimezone(NEW_YORK).date() - timedelta(days=1)
    with _client() as client:
        return _fetch(client, f"https://data.sec.gov/api/xbrl/companyfacts/CIK{cik}.json",
                      lambda body: parse_facts(body, cik, cutoff, now),
                      headers={"User-Agent": sources._sec_user_agent}, max_bytes=32*1024*1024,
                      timeout=15, allow_gzip=True)


def sync(store: ResearchStore, sources: ResearchSources, instrument: str, now: datetime) -> int:
    cik = sec_identity(sources, instrument)
    if not cik:
        raise ValueError("company_sec_config")
    with store.connect() as db:
        db.execute("BEGIN IMMEDIATE")
        row = db.execute("SELECT attempted FROM company_sync WHERE instrument=? AND cik=?", (instrument, cik)).fetchone()
        if row and now - datetime.fromisoformat(row[0]) < timedelta(minutes=1):
            raise ValueError("company_sync_wait")
        db.execute("""INSERT INTO company_sync VALUES (?,?,?,NULL)
            ON CONFLICT(instrument) DO UPDATE SET attempted=excluded.attempted, cik=excluded.cik,
            succeeded=CASE WHEN company_sync.cik=excluded.cik THEN company_sync.succeeded END""",
                   (instrument, cik, now.isoformat()))
    statements = collect(sources, cik, now)
    if not statements:
        raise ValueError("company_sec_unavailable" if statements is None else "company_sec_empty")
    with store.connect() as db:
        for row in statements:
            identity = sha256(row.model_dump_json(exclude={"observed"}).encode()).hexdigest()
            db.execute("INSERT OR IGNORE INTO company_filing VALUES (?,?,?,?,?)",
                       (instrument, cik, identity, now.isoformat(), row.model_dump_json()))
        added = db.total_changes
        db.execute("UPDATE company_sync SET succeeded=? WHERE instrument=? AND cik=? AND attempted=?",
                   (now.isoformat(), instrument, cik, now.isoformat()))
    return added


def _sample(instrument: str, today: date) -> list[Filing]:
    scale = 1 if instrument == "XNAS:AAPL" else (sum(map(ord, instrument)) % 9 + 2) / 12
    rows = []
    apple = instrument == "XNAS:AAPL"
    special = {
        date(2025, 12, 31): (date(2026, 2, 3), 106000), date(2026, 3, 31): (date(2026, 5, 5), 102000),
        date(2026, 6, 30): (date(2026, 8, 4), 99000), date(2026, 9, 30): (date(2026, 11, 3), 96000),
    }
    fiscal = []
    for year in range(today.year - 5, today.year + 1):
        for month in (3, 6, 9, 12):
            end = date(year, month, 30 if month in (6, 9) else 31)
            filed = end + timedelta(days=34)
            factor = (year - 2025) * (0.045 + scale * .03)
            sales = (88000 + month * 950) * (1 + factor) * scale
            if apple and end in special:
                filed, sales = special[end]
            if filed > today:
                continue
            margin = .2 + scale * .04 + factor / 5 + (month - 6) / 800
            current = Filing(period="quarter", end=end, filed=filed, revenue=round(sales),
                             gross=round(sales*(margin+.18)), operating=round(sales*margin),
                             net=round(sales*(margin-.04)), eps=round(sales*(margin-.04)/14500, 2),
                             cash=round(sales*(margin+.02)), capex=round(sales*.047),
                             assets=round(sales*3.8), liabilities=round(sales*2),
                             reference="合成财务报表", source="demo", observed=None, url=None)
            rows.append(current)
            fiscal.append(current)
            if month == (9 if apple else 12):
                if len(fiscal) == 4:
                    totals = {k: sum(getattr(q, k) for q in fiscal)
                              for k in ("revenue", "gross", "operating", "net", "cash", "capex", "eps")}
                    rows.append(current.model_copy(update={"period": "annual", **totals}))
                fiscal.clear()
    return rows


def _issuer(store: ResearchStore, instrument: str, now: datetime) -> list[Filing]:
    if instrument not in ISSUERS:
        return []
    series = quarter_series(store, instrument, now)
    results = []
    for row in series.rows:
        if row.collectedAt > now or (row.filed and row.filed > now.date()):
            continue
        for side in ("current", "prior"):
            amounts = getattr(row, side)
            cash = getattr(row.cash, side) if row.cash else None
            if amounts.revenue <= 0:
                continue
            results.append(Filing(
                period="quarter", end=amounts.end, filed=row.filed or row.collectedAt.date(),
                filedKnown=row.filed is not None, source="issuer",
                reference="公司公告" + (" · 现金流由累计数相减" if row.cash and row.cash.basis == "difference" else ""),
                url=row.url, baseUrl=row.cash.baseUrl if row.cash else None, observed=row.collectedAt,
                revenue=amounts.revenue/1e6, gross=amounts.gross/1e6, operating=amounts.operating/1e6, net=amounts.net/1e6,
                cash=cash.operatingCash/1e6 if cash else None, capex=cash.purchases/1e6 if cash else None,
            ))
    return results


def filings(store: ResearchStore, public: ResearchStore, scope: tuple[bool, str], now: datetime,
            records: list[CompanyRecord], cik: str | None) -> tuple[list[Filing], datetime | None]:
    demo, instrument = scope
    last_sync = None
    if demo:
        rows = _sample(instrument, now.date())
    else:
        rows = _issuer(public, instrument, now)
        with store.connect() as db:
            sync_row = db.execute("SELECT succeeded,cik FROM company_sync WHERE instrument=?", (instrument,)).fetchone()
            if sync_row and (not cik or cik == sync_row[1]):
                last_sync = datetime.fromisoformat(sync_row[0]) if sync_row[0] else None
                rows += [Filing.model_validate_json(raw) for raw, in db.execute(
                    "SELECT data FROM company_filing WHERE instrument=? AND cik=? AND observed<=? ORDER BY observed",
                    (instrument, sync_row[1], now.astimezone(UTC).isoformat()))]
            rows += [Filing.model_validate_json(raw) for raw, in db.execute(
                "SELECT data FROM company_filing WHERE instrument=? AND cik='yahoo' AND observed<=? ORDER BY observed DESC",
                (instrument, now.isoformat()))]
    for record in records:
        row = record.data
        if not record.archived and isinstance(row, Statement):
            rows.append(Filing(**row.model_dump(exclude={"kind", "url"}), source="manual",
                               url=str(row.url) if row.url else None, observed=record.at))
    return sorted(rows, key=lambda f: (f.end, f.filedKnown, f.source != "yahoo", f.filed,
                                       f.observed or datetime.min.replace(tzinfo=UTC), f.reference), reverse=True), last_sync
