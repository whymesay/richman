"""Exact-date decomposition of ten-year nominal and TIPS par yields."""

from datetime import date
from itertools import pairwise

from pydantic import BaseModel, FiniteFloat

from .research_public import PublicFact, RealYieldDay, tips_url, treasury_url
from .research_rates import TreasuryDay


SUBJECT = "十年期美债利率分解"
LABELS = ("10 年期名义收益率", "10 年期实际收益率", "10 年期通胀补偿代理")
SOURCES = ("treasury", "treasury_tips", "treasury_spread")
BASIS = ("名义平价收益率", "TIPS 实际平价收益率", "同日名义减实际，含风险与流动性溢价")


class RealRatePair(BaseModel):
    sessionDate: date
    nominalPct: FiniteFloat
    realPct: FiniteFloat
    compensationPct: FiniteFloat
    connected: bool


def _pair(day, nominal, real, connected):
    return RealRatePair(sessionDate=day, nominalPct=nominal, realPct=real,
                        compensationPct=round(nominal - real, 8), connected=connected)


def paired_history(rates: list[TreasuryDay], tips: list[RealYieldDay]) -> list[RealRatePair]:
    nominal = {row.sessionDate: row.tenYearPct for row in rates}
    real = {row.sessionDate: row.realPct for row in tips}
    if len(nominal) != len(rates) or len(real) != len(tips):
        return []
    rows = []
    previous = None
    for day in sorted(nominal.keys() | real.keys()):
        if day not in nominal or day not in real:
            previous = None
            continue
        connected = previous is not None and 1 <= (day - previous).days <= 5
        rows.append(_pair(day, nominal[day], real[day], connected))
        previous = day
    return rows


def _block(row: RealRatePair, base: RealRatePair | None = None, intervals=0) -> list[PublicFact]:
    def levels(day):
        return day.nominalPct, day.realPct, day.compensationPct
    end = row.sessionDate
    values = levels(row)
    if base:
        values = tuple(round((a - b) * 100, 6) for a, b in zip(values, levels(base)))
    return [PublicFact(
        label=label + ("变化" if base else ""), value=amount, date=end, start=base.sessionDate if base else None,
        source=source, unit="bp" if base else "%", url=url(end.year) if url else None,
        basis=f"近 {intervals} 个配对间隔 · {basis}" if base else basis,
    ) for label, amount, source, basis, url in zip(LABELS, values, SOURCES, BASIS, (treasury_url, tips_url, None))]


def real_rate_facts(rows: list[RealRatePair], latest: date | None) -> list[PublicFact]:
    if not rows or rows[-1].sessionDate != latest:
        return []
    facts = _block(rows[-1])
    for count in (5, 20):
        if len(rows) <= count or not all(row.connected for row in rows[-count:]):
            break
        base = rows[-count - 1]
        facts.extend(_block(base))
        facts.extend(_block(rows[-1], base, count))
    return facts


def validate_real_rates(facts: list[PublicFact]) -> bool:
    # Rebuild every computed value and validate both source attributions.
    if len(facts) not in (9, 15):
        return False
    rows = []
    for start in (0, 3, 9) if len(facts) == 15 else (0, 3):
        left, right = facts[start:start + 2]
        if not (-20 <= left.value <= 100 and -20 <= right.value <= 100):
            return False
        row = _pair(left.date, left.value, right.value, True)
        if _block(row) != facts[start:start + 3]:
            return False
        rows.append(row)
    if not all(a.sessionDate > b.sessionDate for a, b in pairwise(rows)):
        return False
    for i, base in enumerate(rows[1:], 1):
        count = 5 if i == 1 else 20
        if not count <= (rows[0].sessionDate - base.sessionDate).days <= count * 5:
            return False
        if _block(rows[0], base, count) != facts[6 * i:6 * i + 3]:
            return False
    return True


def real_rate_study(rates: list[TreasuryDay], tips: list[RealYieldDay]):
    matched = paired_history(rates, tips)
    latest = max((r.sessionDate for r in [*rates, *tips]), default=None)
    return matched, real_rate_facts(matched, latest)


def daily_projection(packet, rates, tips):
    """Keep the validated change rows but use consecutive observations for MCP history."""
    if (not rates or not tips or rates.historicalImport or rates.historicalExtract
            or tips.historicalImport or tips.historicalExtract):
        return None
    rows, expected = real_rate_study(rates.rates or [], tips.tips or [])
    if not expected or expected != packet.facts:
        return None
    # Never synthesize missing points by joining the two end dates of a calculation.
    facts = [f for f in expected if f.date == rows[-1].sessionDate]
    for i in range(1, min(len(rows), 10)):
        if not rows[-i].connected:
            break
        previous = rows[-1-i]
        if not (-20 <= previous.realPct <= 100 and -20 <= previous.nominalPct <= 100):
            break
        facts.extend(_block(previous))
        # Keep the initial evidence payload compact. Historical changes are available
        # locally for the selected measure and on demand through trajectory.
        for count in (5, 20):
            if len(rows) <= i + count or not all(r.connected for r in rows[-i-count:-i]):
                break
            base = rows[-i-count-1]
            if not (-20 <= base.realPct <= 100 and -20 <= base.nominalPct <= 100):
                break
            facts.extend(_block(previous, base, count))
    return packet.model_copy(update={"facts": facts})
