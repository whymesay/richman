"""Low-cost cross-frequency review. No data requests or access to personal reports."""

from datetime import date

from .research_fomc import PolicyDecision
from .research_public import FeedReads, PublicFact, cached_feed, decision_facts, decision_key
from .research_real_rates import real_rate_study, validate_real_rates


SUBJECT = "通胀、就业与利率"
_MONTHLY = (
    ("fred:CPIAUCSL", "美国 CPI（季调）", "指数点", 0),
    ("fred:CPIAUCSL", "美国 CPI 环比变化", "%", 1),
    ("fred:CPIAUCSL", "美国 CPI 近三个月变化", "%", 3),
    ("fred:UNRATE", "美国失业率", "%", 0),
    ("fred:UNRATE", "美国失业率环比变化", "个百分点", 1),
    ("fred:UNRATE", "美国失业率近三个月变化", "个百分点", 3),
)


def _month_block(facts: list[PublicFact]) -> list[PublicFact]:
    result = []
    for source, label, unit, lag in _MONTHLY:
        matches = [f for f in facts if f.source == source and f.label == label]
        if len(matches) != 1:
            return []
        fact = matches[0]
        if (fact.filed or fact.date.day != 1 or fact.unit != unit or fact.basis != "季调 · 观测月，非首发口径"
                or result and result[0].date != fact.date):
            return []
        if lag:
            if (not fact.start or fact.start.day != 1 or
                    12 * (fact.date.year - fact.start.year) + fact.date.month - fact.start.month != lag):
                return []
        elif fact.start:
            return []
        result.append(fact)
    return result


def _coherent(observation: date, yield_date: date) -> bool:
    # Observation months use the first day as an identifier. Only compare
    # a completed month to a later rate window, never reconstruct a release.
    return 1 <= 12 * (yield_date.year - observation.year) + yield_date.month - observation.month <= 2


def valid_macro_brief(facts: list[PublicFact]) -> bool:
    if (len(facts) not in (15, 18) or _month_block(facts[:6]) != facts[:6]
            or not validate_real_rates(facts[6:15]) or not _coherent(facts[0].date, facts[6].date)):
        return False
    if len(facts) == 15:
        return True
    day = facts[15].date
    if not 0 <= (facts[6].date - day).days <= 70:
        return False
    try:
        decision = PolicyDecision(dateOfStatement=day, lowerBp=round(facts[15].value * 100),
                                  upperBp=round(facts[16].value * 100), changeBp=facts[17].value)
        return decision_facts(decision) == facts[15:]
    except (ValueError, OverflowError):
        return False


def macro_brief(store, reads: FeedReads) -> tuple[list[PublicFact], list[str]]:
    """Use the common latest snapshot; never hunt backwards for a more convenient month."""
    fred, nominal, tips = (cached_feed(store, key, reads=reads) for key in ("fred", "treasury", "tips"))
    monthly = _month_block(fred.batch.facts) if fred.batch else []
    rates = nominal.batch.rates if nominal.batch else None
    real = tips.batch.tips if tips.batch else None
    _, paired = real_rate_study(rates or [], real or [])
    notes = []
    if not monthly:
        notes.append("请核对通胀与就业，需同一观测月和连续的环比、近三月变化。")
    if len(paired) < 9:
        notes.append("请核对名义与实际利率，需最新日期一致，并有五个连续配对间隔。")
    if notes:
        return [], notes
    day = paired[0].date
    if not _coherent(monthly[0].date, day):
        return [], ["利率观测月需晚于宏观观测月一至两个月。请核对数据的新旧程度。"]
    if any(feed.state != "ok" for feed in (fred, nominal, tips)):
        return [], ["通胀就业、名义利率或实际利率最近一次同步未完成，暂停跨来源研判。各主题仍可查阅已有归档。"]
    if (reads.now.date() - day).days > 5:
        notes.append("最近的配对利率已超过五天，仅供历史复核。")
    facts = monthly + paired[:9]
    calendar = cached_feed(store, "fomc", reads=reads)
    meetings = calendar.batch.meetings if calendar.batch else None
    if meetings and 0 <= (day - max(meetings)).days <= 70:
        stamp = max(meetings)
        decision = cached_feed(store, decision_key(stamp), reads=reads)
        if decision.batch and decision.batch.decision and decision.batch.decision.dateOfStatement == stamp:
            facts.extend(decision_facts(decision.batch.decision))
    if len(facts) == 15:
        notes.append("未找到适配本窗口的最近决议，可到议息窗口核对。本次不推断政策调整。")
    return facts, notes
