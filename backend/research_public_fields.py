"""Closed outbound vocabulary. Archive text, including restored caches, is untrusted."""

import re

from .research_capex import SUBJECT as CAPEX_SUBJECT, validated_cycle
from .research_cftc import CONTRACTS, adjacent_reports
from . import research_nvidia as nvidia
from .research_grid import SUBJECT as GRID_SUBJECT, valid_grid
from .research_funding import SUBJECT as FUNDING_SUBJECT, valid_funding
from .research_eps import SUBJECT as EPS_SUBJECT, valid_eps
from .research_profit import ISSUERS, SUBJECT, valid_bridge
from .research_public import valid_balance
from .research_policy_path import SUBJECT as PATH_SUBJECT, valid_policy_path
from .research_macro_brief import SUBJECT as MACRO_SUBJECT, valid_macro_brief
from .research_real_rates import SUBJECT as REAL_SUBJECT, validate_real_rates
from .research_etf import SUBJECT as ETF_SUBJECT, valid_etf
from .research_reserves import SUBJECT as RESERVE_SUBJECT, valid_reserves
from .research_tic import CATEGORIES
from .research_working_capital import SUBJECT as CAPITAL_SUBJECT, valid_working_capital


_SUBJECTS = {
    "curve": "美国国债", "policy": "美联储议息窗口", "inflation": "美国宏观",
    "flows": "美国跨境证券资金", "positions": "金融期货持仓",
    "positionRates": "美债收益率与期货净仓",
    "profitBridge": SUBJECT,
}
_CURVE = {
    **{f"美国{term}期国债收益率": ("%", "名义平价收益率") for term in ("3 个月", "2 年", "5 年", "10 年", "30 年")},
    "美债期限利差": ("bp", "10 年减 2 年"),
    "2 年期收益率变动": ("bp", "近 5 次完整观测间隔"),
    "10 年期收益率变动": ("bp", "近 5 次完整观测间隔"),
    "期限利差变动": ("bp", "10 年减 2 年，近 5 次完整观测间隔"),
}
_CFTC = {
    "未平仓量": ("张", "全部参与者"),
    **{f"{group}{field}": (unit, basis) for group in ("资管机构", "杠杆资金")
       for field, unit, basis in (("净持仓", "张", "多头减空头"), ("净持仓占比", "%", "净仓除以未平仓量"),
                                  ("净持仓变化", "张", "相对上期"))},
}
_TIC = {
    "境外净买入": "当月交易额，负值为净卖出", "持仓余额": "月末存量",
    "估值变化": "当月估值变动，非交易", "近三月境外净买入": "三个连续自然月净买入合计",
}
_STATEMENTS = {
    "XNAS:AAPL": ("apple_ir", {f"苹果公告 · {horizon} · 未审计"
                               for horizon in ("单季", "财年累计 6 个月", "财年累计 9 个月", "全年")}),
    "XNAS:MU": ("micron_ir", {"美光公告 · 单季 · 未审计", "美光公告 · 单季 · 非 GAAP · 净资本开支"}),
    "XNAS:NVDA": ("nvidia_ir", {nvidia.GAAP, nvidia.NON_GAAP}),
    "XNAS:MSFT": ("microsoft_ir", {"微软公告 · 单季 · 未审计"}),
}
_SEC = {f"{form} · {horizon}" for form in ("10-Q", "10-Q/A")
        for horizon in ("单季", "财年累计 6 个月", "财年累计 9 个月")} | {"10-K · 全年", "10-K/A · 全年"}
_AMOUNTS = {"营业收入", "毛利润", "营业利润", "净利润", "经营现金流", "购置固定资产支出",
            "自由现金流（经营现金流减购置固定资产支出）"}

_PAIRED = {
    "10 年期收益率变化": ("treasury", "bp", "CFTC 持仓截面间名义平价收益率变化"),
    **{label: ("cftc:043602", "个百分点" if "占比" in label else "张",
               "美国 10 年期国债期货 · TFF 仅期货 · 净仓占比按各期未平仓量计算")
       for label in ("未平仓量变化", "资管机构净持仓变化", "资管机构净持仓占比变化",
                     "杠杆资金净持仓变化", "杠杆资金净持仓占比变化")},
}


def _known_fact(focus, subject, fact):
    label, source, unit, basis = fact.label, fact.source, fact.unit, fact.basis
    if focus == "curve":
        return source == "treasury" and _CURVE.get(label) == (unit, basis)
    if focus == "policy":
        if source == "federal_reserve":
            return (basis == "FOMC 声明 · 委员会决定" and not fact.start and not fact.filed and
                    (label, unit) in {("联邦基金目标区间下限", "%"), ("联邦基金目标区间上限", "%"),
                                      ("联邦基金目标区间调整幅度", "bp")})
        return (source == "treasury_fomc" and unit == "bp"
                and label in ("2 年期收益率变化", "10 年期收益率变化", "10 年减 2 年利差变化")
                and basis in {f"FOMC 声明{term}相对声明日前一观测，含其他事件影响" for term in ("当日", "之后第 5 次完整观测")})
    if focus == "inflation":
        if basis != "季调 · 观测月，非首发口径":
            return False
        windows = ("环比", "近三个月", "同比")
        if source == "fred:CPIAUCSL":
            return ((label, unit) == ("美国 CPI（季调）", "指数点")
                    or unit == "%" and label in {f"美国 CPI {term}变化" for term in windows})
        return source == "fred:UNRATE" and ((label, unit) == ("美国失业率", "%")
                or unit == "个百分点" and label in {f"美国失业率{term}变化" for term in windows})
    if focus in ("flows", "positions"):
        name, _, metric = label.partition(" · ")
        if focus == "flows":
            return (source == "treasury_tic" and name in CATEGORIES.values() and unit == "百万美元"
                    and _TIC.get(metric) == basis)
        return (source.startswith("cftc:") and CONTRACTS.get(source[5:], (None, None))[1] == name
                and basis.startswith("TFF 仅期货 · ") and _CFTC.get(metric) == (unit, basis.removeprefix("TFF 仅期货 · ")))
    if source == "sec_edgar":
        if basis not in _SEC:
            return False
    else:
        issuer, periods = _STATEMENTS.get(subject, (None, set()))
        if source != issuer or basis not in periods:
            return False
    if source == "nvidia_ir":
        if basis == nvidia.NON_GAAP:
            return unit == "USD" and label == nvidia.FREE
        if label in (nvidia.PRINCIPAL, nvidia.PURCHASES):
            return unit == "USD"
        if label in ("购置固定资产支出", "自由现金流（经营现金流减购置固定资产支出）"):
            return False
    if "非 GAAP" in basis:
        return label == "公司调整后自由现金流" and unit == "USD"
    return (label in _AMOUNTS and unit == "USD") or (label in ("毛利率", "营业利润率", "净利率") and unit == "%")


def public_fields_only(focus, subject, facts) -> bool:
    if focus == "weekReview":
        from .research_weekly import SUBJECT, valid
        return subject == SUBJECT and valid(facts)
    if focus == "nuclearSupply":
        from .research_uprates import SUBJECT, valid
        return subject == SUBJECT and valid(facts)
    if focus == "chipDivergence":
        from .research_chip_signal import SUBJECT, valid
        return subject == SUBJECT and valid(facts)
    if focus == "positionTurn":
        from .research_position_turn import SUBJECT, valid
        return subject == SUBJECT and valid(facts)
    if focus == "ticDivergence":
        from .research_tic_divergence import SUBJECT, valid
        return subject == SUBJECT and valid(facts)
    if focus == "capitalRotation":
        from .research_rotation import SUBJECT, validated
        return subject == SUBJECT and validated(facts)
    if focus == "capexCycle":
        return subject == CAPEX_SUBJECT and bool(validated_cycle(facts, _known_fact))
    if focus == "funding":
        return subject == FUNDING_SUBJECT and valid_funding(facts)
    if focus == "gridDemand":
        from .research_grid_demand import SUBJECT, valid_demand
        return subject == SUBJECT and valid_demand(facts)
    if focus == "grid":
        return subject == GRID_SUBJECT and valid_grid(facts)
    if focus == "workingCapital":
        return subject == CAPITAL_SUBJECT and valid_working_capital(facts)
    if focus == "perShare":
        return subject == EPS_SUBJECT and valid_eps(facts)
    if focus == "etf":
        return subject == ETF_SUBJECT and valid_etf(facts)
    if focus == "reserves":
        return subject == RESERVE_SUBJECT and valid_reserves(facts)
    if focus == "macroBrief":
        return subject == MACRO_SUBJECT and valid_macro_brief(facts)
    if focus == "policyPath":
        return subject == PATH_SUBJECT and valid_policy_path(facts)
    if focus == "realRates":
        return subject == REAL_SUBJECT and validate_real_rates(facts)
    if focus == "balance":
        return bool(facts and ISSUERS.get(subject) == facts[0].source and valid_balance(facts))
    if focus in _SUBJECTS:
        if _SUBJECTS[focus] != subject:
            return False
    elif focus not in ("cash", "quality") or not re.fullmatch(r"[A-Z0-9]+:[A-Z0-9.\-]+", subject):
        return False
    elif len({fact.source for fact in facts}) != 1:
        return False
    if focus == "profitBridge":
        return valid_bridge(facts, _known_fact)
    if focus == "policy":
        moves = {f.filed for f in facts if f.source == "treasury_fomc" and f.filed == f.date}
        decisions = {}
        for fact in facts:
            if fact.source == "federal_reserve":
                decisions.setdefault(fact.date, {})[fact.label] = fact.value
        for day, terms in decisions.items():
            if day not in moves or set(terms) != {"联邦基金目标区间下限", "联邦基金目标区间上限", "联邦基金目标区间调整幅度"}:
                return False
            if terms["联邦基金目标区间上限"] - terms["联邦基金目标区间下限"] != .25:
                return False
    if focus == "positionRates":
        windows = {}
        for fact in facts:
            if (not fact.start or not adjacent_reports(fact.start, fact.date) or fact.filed is not None
                    or _PAIRED.get(fact.label) != (fact.source, fact.unit, fact.basis)):
                return False
            windows.setdefault((fact.start, fact.date), set()).add(fact.label)
        periods = sorted(windows)
        return (1 <= len(windows) <= 3 and all(labels == _PAIRED.keys() for labels in windows.values())
                and all(a[1] == b[0] for a, b in zip(periods, periods[1:])))
    return all(_known_fact(focus, subject, fact) for fact in facts)
