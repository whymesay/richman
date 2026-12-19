"""Cross-market questions shared by the agent and the event dashboard.

Group related observations, never count reports as votes or infer causality from overlap.
Only the fixed research questions and eligible tool names can enter a model request.
"""
from dataclasses import dataclass

from pydantic import BaseModel


@dataclass(frozen=True)
class Route:
    key: str
    label: str
    question: str
    stages: tuple[str, ...]
    topics: tuple[str, ...]
    tests: tuple[str, ...]
    alternative: str


ROUTES = (
    Route("investment", "企业投入与回款", "客户增加投入，供应商能收到现金吗？",
          ("客户资本开支", "供应商收入", "应收与经营现金流"),
          ("capexCycle", "MU", "NVDA", "MSFT", "issuerRelease", "nvda"),
          ("MSFT.cash", "NVDA.cash", "MU.cash", "MU.conversion", "MU.balance", "NVDA.balance", "MSFT.balance"),
          "扩张可能来自其他业务。账期延长或付款时点变化会使收入与现金流脱节。"),
    Route("liquidity", "流动性与市场", "准备金变化传到融资成本和成长股了吗？",
          ("准备金与资金供给", "隔夜融资与实际利率", "行业相对表现"),
          ("rateTransmission", "weekReview", "reserves", "funding", "sofrTail", "chipDivergence"),
          ("funding", "reserves", "sofrBand", "realRates", "chipTape", "tff.13874A", "tff.043602"),
          "融资利差若未同向变化，行业走势可能更多反映业绩或仓位调整。"),
    Route("allocation", "资金与仓位", "股票资金变化有多广，期货仓位也在跟随吗？",
          ("跨境交易主体", "ETF 资产配置", "期货多空分解"),
          ("ticDivergence", "capitalRotation", "flows", "etf", "positions"),
          ("ticResidual", "flows", "etf", "positions", "tff.13874A"),
          "少数机构的调仓可能改变总额。套保、移仓也会改变净仓，不能折算成现金流。"),
    Route("prices", "通胀与就业", "物价方向改变，劳动力市场和债市怎么看？",
          ("季调物价动能", "就业对照", "实际利率与通胀补偿"),
          ("macroFirst", "inflation"), ("realRates", "funding", "curve", "tff.043602"),
          "单月物价波动可能短暂。债券利差包含风险和流动性溢价，不能直接当作通胀预期。"),
    Route("policy", "政策与利率", "政策变化影响了哪一段利率？",
          ("议息与政策基准", "隔夜和短端利率", "长期实际融资成本"),
          ("policySplit", "fedStatement", "curve", "realRates", "policyNotice", "fed"),
          ("funding", "realRates", "curve", "reserves", "tff.043602"),
          "期限溢价、通胀补偿和发行节奏都可能使长端与政策方向不同。"),
    Route("capacity", "产业供需", "短期生产变化有订单或交付数据印证吗？",
          ("供给与服务状态", "行业需求假设", "订单与财报验证"),
          ("cloud", "azure", "gridDemand", "grid", "gridAhead", "regional", "nuclearSupply", "eia"),
          ("MSFT.cash", "NVDA.cash", "MU.cash", "computeCash"),
          "天气、日历和服务中断均可改变短期读数，不能据此推断算力需求。"),
)


class StageRef(BaseModel):
    stage: int
    eventId: str
    ref: str


class ResearchPath(BaseModel):
    refs: list[StageRef]
    key: str
    label: str
    question: str
    stages: list[str]
    alternative: str
    events: list[str]
    sharedSources: int


def route_for(topic, symbols=()):
    if topic == "positions" and symbols and "SPY" not in symbols:
        return None
    return next((r for r in ROUTES if topic in r.topics), None)


def investigation(lead, catalog):
    route = route_for(lead.topic, lead.symbols)
    if not route or not (tests := [k for k in route.tests if k in catalog]):
        return None
    return {"question": route.question, "stages": route.stages, "alternative": route.alternative,
            "available": tests}


def paths(events, now):
    groups = {}
    for event in events:
        if event.closedAt or not event.openedAt <= now < event.validUntil or event.lead.observedAt > now:
            continue
        route = route_for(event.lead.topic, event.lead.symbols)
        key = route.key if route else event.id
        groups.setdefault(key, []).append(event)
    results = []
    for key, group in groups.items():
        lead = group[0].lead
        route = route_for(lead.topic, lead.symbols)
        if route:
            group.sort(key=lambda e: (route.topics.index(e.lead.topic), -e.openedAt.timestamp()))
        shared, seen = set(), set()
        for event in group:
            packet = event.lead.packet
            providers = {source_group(fact.source) for fact in packet.facts} if packet else set()
            if event.result and event.result.agent:
                providers.update(source_group(row.fact.source) for row in event.result.agent.evidence)
            shared.update(seen & providers)
            seen.update(providers)
        results.append(ResearchPath(key=key, refs=stage_refs(key, group, now) if route else [],
                                    label=route.label if route else lead.sourceName,
                                    question=route.question if route else lead.title,
                                    stages=list(route.stages) if route else lead.chain,
                                    alternative=route.alternative if route else lead.alternative,
                                    events=[e.id for e in group], sharedSources=len(shared)))
    return results


def source_group(source):
    """Roll multiple series published in the same release into one source for overlap warnings."""
    if source in {"SOX", "NDX", "SOX-NDX", "Yahoo Finance"}:
        return "market_indices"
    if source in {"treasury", "treasury_tips", "treasury_spread"}:
        return "treasury_rates"
    if source in {"fred:CPIAUCSL", "fred:UNRATE"}:
        return "fred_monthly"
    if source.startswith("fred:") or source == "h41_residual":
        return "fed_balance"
    if source in {"board:IORB", "nyfed:SOFR", "spread:SOFR-IORB"}:
        return "overnight_rates"
    return source


def stage(key, fact):
    """Map a measured input to one step. Unknowns and model scenarios stay unassigned."""
    src, label = fact.source, fact.label
    if key == "investment":
        if src == "microsoft_ir" and "购置" in label:
            return 0
        if src in {"micron_ir", "nvidia_ir"}:
            if label == "营业收入" or label.endswith(("营业收入同比", "营业收入环比")):
                return 1
            if label in ("经营现金流", "应收款项", "应收账款净额", "应收款项调整") or label.endswith(
                    ("应收款项环比", "经营现金流率减净利率", "经营现金流与净利润之比")):
                return 2
    if key == "liquidity":
        if src == "fred:WRBWFRBL":
            return 0
        if src in {"spread:SOFR-IORB", "treasury_tips"}:
            return 1
        if src in {"SOX-NDX", "Yahoo Finance"} and label == "半导体相对涨跌差":
            return 2
    if key == "allocation":
        if src == "treasury_tic" and label.startswith("美国股票 · "):
            return 0
        if src == "fed_z1_etf" and label in ("公司股票净取得", "其中美国国债净取得", "债务证券净取得"):
            return 1
        if src == "cftc:13874A" and label.endswith(("多头变化", "空头变化", "净持仓变化")):
            return 2
    if key == "prices":
        if src == "fred:CPIAUCSL":
            return 0
        if src == "fred:UNRATE":
            return 1
        if src in {"treasury_tips", "treasury_spread"}:
            return 2
    if key == "policy":
        if src == "board:IORB":
            return 0
        if src in {"nyfed:SOFR", "spread:SOFR-IORB"} or (src == "treasury" and "两年期" in label):
            return 1
        if src == "treasury_tips":
            return 2
    if key == "capacity":
        if src == "eia930:PJM" and "实测" in label:
            return 0
        # A proxy neither measures utilization nor establishes the source of customer orders.
    return None


def stage_refs(key, events, now):
    from .research_agent_models import SENSITIVITY_TOPICS

    rows = {}
    for event in events:
        packet = event.lead.packet
        if not packet or packet.demo:
            continue
        facts = [(f"E{i}", fact) for i, fact in enumerate(packet.facts, 1)]
        if event.result and event.result.agent and event.result.createdAt <= now:
            facts.extend((row.ref, row.fact) for row in event.result.agent.evidence
                         if row.topic not in SENSITIVITY_TOPICS)
        for ref, fact in facts:
            index = stage(key, fact)
            if index is None or fact.date > now.date() or (fact.filed and fact.filed > now.date()):
                continue
            # Keep the period, basis and source attached. A repeated figure isn't a second signal.
            metric = (index, fact.source, fact.label, fact.unit, fact.basis, fact.start, fact.date,
                      fact.value, fact.filed)
            if metric not in rows:
                rows[metric] = (fact.date, StageRef(stage=index, eventId=event.id, ref=ref))
    return [ref for _, ref in sorted(rows.values(), key=lambda r: r[0], reverse=True)]
