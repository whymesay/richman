"""Comparable periods in USD millions. Never substitute a YTD amount for a standalone quarter."""

import json
from collections import defaultdict
from datetime import UTC, date, datetime, timedelta
from hashlib import sha256
from sqlite3 import Connection
from typing import Literal

from pydantic import PrivateAttr, ValidationError

from .company_records import Amount, CompanyRecord, Figures, Statement
from .company_sec_cash import CashProof, CashReconciliation, ReportedYtd
from .demo import DEMO_LAST_CLOSE
from .market import NEW_YORK
from .models import UtcDatetime
from .research_profit import ISSUERS
from .research_public import FeedBatch, _Meter, _QuotaReached
from .research_quarters import quarter_series
from .research_sources import (
    _SEC_ACCESSION,
    _SEC_PERIODIC_FORMS,
    ResearchSources,
    _client,
    _fetch,
    _iso_date,
    _sec_archive,
)
from .research_store import ResearchStore

FilingSource = Literal["sec", "issuer", "manual", "demo", "yahoo"]

# Exact listing IDs, never a fuzzy ticker match. This list also fixes the
# offline evaluation universe before testing. Exclude funds and SPY.
CATALOG_CIKS = {
    "XNAS:AAPL": "0000320193", "XNAS:MSFT": "0000789019", "XNAS:NVDA": "0001045810", "XNAS:AMZN": "0001018724",
    "XNAS:GOOGL": "0001652044", "XNAS:MU": "0000723125", "XNAS:META": "0001326801", "XNAS:TSLA": "0001318605",
    "XNYS:IBM": "0000051143", "XNYS:JPM": "0000019617", "XNYS:KO": "0000021344", "XNAS:WDC": "0000106040",
    "XNAS:AMD": "0000002488", "XNAS:MRVL": "0001835632", "XNAS:ARM": "0001973239", "XNAS:ALAB": "0001736297",
}


class Filing(Figures):
    source: FilingSource
    # The date of observation is only an upper bound when the publisher omits disclosure time.
    filedKnown: bool = True
    revenueBasis: Literal["total", "operating", "reported"] = "reported"
    reference: str
    url: str | None
    observed: UtcDatetime | None
    start: date | None = None
    baseUrl: str | None = None
    secCash: CashProof | None = None
    secYtd: ReportedYtd | None = None
    # Diluted USD/share for the very same 6M/9M column as secCash/secYtd.
    # Keep it separate from the standalone quarter and from USD millions.
    cumulativeEps: Amount | None = None
    productivePurchases: Amount | None = None
    # Keep the issuer's continuity and annual cross-check out of archived statement IDs.
    _issuer_continuous: bool = PrivateAttr(default=False)


_TAGS = {
    "revenue": ("RevenueFromContractWithCustomerExcludingAssessedTax", "Revenues", "SalesRevenueNet"),
    "gross": ("GrossProfit",), "operating": ("OperatingIncomeLoss",), "net": ("NetIncomeLoss",),
    "cash": ("NetCashProvidedByUsedInOperatingActivities",),
    "capex": ("PaymentsToAcquirePropertyPlantAndEquipment",),
    "productivePurchases": ("PaymentsToAcquireProductiveAssets",),
    "eps": ("EarningsPerShareDiluted",), "assets": ("Assets",), "liabilities": ("Liabilities",),
}


def parse_facts(body: bytes, cik: str, cutoff: date, now: datetime) -> list[Filing]:
    payload = json.loads(body)
    if not isinstance(payload, dict) or str(payload.get("cik")).zfill(10) != cik:
        raise ValueError("company_identity")
    match payload:
        case {"facts": {"us-gaap": dict() as gaap}}:
            pass
        case _:
            raise ValueError("company_taxonomy")
    # A statement must be reproducible from a single accession, not a join of
    # line items revised in different filings. Discard conflicting contexts.
    periods = defaultdict(lambda: defaultdict(set))
    cumulative_eps = defaultdict(set)
    reconciliation = CashReconciliation()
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
                if start:
                    reconciliation.observe(item, name, filed, start, end)
                    if name == "eps" and start < end and abs(value) <= 1e10:
                        cumulative_eps[accession, filed, start, end].add(value)
                if name in ("assets", "liabilities"):
                    if "start" in item:
                        continue
                elif not start or not (75 <= (end-start).days + 1 <= 105 or 350 <= (end-start).days + 1 <= 380):
                    continue
                key = (end, filed, accession, item["form"], start)
                periods[key][name].add(value if name == "eps" else value / 1_000_000)
    statements = []
    proofs = reconciliation.proofs(cik)
    cumulative = reconciliation.cumulative()
    for (end, filed, accession, form, start), items in list(periods.items()):
        if not start or len(items["revenue"]) != 1:
            continue
        annual = (end - start).days > 300
        if annual and not form.startswith("10-K"):
            continue
        balance = periods.get((end, filed, accession, form, None), {})
        values = {k: next(iter(v)) for k, v in (items | balance).items() if len(v) == 1}
        period = (accession, start, end)
        proof = proofs.get(period)
        if "capex" in items or values.get("productivePurchases", 0) < 0:
            values.pop("productivePurchases", None)
        if (any(len(items.get(key, ())) != 1 for key in ("revenue", "operating", "net"))
                or "cash" in items or "capex" in items or "productivePurchases" in items):
            proof = None
        column = proof or cumulative.get(period)
        if column:
            amounts = cumulative_eps[accession, filed, column.start, end]
            if len(amounts) == 1:
                values["cumulativeEps"] = next(iter(amounts))
        try:
            statements.append(Filing(
                period="annual" if annual else "quarter", start=start, end=end, filed=filed, source="sec",
                reference=f"{form} · {accession}", observed=now, secCash=proof,
                secYtd=cumulative.get(period) if not proof else None,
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


def manual_identity(sources: ResearchSources, instrument: str) -> str | None:
    explicit = sec_identity(sources, instrument)
    if (not explicit and getattr(sources, "_default_sec_map", False)
            and "sec_edgar" in sources.filing_vendors and sources._sec_user_agent):
        return CATALOG_CIKS.get(instrument)
    return explicit


def collect(sources: ResearchSources, cik: str, now: datetime, *, meter: _Meter | None = None) -> list[Filing] | None:
    cutoff = now.astimezone(NEW_YORK).date() - timedelta(days=1)
    with _client() as client:
        if meter:
            client.event_hooks["response"].append(meter.after_response)
        return _fetch(client, f"https://data.sec.gov/api/xbrl/companyfacts/CIK{cik}.json",
                      lambda body: parse_facts(body, cik, cutoff, now),
                      headers={"User-Agent": sources._sec_user_agent}, max_bytes=32*1024*1024,
                      timeout=15, allow_gzip=True)


def sync(store: ResearchStore, sources: ResearchSources, instrument: str, now: datetime, *,
         meter: _Meter | None = None, manual: bool = False) -> int:
    cik = manual_identity(sources, instrument) if manual else sec_identity(sources, instrument)
    if not cik:
        raise ValueError("company_sec_config")
    with store.connect() as db:
        db.execute("BEGIN IMMEDIATE")
        saved_sync = db.execute("SELECT cik, attempted, succeeded FROM company_sync WHERE instrument=?",
                                (instrument,)).fetchone()
        if saved_sync and saved_sync[0] == cik and now - datetime.fromisoformat(saved_sync[1]) < timedelta(minutes=1):
            raise ValueError("company_sync_wait")
        db.execute("""INSERT INTO company_sync VALUES (?,?,?,NULL)
            ON CONFLICT(instrument) DO UPDATE SET attempted=excluded.attempted, cik=excluded.cik,
            succeeded=CASE WHEN company_sync.cik=excluded.cik THEN company_sync.succeeded END""",
                   (instrument, cik, now.isoformat()))
    # Debit after the per-company cooldown. The public ledger may be in
    # this same SQLite file, so never hold the private transaction across it.
    if meter:
        try:
            meter.before_request(None)
        except _QuotaReached:
            # No request left this process. Release only our reservation, so
            # enabling a quota or resuming a source permits an immediate retry.
            claim = instrument, cik, now.isoformat()
            with store.connect() as db:
                if saved_sync:
                    db.execute("""UPDATE company_sync SET cik=?, attempted=?, succeeded=?
                               WHERE instrument=? AND cik=? AND attempted=?""", (*saved_sync, *claim))
                else:
                    db.execute("""DELETE FROM company_sync WHERE instrument=? AND cik=? AND attempted=?
                               AND succeeded IS NULL""", claim)
            raise
    try:
        statements = collect(sources, cik, now, meter=meter)
    finally:
        if meter and meter.responses:
            with meter.store.connect() as db:
                meter.save_bytes(db)
    if not statements:
        raise ValueError("company_sec_unavailable" if statements is None else "company_sec_empty")
    return append_sec(store, instrument, cik, now, statements)


def append_sec(store: ResearchStore, instrument: str, cik: str, now: datetime, statements: list[Filing]) -> int:
    """Append one authenticated issuer's disclosure versions after reserving its company_sync entry."""
    with store.connect() as db:
        db.execute("BEGIN IMMEDIATE")
        # Compare to the newest version of this accession and period, not
        # every version ever seen. A corrected filing can lose its cash proof
        # and return to a previously stored set of reported amounts.
        latest = {}
        for version, data in db.execute("""
            SELECT filing, data FROM company_filing
            WHERE instrument=? AND cik=? ORDER BY observed, rowid
        """, (instrument, cik)):
            saved = Filing.model_validate_json(data)
            latest[saved.reference, saved.start, saved.end] = (version, saved)
        for row in statements:
            previous = latest.get((row.reference, row.start, row.end))
            if previous and previous[1].model_copy(update={"observed": row.observed}) == row:
                continue
            exclude = {"observed"} | {key for key in ("secCash", "secYtd", "cumulativeEps", "productivePurchases")
                                      if getattr(row, key) is None}
            contents = row.model_dump_json(exclude=exclude)
            # Keep existing IDs for first observations, and append a new
            # version even if the contents cycle back to an earlier value.
            identity = sha256(((previous[0] if previous else "") + contents).encode()).hexdigest()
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
    for year in range(min(today.year, DEMO_LAST_CLOSE.year) - 5, today.year + 1):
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
            # Deliberately distinct synthetic cases for the cross-company view.
            # Leave the AAPL example and all imported filings untouched.
            if instrument in ("XNAS:AMZN", "XNAS:ALAB") and year >= 2026:
                sales *= .86
                margin -= .035
            if instrument == "XNYS:JPM" and year >= 2026:
                # Synthetic example of earnings catching up with the rally.
                sales *= 1.6
                margin += .025
            capex_rate = .11 if instrument == "XNAS:GOOGL" and year >= 2026 else .047
            current = Filing(period="quarter", end=end, filed=filed, revenue=round(sales),
                             gross=round(sales*(margin+.18)), operating=round(sales*margin),
                             net=round(sales*(margin-.04)), eps=round(sales*(margin-.04)/14500, 2),
                             cash=round(sales*(margin+.02)), capex=round(sales*capex_rate),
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


def _issuer(store: ResearchStore, instrument: str, now: datetime, batch: FeedBatch | None = None) -> list[Filing]:
    if instrument not in ISSUERS:
        return []
    series = quarter_series(store, instrument, now, batch=batch)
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
            results[-1]._issuer_continuous = series.continuous and not series.annualConflict
    return results


def _manual(records: list[CompanyRecord]) -> list[Filing]:
    return [Filing(**row.model_dump(exclude={"kind", "url"}), source="manual",
                   url=str(row.url) if row.url else None, observed=record.at)
            for record in records if not record.archived and isinstance(row := record.data, Statement)]


def _reported(db: Connection, ciks: dict[str, str | None], now: datetime, *, screen: bool = False
              ) -> tuple[dict[str, list[Filing]], dict[str, datetime]]:
    """One SQLite view for an individual company or the full local research list."""
    rows = {key: [] for key in ciks}
    last_sync = {}
    identities = {}
    for key, cik, updated in db.execute("""
        SELECT instrument, cik, succeeded FROM company_sync WHERE instrument IN (SELECT value FROM json_each(?))
    """, (json.dumps(list(ciks)),)):
        if not ciks[key] or ciks[key] == cik:
            identities[key] = cik
            if updated:
                last_sync[key] = datetime.fromisoformat(updated)
    today = now.astimezone(NEW_YORK).date()
    # For an active quarter the oldest YTD is two years earlier. A recent
    # annual needs one prior year. Keep a third year for 53-week calendars.
    # The full company page and archive always retain every observation.
    period_filter = " AND CASE WHEN json_valid(data) THEN json_extract(data, '$.end') END >= ?" if screen else ""
    args = [json.dumps(list(ciks)), now.astimezone(UTC).isoformat()]
    if screen:
        args.append((today - timedelta(days=3 * 366)).isoformat())
    for key, cik, raw in db.execute("""
        SELECT instrument, cik, data FROM company_filing
        WHERE instrument IN (SELECT value FROM json_each(?)) AND observed <= ?
    """ + period_filter + " ORDER BY observed, rowid", args):
        if cik == "yahoo" or identities.get(key) == cik:
            rows[key].append(Filing.model_validate_json(raw))
    if screen:
        # Preserve the distinction between stale, not yet filed, and absent.
        older = {key: ciks[key] for key, items in rows.items() if not any(
            (item.filed <= today or not item.filedKnown and item.observed)
            and (item.observed is None or item.observed <= now) for item in items
        )}
        if older:
            rows.update(_reported(db, older, now)[0])
    return rows, last_sync


def screen_filings(store: ResearchStore, public: ResearchStore, ciks: dict[str, str | None], now: datetime,
                   demo: bool, *, history: bool = False) -> dict[str, list[Filing]]:
    """Read statements only. Do not hydrate company analyses, notes or their evidence."""
    if demo:
        return {key: _sample(key, min(now.date(), DEMO_LAST_CLOSE.date())) for key in ciks}
    with store.connect() as db:
        db.execute("BEGIN")
        rows = local_statements(db, ciks, now, history=history)
    add_issuer_statements(public, rows, now)
    return rows


def local_statements(db: Connection, ciks: dict[str, str | None], now: datetime, *,
                     history: bool = False) -> dict[str, list[Filing]]:
    rows, _ = _reported(db, ciks, now, screen=not history)
    latest = db.execute("""
        SELECT r.instrument, r.data FROM company_record r
        WHERE r.demo=0 AND r.kind='statement' AND r.archived=0
          AND r.instrument IN (SELECT value FROM json_each(?))
          AND r.revision=(SELECT max(v.revision) FROM company_record v
                          WHERE v.demo=r.demo AND v.instrument=r.instrument AND v.id=r.id)
    """, (json.dumps(list(ciks)),))
    for key, raw in latest:
        rows[key].extend(_manual([CompanyRecord.model_validate_json(raw)]))
    return rows


def add_issuer_statements(public: ResearchStore, rows: dict[str, list[Filing]], now: datetime) -> None:
    ids = ISSUERS.keys() & rows.keys()
    if not ids or public.read_only and public.path and not public.path.is_file():
        return
    with public.connect() as db:
        db.execute("BEGIN")
        batch = FeedBatch(public, db, now)
        for key in ids:
            rows[key].extend(_issuer(public, key, now, batch))


def filings(store: ResearchStore, public: ResearchStore, scope: tuple[bool, str], now: datetime,
            records: list[CompanyRecord], cik: str | None) -> tuple[list[Filing], datetime | None]:
    demo, instrument = scope
    last_sync = None
    if demo:
        rows = _sample(instrument, now.date())
    else:
        rows = _issuer(public, instrument, now)
        with store.connect() as db:
            db.execute("BEGIN")
            reported, synced = _reported(db, {instrument: cik}, now)
        rows += reported[instrument]
        last_sync = synced.get(instrument)
    rows += _manual(records)
    return sorted(rows, key=lambda f: (f.end, f.filedKnown, f.source != "yahoo", f.filed,
                                       f.observed or datetime.min.replace(tzinfo=UTC), f.reference), reverse=True), last_sync
