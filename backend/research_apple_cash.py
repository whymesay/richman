"""Local reconciliation of two consecutive Apple cumulative cash-flow statements."""

from datetime import date, timedelta
from typing import TYPE_CHECKING

from pydantic import BaseModel

from .research_apple import apple_url

if TYPE_CHECKING:
    from .research_public import PublicFact


class CashDelta(BaseModel):
    end: date
    previousEnd: date
    netIncome: int
    operatingCashYtd: int
    previousOperatingCashYtd: int
    capexYtd: int
    previousCapexYtd: int
    operatingCash: int
    capex: int
    freeCash: int


class AppleCash(BaseModel):
    quarter: int
    url: str
    previousUrl: str
    current: CashDelta
    comparator: CashDelta


_INCOME = ("营业收入", "毛利润", "营业利润", "净利润")
_CASH = ("经营现金流", "购置固定资产支出")
_HORIZONS = ("单季", "财年累计 6 个月", "财年累计 9 个月", "全年")


def _read(facts: list["PublicFact"], url: str, horizon: str, nominal: date, *, cash: bool):
    names = _INCOME + _CASH if cash else _INCOME
    rows = [f for f in facts if f.label in names and f.basis == f"苹果公告 · {horizon} · 未审计"]
    if (len(rows) != 2 * len(names)
            or any(f.source != "apple_ir" or f.url != url or f.unit != "USD" or f.start or f.filed
                   or abs(f.value) > 10**15 or f.value % 1_000_000 for f in rows)):
        return None
    days = sorted({f.date for f in rows}, reverse=True)
    if len(days) != 2 or not 350 <= (days[0] - days[1]).days <= 380 or abs(days[0] - nominal).days > 10:
        return None
    periods = []
    for day in days:
        amounts = {f.label: int(f.value) for f in rows if f.date == day}
        if (set(amounts) != set(names) or amounts["营业收入"] <= 0
                or (cash and amounts["购置固定资产支出"] < 0)):
            return None
        periods.append((day, amounts))
    return periods


def reconcile(current: list["PublicFact"], previous: list["PublicFact"], cutoff: date) -> AppleCash | None:
    if not current or not previous:
        return None
    end = max(f.date for f in current)
    if end > cutoff or not 2000 <= end.year <= 9998:
        return None
    for q, month, day in ((2, 3, 31), (3, 6, 30), (4, 9, 30)):
        nominal = date(end.year, month, day)
        if abs(end - nominal) <= timedelta(days=10):
            break
    else:
        return None
    earlier = date(nominal.year, month - 2, 1) - timedelta(days=1)
    url, old_url = apple_url(nominal), apple_url(earlier)
    single = _read(current, url, _HORIZONS[0], nominal, cash=False)
    later = _read(current, url, _HORIZONS[q - 1], nominal, cash=True)
    before = _read(previous, old_url, _HORIZONS[q - 2], earlier, cash=True)
    if not single or not later or not before or later[0][0] != end or before[0][0] != max(f.date for f in previous):
        return None
    deltas = []
    lengths = []
    for (quarter_end, quarter), (day, amounts), (start, base) in zip(single, later, before):
        length = (day - start).days
        if (day != quarter_end or not 84 <= length <= 98
                or any(amounts[k] - base[k] != quarter[k] for k in _INCOME)):
            return None
        lengths.append(length)
        cash, capex = (amounts[k] - base[k] for k in _CASH)
        if capex < 0:
            return None
        deltas.append(CashDelta(end=day, previousEnd=start, netIncome=quarter["净利润"],
                                operatingCashYtd=amounts[_CASH[0]], previousOperatingCashYtd=base[_CASH[0]],
                                capexYtd=amounts[_CASH[1]], previousCapexYtd=base[_CASH[1]],
                                operatingCash=cash, capex=capex, freeCash=cash - capex))
    if abs(lengths[0] - lengths[1]) > 7:
        return None
    return AppleCash(quarter=q, url=url, previousUrl=old_url, current=deltas[0], comparator=deltas[1])
