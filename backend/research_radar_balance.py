"""Reconstruct a release from public fields. Historical imports stay local."""
from datetime import date, timedelta

from pydantic import BaseModel, Field, FiniteFloat

from .models import UtcDatetime
from .research_capex import SYMBOLS, quarter
from .research_profit import ISSUERS
from .research_public import PublicFact, balance_facts, quarter_anchor, quarter_key, valid_balance
from .research_quarters import comparison, prior_ends


class CollectionGrowth(BaseModel):
    capturedAt: UtcDatetime
    previousUrl: str
    previousFiled: date
    imported: bool | None
    extracted: bool
    sales: FiniteFloat
    previousSales: FiniteFloat
    salesGrowthPct: FiniteFloat
    receivablesGrowthPct: FiniteFloat
    spreadPp: FiniteFloat


class PreviousInputs(BaseModel):
    capturedAt: UtcDatetime
    fetchedAt: UtcDatetime
    imported: bool | None
    extracted: bool
    facts: list[PublicFact] = Field(min_length=1, max_length=100)


CONVERSION_TOPICS = {s + ".conversion": s for s in SYMBOLS}


def stress_packet(lead, now):
    """A fixed what-if, anchored to the original announcement. No historical imports or user inputs."""
    from .research_claude import Packet

    names = _names(lead)
    if not names or lead.packet.evidence_issue(now):
        return None
    facts = []
    for name in names:
        group = quarter(name, lead.packet.facts)
        if not group:
            continue
        sales, profit, cash = group[1][:3]
        delay = sales.value * 2 / 100
        for label, value in (("假设延后收回金额", delay), ("试算经营现金流减净利润", cash.value-profit.value-delay)):
            facts.append(PublicFact(label=f"{name} · {label}", unit="USD", value=value,
                                    start=sales.start, date=sales.date, filed=sales.filed,
                                    source=sales.source, url=sales.url,
                                    basis="情景试算 · 相当于单季收入 2% 的收款移出本季，利润及其他现金流不变"))
    if facts:
        return Packet(subject="回款时点压力试算 · 仅假设", focus="cash", demo=False, facts=facts)


class Conversion(BaseModel):
    sales: FiniteFloat
    marginGap: FiniteFloat
    previousGap: FiniteFloat
    receivablesPct: FiniteFloat
    inventoryPct: FiniteFloat


def conversion(name, statements, balances):
    """Use only current-release fields, never a joined historical import."""
    amounts = quarter(name, statements)
    if not amounts or not valid_balance(balances):
        return None
    row, values = amounts
    sales, profit, cash = values[:3]
    first = balances[0]
    if (row.end, row.filed, row.url, sales.source) != (first.date, first.filed, first.url, first.source):
        return None
    offset = 4 if name == "MSFT" else 3
    old_sales, old_profit, old_cash = values[offset:offset+3]
    check = Conversion(
        sales=sales.value,
        marginGap=round(100 * (cash.value - profit.value) / sales.value, 4),
        previousGap=round(100 * (old_cash.value - old_profit.value) / old_sales.value, 4),
        receivablesPct=round(100 * balances[1].value / sales.value, 4),
        inventoryPct=round(100 * balances[2].value / sales.value, 4))
    return check, values, old_sales


def conversion_facts(name, statements, balances):
    projected = conversion(name, statements, balances)
    if not projected:
        return []
    check, values, old_sales = projected
    sales = values[0]

    def fact(label, unit, value, basis, period=sales):
        return PublicFact(source=period.source, label=name + " · " + label, value=value, unit=unit,
                          start=period.start, date=period.date, filed=period.filed, url=period.url, basis=basis)

    gap = "经营现金流率减净利率"
    basis = "单季经营现金流减净利润，除以单季营收"
    return [
        fact(gap, "个百分点", check.marginGap, basis),
        fact(gap, "个百分点", check.previousGap, basis, old_sales),
        fact("应收款项" if name == "MU" else "应收账款净额", "%", check.receivablesPct, "期末余额占单季营收"),
        fact("存货", "%", check.inventoryPct, "期末余额占单季营收"),
    ]


class BalanceCheck(BaseModel):
    conversion: Conversion
    growth: CollectionGrowth | None = None
    symbol: str
    end: date
    base: date
    filed: date
    capturedAt: UtcDatetime
    url: str | None
    adjacent: bool
    cashLessIncome: FiniteFloat
    receivables: FiniteFloat
    priorReceivables: FiniteFloat
    inventories: FiniteFloat
    priorInventories: FiniteFloat
    strippedCoverage: FiniteFloat
    priorStrippedCoverage: FiniteFloat
    assets: FiniteFloat
    obligations: FiniteFloat
    priorAssets: FiniteFloat
    priorObligations: FiniteFloat


class Inputs(BaseModel):
    capturedAt: UtcDatetime
    facts: list[PublicFact] = Field(min_length=24, max_length=24)


def _names(lead):
    if lead.category != "earnings" or not lead.packet or lead.packet.demo:
        return ()
    if lead.topic == "capexCycle" and lead.packet.focus == "capexCycle":
        return SYMBOLS
    if lead.topic in SYMBOLS and lead.packet.focus == "quality" and lead.packet.subject == "XNAS:" + lead.topic:
        return (lead.topic,)
    return ()


def _project(lead, name, inputs):
    facts = inputs.facts
    if name not in _names(lead):
        return
    projected = conversion(name, lead.packet.facts, facts)
    if not projected:
        return
    metrics, amounts, _ = projected
    sales, profit, cash = amounts[:3]
    if inputs.capturedAt.date() < sales.filed:
        return
    base = facts[12].date
    # Some releases show prior fiscal year-end. Never compare nine months of
    # accumulated balances with one quarter of reported operating cash flow.
    adjacent = (77 <= (sales.date - base).days <= 105
                and (not sales.start or base + timedelta(days=1) == sales.start))
    receivables, inventory, assets, liabilities = [f.value for f in facts[1:5]]
    prev_ar, prev_inv, prev_assets, prev_liabilities = [f.value for f in facts[13:17]]
    return BalanceCheck(
        conversion=metrics, symbol=name, end=sales.date, base=base, filed=sales.filed,
        capturedAt=inputs.capturedAt, url=sales.url,
        adjacent=adjacent, cashLessIncome=cash.value-profit.value,
        receivables=receivables, priorReceivables=prev_ar, inventories=inventory, priorInventories=prev_inv,
        assets=assets, obligations=liabilities, priorAssets=prev_assets, priorObligations=prev_liabilities,
        strippedCoverage=(assets - receivables - inventory) / liabilities,
        priorStrippedCoverage=(prev_assets - prev_ar - prev_inv) / prev_liabilities)


def capture(db, batch, now, leads):
    for lead in leads:
        names = _names(lead)
        if not names:
            continue
        key = lead.key()
        done = {row[0] for row in db.execute("SELECT symbol FROM radar_balance WHERE event=?", (key,))}
        if all(n in done for n in names) or lead.packet.evidence_issue(now):
            continue
        for name in names:
            if name in done:
                continue
            _, view = batch.get(batch.store, ISSUERS["XNAS:" + name], now)
            data = view.batch
            if (not data or view.state != "ok" or not view.fetchedAt or view.fetchedAt > now
                    or data.historicalImport or data.historicalExtract):
                continue
            # Require the same source, amounts, dates and publication as the
            # event, not just a latest cached release with the same ticker.
            if quarter(name, data.facts) != quarter(name, lead.packet.facts):
                continue
            facts = balance_facts(data)
            if not facts:
                continue
            inputs = Inputs(capturedAt=now, facts=facts)
            if _project(lead, name, inputs):
                db.execute("INSERT OR IGNORE INTO radar_balance(event,symbol,payload) VALUES (?,?,?)",
                           (key, name, inputs.model_dump_json()))


def _growth(lead, row, data, now):
    if (not row.adjacent or row.priorReceivables <= 0 or row.receivables < 0
            or not row.capturedAt <= data.capturedAt <= now or data.fetchedAt > data.capturedAt):
        return
    symbol = "XNAS:" + row.symbol
    source = ISSUERS[symbol]
    previous = quarter_anchor(source, data.facts)
    prior = previous and comparison(symbol, previous, data.facts, data.fetchedAt)
    if (not prior or not prior.filed or not row.base <= prior.filed < row.filed
            or prior.current.end != row.base or prior.current.revenue <= 0):
        return
    sales = quarter(row.symbol, lead.packet.facts)[1][0].value
    ar_pct = (row.receivables / row.priorReceivables - 1) * 100
    sales_pct = (sales / prior.current.revenue - 1) * 100
    return CollectionGrowth(capturedAt=data.capturedAt, previousUrl=prior.url,
                            previousFiled=prior.filed, imported=data.imported, extracted=data.extracted,
                            sales=sales, previousSales=prior.current.revenue, salesGrowthPct=round(sales_pct, 4),
                            receivablesGrowthPct=round(ar_pct, 4), spreadPp=round(ar_pct - sales_pct, 4))


def capture_growth(db, batch, now, leads):
    """Join two released quarters locally, including explicitly marked historical imports."""
    for lead in leads:
        if not _names(lead):
            continue
        rows = db.execute("""SELECT symbol,payload FROM radar_balance b WHERE event=? AND NOT EXISTS
                             (SELECT 1 FROM radar_collection_check c WHERE c.event=b.event AND c.symbol=b.symbol)""",
                          (lead.key(),)).fetchall()
        for name, raw in rows:
            try:
                row = _project(lead, name, Inputs.model_validate_json(raw))
                if not row or not row.adjacent:
                    continue
                source = ISSUERS["XNAS:" + name]
                _, view = batch.get(batch.store, source, now)
                current = view.batch
                if not current or quarter(name, current.facts) != quarter(name, lead.packet.facts):
                    continue
                end = quarter_anchor(source, current.facts)
                if not end:
                    continue
                prior = next(prior_ends(end, 1))
                _, earlier = batch.get(batch.store, quarter_key(source, prior), now)
                if not earlier.batch or not earlier.fetchedAt or earlier.fetchedAt > now:
                    continue
                data = PreviousInputs(capturedAt=now, fetchedAt=earlier.fetchedAt,
                                      imported=earlier.batch.historicalImport,
                                      extracted=earlier.batch.historicalExtract, facts=earlier.batch.facts)
                if _growth(lead, row, data, now):
                    db.execute("INSERT OR IGNORE INTO radar_collection_check VALUES (?,?,?)",
                               (lead.key(), name, data.model_dump_json()))
            except (KeyError, ValueError, TypeError, RecursionError):
                continue


def read_checks(db, event, now):
    if not _names(event.lead):
        return []
    rows = db.execute("SELECT symbol,payload FROM radar_balance WHERE event=? ORDER BY symbol", (event.id,))
    checks = []
    for name, payload in rows:
        inputs = Inputs.model_validate_json(payload)
        row = _project(event.lead, name, inputs)
        if not row or not event.openedAt <= row.capturedAt <= now:
            raise ValueError("radar_balance_inconsistent")
        growth = db.execute("SELECT payload FROM radar_collection_check WHERE event=? AND symbol=?",
                            (event.id, name)).fetchone()
        if growth:
            row.growth = _growth(event.lead, row, PreviousInputs.model_validate_json(growth[0]), now)
            if not row.growth:
                raise ValueError("radar_growth_inconsistent")
        checks.append(row)
    return checks
