import re
from datetime import datetime
from math import isfinite

from .research_analysis import BENCHMARK_ID, MACRO_NAMES, key, relationships
from .research_metrics import analyze_portfolio, event_study, summarize_predictions
from .research_models import CalculationTrace, EvidenceItem, ResearchReport, ToolFinding
from .research_sources import FundamentalFact
from .research_store import ResearchStore


def _percent(value: float | None) -> str:
    return "暂无样本" if value is None else f"{value * 100:.2f}%"


def _net_margin(facts: list[FundamentalFact]) -> tuple[FundamentalFact, FundamentalFact, float] | None:
    revenues = {(fact.start, fact.end, fact.unit): fact for fact in facts
                if fact.field == "RevenueFromContractWithCustomerExcludingAssessedTax"}
    for income in facts:
        if income.field != "NetIncomeLoss" or income.start is None:
            continue
        revenue = revenues.get((income.start, income.end, income.unit))
        if revenue is not None:
            if revenue.value <= 0:
                return None
            value = income.value / revenue.value * 100
            return (income, revenue, value) if isfinite(value) else None
    return None


def _fiscal_period(fact: FundamentalFact) -> str:
    return f"{fact.start} 至 {fact.end}" if fact.start else f"截至 {fact.end}"


def sec_findings(
    asset: str, facts: list[FundamentalFact], now: datetime, *, include_margin: bool,
) -> tuple[list[ToolFinding], dict[str, EvidenceItem]]:
    evidence: dict[str, EvidenceItem] = {}

    def record_fact(fact: FundamentalFact) -> EvidenceItem:
        evidence_id = key("sec_fact", asset, fact.cik, fact.accession, fact.form, fact.field,
                          fact.start, fact.end, fact.filed, fact.unit, fact.value)
        if evidence_id not in evidence:
            evidence[evidence_id] = EvidenceItem(
                id=evidence_id, kind="fundamental", title=f"{asset} · {fact.title}", source=f"sec:{fact.cik}",
                observedAt=now, eventDate=fact.end, value=fact.value, unit=fact.unit, url=str(fact.url),
                instruments=[asset], nature="official", filing=fact,
            )
        return evidence[evidence_id]

    findings = []
    if include_margin:
        title = f"{asset} · 净利率"
        if result := _net_margin(facts):
            income, revenue, value = result
            inputs = [record_fact(income).id, record_fact(revenue).id]
            formula = "净利润 ÷ 营业收入 × 100"
            evidence_id = key("sec_net_margin", *inputs)
            evidence[evidence_id] = EvidenceItem(
                id=evidence_id, kind="calculation", title=title, source="calculation", value=value, unit="%",
                observedAt=now, eventDate=income.end, instruments=[asset], detail=f"会计期间 {_fiscal_period(income)}",
                calculation=CalculationTrace(formula=formula, inputEvidenceIds=inputs),
            )
            findings.append(ToolFinding(title=title, text=f"{_fiscal_period(income)}，净利率 {value:.2f}%。",
                                        evidenceIds=[evidence_id]))
        else:
            findings.append(ToolFinding(title=title, text="缺少同一会计期间、同币种的净利润和正数营业收入。"))

    for fact in {item.field: item for item in reversed(facts)}.values():
        item = record_fact(fact)
        value = f"{fact.value:,}".removesuffix(".0")
        findings.append(ToolFinding(title=item.title, text=f"{_fiscal_period(fact)}，{value} {fact.unit}，申报日 {fact.filed}。",
                                    evidenceIds=[item.id], url=item.url))
    return findings, evidence


def research_tools(
    question: str, assets: list[str], report: ResearchReport, store: ResearchStore, *, now: datetime,
) -> list[ToolFinding]:
    findings = []
    by_id = {mark.id: mark for mark in report.marks}
    if any(term in question for term in ("相关", "分化", "背离", "联动")):
        snapshots = store.snapshots(report.id)
        duration = re.search(r"(\d+)\s*天", question)
        days = min(120, max(7, int(duration.group(1)))) if duration else 30
        current, _ = relationships(snapshots, window_days=days)
        past, _ = relationships(snapshots, window_days=days, offset_days=days)
        older_pairs = {(relation.left, relation.right): relation for relation in past}
        for pair in current:
            if assets and not set(assets).intersection({pair.left, pair.right}):
                continue
            previous = older_pairs.get((pair.left, pair.right))
            text = f"本段 {pair.observations} 个共同日期，相关系数 {pair.correlation:.2f}。" if pair.correlation is not None else "缺少共同日期或有效变化样本。"
            if previous and previous.correlation is not None:
                text += f"前一个 {days} 个自然日窗口的相关系数为 {previous.correlation:.2f}，共同样本数 {previous.observations}。"
            findings.append(ToolFinding(title=f"{pair.left} / {pair.right}", text=text,
                                        evidenceIds=[by_id[asset].evidenceId for asset in (pair.left, pair.right) if asset in by_id]))
    if any(term in question for term in ("反证", "投资逻辑", "失效", "假设")):
        for thesis in store.theses():
            if thesis.title not in question and assets and not set(assets).intersection(thesis.instruments):
                continue
            opposition = [item for item in thesis.evidence if item.stance == "oppose"]
            conditions = list(dict.fromkeys(item for hypothesis in thesis.hypotheses for item in hypothesis.invalidation))
            findings.append(ToolFinding(title=f"{thesis.title} · 反证与失效条件",
                                        text=f"已记录 {len(opposition)} 条反证。" + ("失效条件包括" + "、".join(conditions[:4]) + "。" if conditions else "尚无已登记的失效条件。"),
                                        evidenceIds=[item.evidenceId for item in opposition[:8]]))
    macro_terms = (("CPIAUCSL", ("cpi", "通胀")), ("UNRATE", ("失业率", "就业")),
                   ("DGS10", ("十年期", "10 年期", "10年期")), ("DTWEXBGS", ("广义美元指数", "dtwexbgs")))
    lower = question.lower()
    series = next((key for key, terms in macro_terms if any(term in lower for term in terms)), None)
    duration = re.search(r"(\d+)\s*(?:个)?交易日", question)
    horizon = min(60, max(1, int(duration.group(1)))) if duration else 5
    if series and any(term in question for term in ("回测", "历史", "表现", "影响")):
        if any(term in question for term in ("超预期", "低于预期", "预期差")):
            findings.append(ToolFinding(title=f"{MACRO_NAMES[series]} · 预期差样本", text="这项研究需要公布前已归档的市场一致预期。当前资料中没有这些样本。"))
        else:
            updates = store.macro_updates(series)
            for asset in assets[:3]:
                snapshot = store.snapshot(asset)
                if snapshot and snapshot.marketMeta.source != "demo":
                    result = event_study(snapshot, horizon, updates, macro=True)
                    findings.append(ToolFinding(title=f"{snapshot.instrument.symbol} · {MACRO_NAMES[series]} 观测更新",
                                                text=f"本地捕获的历史更新中有 {result.sampleCount} 个可验证样本，{horizon} 个交易日平均标的收益 {_percent(result.meanReturnRatio)}。",
                                                evidenceIds=[sample.evidenceId for sample in result.samples[:5]]))
    elif "回测" in question or "历史表现" in question:
        for asset in assets[:3]:
            snapshot = store.snapshot(asset)
            if snapshot:
                result = store.price_replay(snapshot, horizon, 3)
                findings.append(ToolFinding(title=f"{snapshot.instrument.symbol} · 连续同向价格规则",
                                            text=f"{result.sampleCount} 个样本，{horizon} 个交易日方向命中率 {_percent(result.hitRate)}。来源 {result.source}。{result.limitations[0]}",
                                            evidenceIds=[by_id[asset].evidenceId] if asset in by_id else []))
    if "预测" in question and any(term in question for term in ("验证", "表现", "命中", "准确", "校准")):
        predictions, evaluations = store.predictions()
        for demo in (False, True):
            relevant = [item for item in predictions if (item.source == "demo") == demo and (not assets or item.instrumentId in assets)]
            if relevant:
                stats = summarize_predictions(relevant, evaluations)
                findings.append(ToolFinding(title="样例预测记录" if demo else "实际行情预测记录",
                                            text=f"{stats.sampleCount} 条预测，已验证 {stats.evaluatedCount} 条，方向命中率 {_percent(stats.hitRate)}。"))
    if any(term in lower for term in ("polymarket", "预测市场", "隐含概率", "降息预期")):
        for mark in report.marks:
            if mark.category == "probability":
                findings.append(ToolFinding(title=mark.name, text=f"最新归档的隐含概率 {mark.value:.2f}%。{mark.liquidity or '盘口流动性未知'}。",
                                            evidenceIds=[mark.evidenceId]))
    if any(term in question for term in ("研究历史", "上次报告", "历次研判")):
        findings.extend(ToolFinding(title=item.headline, text=f"{item.createdAt.isoformat()} · {item.period}", url=f"/history/{item.id}")
                        for item in store.history(5))
    if "持仓" in question or "组合" in question:
        positions = [item for item in store.positions() if not assets or item.instrumentId in assets]
        snapshots = {item.instrumentId: snapshot for item in positions if (snapshot := store.snapshot(item.instrumentId))}
        analysis = analyze_portfolio(positions, snapshots, store.snapshot(BENCHMARK_ID), now=now)
        findings.append(ToolFinding(title="持仓风险", text=f"{len(positions)} 条持仓记录，{analysis.missingPositionCount} 条缺少行情，"
                                    f"{analysis.demoPositionCount} 条使用样例，{analysis.leveragedPositionCount} 条设置了杠杆冲击乘数。"))
        for currency, bucket in analysis.byCurrency.items():
            sector = max(bucket.sectorExposures.items(), key=lambda item: item[1].weightRatio, default=None)
            text = f"市值 {bucket.marketValue:,.2f} {currency}。"
            if sector:
                text += f"最大行业敞口为 {sector[0]}，占 {_percent(sector[1].weightRatio)}。"
            if impact := bucket.scenarioImpacts.get("ratesUp"):
                text += f"预设利率上行情景估计组合变化 {_percent(impact.returnRatio)}。"
            findings.append(ToolFinding(title=f"{currency} · 估值与情景", text=text))
    return findings[:12]
