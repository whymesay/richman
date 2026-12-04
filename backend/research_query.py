import re
from calendar import monthrange
from dataclasses import dataclass
from datetime import date, datetime
from math import isfinite
from statistics import fmean
from unicodedata import normalize

from .market import NEW_YORK
from .models import Instrument
from .research_analysis import BENCHMARK_ID, MACRO_NAMES, assets_for, key, news_available_at, relationships
from .research_metrics import analyze_portfolio, earnings_windows, event_study, summarize_predictions
from .research_models import CalculationTrace, EvidenceItem, ResearchReport, ToolFinding, WorkspacePlan
from .research_sources import GDELT_FILINGS_SOURCE, FundamentalFact
from .research_store import ResearchStore


_COUNT = r"(\d+|[一二三四五六七八九]?十[一二三四五六七八九]?|[零一二两三四五六七八九])"
_DIGITS = {digit: number for number, digit in enumerate("零一二三四五六七八九")} | {"两": 2}
_HORIZON = re.compile(rf"{_COUNT}\s*(?:个\s*)?交易日")
_LOOKBACK = re.compile(rf"连续\s*{_COUNT}\s*(?:个\s*)?(?:交易日|日|天)")
_OCCURRENCES = re.compile(rf"(?:最近|近|过去|前)\s*{_COUNT}\s*次")
_ISO_RANGE = re.compile(
    r"(?<![0-9-])([0-9]{4}-[0-9]{2}(?:-[0-9]{2})?)\s*(?:至|到|to\b|[-–—~])\s*"
    r"([0-9]{4}-[0-9]{2}(?:-[0-9]{2})?)(?![0-9-])", re.I,
)
_MONTH_RANGE = re.compile(r"([0-9]{4})\s*年\s*([0-9]{1,2})\s*月?\s*(?:至|到|[-–—~])\s*([0-9]{1,2})\s*月")
_EARNINGS_TOPIC = re.compile(r"财报|业绩(?:公告|公布|发布|披露)|财务业绩|\bearnings\b", re.I)
_EARNINGS_RELEASE = re.compile(
    r"\b(?:reports?|announces?|releases?)\s+(?:its\s+)?(?:record\s+)?"
    r"(?:(?:financial\s+|quarterly\s+)?results|(?:first|second|third|fourth|fiscal)\b[^.!?]*\bresults)\b"
    r"|(?:发布|披露|公布)[^。！？]*(?:财报|财务业绩|季度业绩)|(?:季度|年度)?(?:财报|业绩)公告", re.I,
)
_EARNINGS_NOTICE = re.compile(r"将于|定于|预告|日程|\b(?:to|will)\s+(?:report|announce|release)\b", re.I)
_QUARTER_TOKEN = r"F?Q\s*[1-4]|(?:first|second|third|fourth)[ -]+quarter"
_QUARTER_FIRST = re.compile(
    rf"\b({_QUARTER_TOKEN})\s*(?:and\s+(?:(?:full\s+)?year\s+)?)?(?:of\s+)?"
    r"(?:[-–]\s*|(?:FY|fiscal(?: year)?)\s*)?([0-9]{4}|[0-9]{2})\b", re.I,
)
_YEAR_FIRST = re.compile(rf"\b(?:FY|fiscal(?: year)?)\s*([0-9]{{4}}|[0-9]{{2}})[ -]*({_QUARTER_TOKEN})\b", re.I)
_MACRO_TERMS = (("CPIAUCSL", ("cpi", "通胀")), ("UNRATE", ("失业率", "就业")),
                ("DGS10", ("十年期", "10 年期", "10年期")), ("DTWEXBGS", ("广义美元指数", "dtwexbgs")))


def _count(match: re.Match[str] | None, default: int, limit: int) -> int:
    if match is None:
        return default
    raw = match[1]
    if raw.isdecimal():
        value = int(raw)
    elif "十" in raw:
        tens, ones = raw.split("十")
        value = 10 * _DIGITS.get(tens, 1) + _DIGITS.get(ones, 0)
    else:
        value = _DIGITS[raw]
    return min(limit, max(1, value))


class InvalidWorkspaceDateRange(ValueError):
    pass


def _disclosure_dates(question: str) -> tuple[date | None, date | None]:
    try:
        if match := _ISO_RANGE.search(question):
            start_text, end_text = match.groups()
            end_is_month = len(end_text) == 7
            start = date.fromisoformat(start_text + "-01" if len(start_text) == 7 else start_text)
            end = date.fromisoformat(end_text + "-01" if end_is_month else end_text)
        elif match := _MONTH_RANGE.search(question):
            year, first, last = map(int, match.groups())
            start, end = date(year, first, 1), date(year, last, 1)
            end_is_month = True
        else:
            return None, None
    except ValueError as exc:
        raise InvalidWorkspaceDateRange from exc
    if end_is_month:
        end = end.replace(day=monthrange(end.year, end.month)[1])
    if start > end:
        raise InvalidWorkspaceDateRange
    return start, end


def plan_workspace(question: str, instruments: dict[str, Instrument]) -> WorkspacePlan:
    question = normalize("NFKC", question)
    assets = assets_for(question, {asset: instrument.name for asset, instrument in instruments.items()})
    earnings_topic = _EARNINGS_TOPIC.search(question)
    if earnings_topic and any(term in question for term in (
        "后", "历史表现", "回测", "股价", "涨跌", "收益", "走势",
    )):
        start, end = _disclosure_dates(question)
        return WorkspacePlan(kind="earnings_event_study", instruments=[asset for asset in assets
                             if instruments[asset].assetClass == "equity"][:3],
                             dataNeeds=["已归档的官方业绩公告", "完整的美股日线"],
                             horizon=_count(_HORIZON.search(question), 5, 60),
                             eventCount=_count(_OCCURRENCES.search(question), 4, 12), startDate=start, endDate=end)
    lower = question.lower()
    series = next((series for series, terms in _MACRO_TERMS if any(term in lower for term in terms)), None)
    if series and any(term in question for term in ("回测", "历史", "表现", "影响")):
        needs = (["公告前已归档的市场一致预期", "完整日线"] if any(term in question for term in ("超预期", "低于预期", "预期差"))
                 else ["已归档的宏观观测更新", "完整日线"])
        return WorkspacePlan(kind="macro_event_study", instruments=assets[:3], dataNeeds=needs,
                             horizon=_count(_HORIZON.search(question), 5, 60), series=series)
    lookback = _LOOKBACK.search(question)
    price_sequence = lookback is not None and any(term in question for term in ("同向", "涨", "跌", "收盘", "价格", "表现"))
    if not earnings_topic and ("回测" in question or "历史表现" in question or price_sequence):
        if lookback:
            question = question[:lookback.start()] + " " + question[lookback.end():]
        return WorkspacePlan(kind="price_replay", instruments=assets[:3], dataNeeds=["完整日线", "时点行情归档"],
                             horizon=_count(_HORIZON.search(question), 5, 60), lookback=_count(lookback, 3, 30))
    return WorkspacePlan(kind="evidence_review", instruments=assets, dataNeeds=["本地研究证据"])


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
        source = f"{GDELT_FILINGS_SOURCE if fact.via_gdelt else 'sec:'}{fact.cik}"
        identity = ("sec_fact", asset, fact.cik, fact.accession, fact.form, fact.field,
                    fact.start, fact.end, fact.filed, fact.unit, fact.value)
        evidence_id = key(*identity, source) if fact.via_gdelt else key(*identity)
        if evidence_id not in evidence:
            evidence[evidence_id] = EvidenceItem(
                id=evidence_id, kind="fundamental", title=f"{asset} · {fact.title}", source=source,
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


def _fiscal_quarter(text: str) -> tuple[int, int] | None:
    if match := _QUARTER_FIRST.search(text):
        quarter, year = match.groups()
    elif match := _YEAR_FIRST.search(text):
        year, quarter = match.groups()
    else:
        return None
    if quarter[-1].isdigit():
        number = int(quarter[-1])
    else:
        ordinal = re.split(r"[ -]", quarter.lower(), maxsplit=1)[0]
        number = ("first", "second", "third", "fourth").index(ordinal) + 1
    return int(year) + (2000 if len(year) == 2 else 0), number


@dataclass
class _EarningsRelease:
    item: EvidenceItem
    published: datetime
    day: date
    report_day: date
    quarter: tuple[int, int] | None
    filing: bool


def _first_earnings_releases(releases: list[_EarningsRelease]) -> list[_EarningsRelease]:
    releases.sort(key=lambda row: (row.published, row.filing, not (row.item.material and row.item.material.has_original_detail), row.item.id))
    firsts: list[_EarningsRelease] = []
    by_quarter: dict[tuple[int, int], _EarningsRelease] = {}
    by_date: dict[date, _EarningsRelease] = {}
    for release in releases:
        first = by_quarter.get(release.quarter) if release.quarter else None
        if first is None:
            same_day = by_date.get(release.report_day)
            if same_day is not None and (release.quarter is None or same_day.quarter is None):
                first = same_day
        if first is None and firsts:
            previous = firsts[-1]
            # shortcut: unlabeled 8-K pairs use a seven-day filing window, upgrade when the source provides their fiscal quarter.
            if ((release.filing or previous.filing) and (release.quarter is None or previous.quarter is None)
                    and (release.day - previous.day).days <= 7):
                first = previous
        if first is None:
            first = release
            firsts.append(first)
        if release.quarter is not None:
            first.quarter = release.quarter
            by_quarter[release.quarter] = first
        by_date.setdefault(release.report_day, first)
        by_date.setdefault(release.day, first)
    return firsts


def _earnings_findings(
    assets: list[str], store: ResearchStore, horizon: int, count: int, *,
    start: date | None, end: date | None, now: datetime,
) -> list[ToolFinding]:
    findings = []
    for asset in assets:
        snapshot = store.snapshot(asset)
        names = {asset: snapshot.instrument.name if snapshot else asset}
        releases = []
        for item in store.official_news(asset):
            released, material = news_available_at(item), item.material
            if released is None or released > now or (item.observedAt is not None and item.observedAt > now) or not item.url:
                continue
            if not item.instruments and not assets_for(item.title, names, include_sector_aliases=False):
                continue
            filing = material is not None and material.form == "8-K"
            if material and material.form:
                if not filing or not item.title.endswith("业绩公告"):
                    continue
            elif _EARNINGS_NOTICE.search(item.title) or not _EARNINGS_RELEASE.search(item.title):
                continue
            comparison = material.outlook.comparisonPeriod if material and material.outlook else None
            quarter = _fiscal_quarter(comparison or "") or _fiscal_quarter(item.title)
            day = released.astimezone(NEW_YORK).date()
            report_day = (material.reportDate if material else None) or day
            releases.append(_EarningsRelease(item, released, day, report_day, quarter, filing))
        selected = [row for row in _first_earnings_releases(releases)
                    if (start is None or start <= row.day) and (end is None or row.day <= end)][-count:]
        windows = earnings_windows(snapshot, ((row.item.id, row.published) for row in reversed(selected)), horizon, now=now)
        returns = [window.returnRatio for window in windows if window.returnRatio is not None]
        source = snapshot.marketMeta.source if snapshot else None
        source_note = f"日线来源 {source}。" if source and source != "demo" else "缺少可与公告匹配的实际日线归档。"
        text = (f"请求最近 {count} 次，归档找到 {len(windows)} 次，有效样本 {len(returns)} 个。"
                f"{horizon} 个交易日平均收益 {_percent(fmean(returns) if returns else None)}。"
                f"公告后的首个完整交易日为第 1 日，以其前一交易日收盘为基准，第 {horizon} 日收盘为终点。{source_note}")
        if len(windows) > len(returns):
            text += f"{len(windows) - len(returns)} 次缺少完整日线，未纳入平均收益。"
        findings.append(ToolFinding(title=f"{asset} · 财报事件研究", text=text, tool="earnings_event_study",
                                    sampleCount=len(returns), earningsWindows=windows,
                                    evidenceIds=[window.evidenceId for window in windows]))
    return findings


def research_tools(
    question: str, plan: WorkspacePlan, report: ResearchReport, store: ResearchStore, *, now: datetime,
) -> list[ToolFinding]:
    assets = plan.instruments
    if plan.kind == "earnings_event_study" and plan.horizon is not None and plan.eventCount is not None:
        return _earnings_findings(assets, store, plan.horizon, plan.eventCount, start=plan.startDate, end=plan.endDate, now=now)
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
    series, horizon = plan.series, plan.horizon
    lower = question.lower()
    if plan.kind == "macro_event_study" and series is not None and horizon is not None:
        if any(term in question for term in ("超预期", "低于预期", "预期差")):
            findings.append(ToolFinding(title=f"{MACRO_NAMES[series]} · 预期差样本", text="这项研究需要公布前已归档的市场一致预期。当前资料中没有这些样本。"))
        else:
            updates = store.macro_updates(series)
            for asset in assets:
                snapshot = store.snapshot(asset)
                if snapshot and snapshot.marketMeta.source != "demo":
                    result = event_study(snapshot, horizon, updates, macro=True)
                    findings.append(ToolFinding(title=f"{snapshot.instrument.symbol} · {MACRO_NAMES[series]} 观测更新",
                                                text=f"本地捕获的历史更新中有 {result.sampleCount} 个可验证样本，{horizon} 个交易日平均标的收益 {_percent(result.meanReturnRatio)}。",
                                                tool="macro_event_study", sampleCount=result.sampleCount,
                                                evidenceIds=[sample.evidenceId for sample in result.samples[:5]]))
    elif plan.kind == "price_replay" and horizon is not None and plan.lookback is not None:
        for asset in assets:
            snapshot = store.snapshot(asset)
            if snapshot:
                result = store.price_replay(snapshot, horizon, plan.lookback)
                breakdown = " ".join(f"{label} {stats.sampleCount} 个，命中率 {_percent(stats.hitRate)}，"
                                     f"平均方向收益 {_percent(stats.meanDirectionalReturnRatio)}。"
                                     for label, stats in (("时点归档", result.pointInTime), ("回溯", result.retrospective)))
                findings.append(ToolFinding(title=f"{snapshot.instrument.symbol} · 连续同向价格规则",
                                            text=f"{result.sampleCount} 个样本，持有 {horizon} 个交易日。{breakdown}来源 {result.source}。{result.limitations[0]}",
                                            tool="price_replay", sampleCount=result.sampleCount,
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
