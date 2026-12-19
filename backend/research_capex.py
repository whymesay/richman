"""Fixed comparison of cash investment and two suppliers' reported quarters.

Only the three closed issuer templates below can enter an automatic review.
This does not attribute any company's revenue to another company's purchases.
"""
from datetime import date

from pydantic import BaseModel, FiniteFloat

from .research_profit import ISSUERS
from .research_public import PublicFact

SUBJECT = "微软购置支出与英伟达、美光的收入及回款"
QUESTION = (
    "比较微软固定资产购置支出、英伟达与美光收入的单季同比方向，结合经营现金流判断扩张能否转成现金。"
    "主观察必须引用 E9、E18、E27 和至少一个现金指标 E10、E11、E19、E20、E28 或 E29。"
    "各公司季度截止日不同，购置支出是公司整体口径，不能推定采购关系、AI收入、订单归属或未来股价。"
    "反向解释应核查资金占用或收款错期。给出下一季能推翻判断的可比指标。"
)
SYMBOLS = ("MSFT", "NVDA", "MU")
FIELDS = ("营业收入", "净利润", "经营现金流")
SPEND = "购置固定资产支出"
BASIS = "单季同比 · 起止日为两期季末 · 同一公告"
MAIN_REFS = {"E9", "E18", "E27"}
CASH_REFS = {"E10", "E11", "E19", "E20", "E28", "E29"}


class CycleRow(BaseModel):
    symbol: str
    end: date
    prior: date
    filed: date
    revenueGrowth: FiniteFloat
    cashToProfit: FiniteFloat
    priorCashToProfit: FiniteFloat
    spendGrowth: FiniteFloat | None = None
    cashBurden: FiniteFloat | None = None
    priorCashBurden: FiniteFloat | None = None
    remainingCash: FiniteFloat | None = None
    priorRemainingCash: FiniteFloat | None = None
    url: str | None


def _pct(current, prior):
    return round((current / prior - 1) * 100, 4)


def quarter(symbol, facts):
    source = ISSUERS["XNAS:" + symbol]
    wanted = (*FIELDS, SPEND) if symbol == "MSFT" else FIELDS
    selected = [f for f in facts if f.source == source and f.label in wanted and f.unit == "USD"
                and "单季" in f.basis and "非 GAAP" not in f.basis]
    dates = sorted({f.date for f in selected}, reverse=True)
    if len(dates) != 2 or not 350 <= (dates[0] - dates[1]).days <= 380:
        return None
    first = selected[0]
    if (not first.filed or not 0 <= (first.filed - dates[0]).days <= 80
            or any((f.basis, f.url, f.filed) != (first.basis, first.url, first.filed) for f in selected)):
        return None
    ordered = []
    quarters = []
    for day in dates:
        period = [f for f in selected if f.date == day]
        values = {f.label: f for f in period}
        if (len(period) != len(wanted) or set(values) != set(wanted)
                or len({f.start for f in period}) != 1
                or any(f.start and not 77 <= (day - f.start).days + 1 <= 105 for f in period)
                or any(abs(f.value) > 1e15 or not float(f.value).is_integer() for f in period)
                or values["营业收入"].value <= 0 or values["净利润"].value <= 0):
            return None
        ordered.extend(values[k] for k in wanted)
        quarters.append({k: f.value for k, f in values.items()})
    current, prior = quarters
    cash, old_cash = current["经营现金流"], prior["经营现金流"]
    sales = _pct(current["营业收入"], prior["营业收入"])
    coverage, previous = cash / current["净利润"], old_cash / prior["净利润"]
    row = CycleRow(symbol=symbol, end=dates[0], prior=dates[1], filed=first.filed, revenueGrowth=sales,
                   cashToProfit=coverage, priorCashToProfit=previous, url=first.url)

    def add(label, unit, value):
        ordered.append(PublicFact(label=symbol + " · " + label, value=round(value, 4), unit=unit,
                                  start=dates[1], date=dates[0], filed=first.filed,
                                  url=first.url, source=source, basis=BASIS))

    if symbol == "MSFT":
        spend, old_spend = current[SPEND], prior[SPEND]
        if min(cash, old_cash, old_spend) <= 0 or spend < 0:
            return None
        row.spendGrowth = _pct(spend, old_spend)
        row.cashBurden, row.priorCashBurden = spend / cash * 100, old_spend / old_cash * 100
        row.remainingCash, row.priorRemainingCash = cash - spend, old_cash - old_spend
        add("购置支出同比", "%", row.spendGrowth)
        add("购置支出占经营现金流比重变化", "个百分点", row.cashBurden - row.priorCashBurden)
        add("经营现金流扣除购置支出后同比增减", "USD", row.remainingCash - row.priorRemainingCash)
    else:
        add("营业收入同比", "%", sales)
        add("经营现金流与净利润之比", "倍", coverage)
        add("经营现金流与净利润之比同比变化", "倍", coverage - previous)
    return row, ordered


def assemble(issuers):
    rows, facts = [], []
    for symbol in SYMBOLS:
        group = quarter(symbol, issuers.get(symbol, []))
        if not group:
            return [], []
        row, fields = group
        rows.append(row)
        facts.extend(fields)
    # Do not join several earnings vintages into one apparent cycle.
    if (max(r.end for r in rows) - min(r.end for r in rows)).days > 75:
        return [], []
    return rows, facts


def validated_cycle(facts, known_fact):
    if len(facts) != 29:
        return []
    issuers = {}
    for symbol in SYMBOLS:
        ticker = "XNAS:" + symbol
        group = [f for f in facts if f.source == ISSUERS[ticker] and f.basis != BASIS]
        if not all(known_fact("quality", ticker, f) for f in group):
            return []
        issuers[symbol] = group
    rows, rebuilt = assemble(issuers)
    return rows if rebuilt == facts else []
