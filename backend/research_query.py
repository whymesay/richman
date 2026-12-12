import re
from calendar import monthrange
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from math import isfinite
from statistics import correlation, fmean
from unicodedata import normalize

from .market import NEW_YORK
from .models import Instrument
from .research_analysis import BENCHMARK_ID, COMPANY_ALIASES, MACRO_NAMES, assets_for, key, news_available_at
from .research_metrics import analyze_portfolio, earnings_windows, event_study, session_returns, summarize_predictions
from .research_models import (
    CalculationSample, CalculationTrace, CalculationWindow, EvidenceItem, ResearchReport, ToolFinding, WorkspacePlan,
)
from .research_numbers import numeric_claim
from .research_sources import GDELT_FILINGS_SOURCE, FundamentalFact
from .research_store import ResearchStore


_COUNT = r"(\d+|[一二三四五六七八九]?十[一二三四五六七八九]?|[零一二两三四五六七八九])"
_DIGITS = {digit: number for number, digit in enumerate("零一二三四五六七八九")} | {"两": 2}
_HORIZON = re.compile(rf"{_COUNT}\s*(?:个\s*)?交易日")
_LOOKBACK = re.compile(rf"连续\s*{_COUNT}\s*(?:个\s*)?(?:交易日|日|天)")
_OCCURRENCES = re.compile(rf"(?:最近|近|过去|前)\s*{_COUNT}\s*次")
_WINDOW_DAYS = re.compile(rf"{_COUNT}\s*(?:个\s*)?(?:自然日|天|日|(?:calendar\s+)?days?\b)", re.I)
_MONTH_WINDOW = re.compile(rf"(?:{_COUNT}|半)\s*(?:个\s*)?(?:月|(?:calendar\s+)?months?\b)", re.I)
_CORRELATION = re.compile(r"相关性|相关(?:系数|程度)|联动性|\bcorrelation\b", re.I)
_CRYPTO_PAIR = re.compile(r"(?<![a-z0-9])(?:crypto:)?([a-z0-9]+)\s*[/_-]?\s*(usd[a-z]*)(?![a-z0-9])", re.I)
_AFTER_TRIGGER = re.compile(rf"([^，。；？！,;?]+?)后(?=\s*(?:[，,]\s*)?(?:接下来\s*)?{_HORIZON.pattern})")
_MA_TRIGGER = re.compile(rf"(?:跌破|下穿|突破|上穿|站上|低于|高于)\s*{_COUNT}\s*(?:日|天)\s*(?:均线|移动平均线)")
_DEFAULT_REPLAY = re.compile(rf"回测\s*(?:{_HORIZON.pattern})?\s*[。？！.!?]*$")
_SEQUENCE = re.compile(rf"{_LOOKBACK.pattern}\s*(?:(?:收盘价?|价格)\s*)?同向(?:变动|涨跌|波动)?\s*(?=后|[，,。？?]|$)")
_DATE = r"[0-9]{4}(?:-[0-9]{1,2}-[0-9]{1,2}|\s*年\s*[0-9]{1,2}\s*月\s*[0-9]{1,2}\s*日)(?![0-9])"
_AS_OF = re.compile(rf"(?:截至|截止(?:到|至)?|\bas of\b)\s*:?\s*(?=[0-9]{{4}})({_DATE})?", re.I)
_PERIOD_RANGE = re.compile(rf"(?:会计|财务|报告)期间\s*:?\s*({_DATE})\s*(?:至|到|–|—|~)\s*({_DATE})")
_PERIOD_END = re.compile(rf"(?:会计|财务|财报|财季|财年|报告)期?末\s*:?\s*({_DATE})")
_FISCAL_LABEL = re.compile(r"\b(?:FY\s*[0-9]{2,4}|FQ\s*[1-4])\b|[0-9]{4}\s*年?\s*(?:财年|会计年度|第[一二三四1-4]季度)", re.I)
_MARGIN = re.compile(r"净利润?率|\bnet (?:profit )?margin\b", re.I)
_FINANCIAL = re.compile(r"基本面|财报|存货|库存|资本开支|收入|营收|净利润")
_CORRELATION_ALIGNMENT = "以相邻完整日线的收盘价计算各自日收益。美股采用交易所收盘，加密日线于次日 00:00 UTC 截止。按相同 sessionDate 取交集。"
_ISO_RANGE = re.compile(
    r"(?<![0-9-])([0-9]{4}-[0-9]{2}(?:-[0-9]{2})?)\s*(?:至|到|to\b|[-–—~])\s*"
    r"([0-9]{4}-[0-9]{2}(?:-[0-9]{2})?)(?![0-9-])", re.I,
)
_MONTH_RANGE = re.compile(r"([0-9]{4})\s*年\s*([0-9]{1,2})\s*月?\s*(?:至|到|[-–—~])\s*([0-9]{1,2})\s*月")
_EARNINGS_TOPIC = re.compile(r"财报|业绩(?:公告|公布|发布|披露)|财务业绩|\bearnings\b", re.I)
_EARNINGS_AFTER = re.compile(rf"(?:{_EARNINGS_TOPIC.pattern}|发布|披露|公布|公告)\s*后", re.I)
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
                ("T10Y2Y", ("t10y2y", "10y-2y", "10年减2年", "10 年减 2 年",
                           "10年期与2年期国债利差", "10 年期与 2 年期国债利差", "十年期与两年期国债利差")),
                ("DGS10", ("dgs10", "十年期", "10 年期", "10年期")), ("DGS2", ("dgs2", "两年期", "2 年期", "2年期")),
                ("DTWEXBGS", ("广义美元指数", "dtwexbgs")))


def _count(match: re.Match[str] | None, default: int) -> int:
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
    return value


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


def _workspace_dates(question: str) -> tuple[date | None, date | None, date | None]:
    def parsed(value: str | None) -> date:
        if value is None:
            raise ValueError
        return date(*map(int, re.findall(r"[0-9]+", value)))

    try:
        cutoff = _AS_OF.search(question)
        as_of = parsed(cutoff[1]) if cutoff else None
        if period := _PERIOD_RANGE.search(question):
            start, end = map(parsed, period.groups())
            if start > end:
                raise InvalidWorkspaceDateRange
            return as_of, start, end
        end = _PERIOD_END.search(question)
        return as_of, None, parsed(end[1]) if end else None
    except ValueError as exc:
        raise InvalidWorkspaceDateRange from exc


def _workspace_assets(question: str, instruments: dict[str, Instrument]) -> list[str]:
    # Resolve explicit pairs first so the BTC and ETH aliases cannot also add their USD markets.
    bases = {item.base for item in instruments.values() if item.assetClass == "crypto"}
    matches: set[str] = set()

    def take_pair(match: re.Match[str]) -> str:
        base, quote = match[1].upper(), match[2].upper()
        if base not in bases:
            return match[0]
        matches.add(f"CRYPTO:{base}-{quote}")
        return " "

    remaining = _CRYPTO_PAIR.sub(take_pair, question)
    matches.update(assets_for(remaining, {asset: item.name for asset, item in instruments.items()}))
    return [asset for asset in instruments if asset in matches]


def plan_workspace(question: str, instruments: dict[str, Instrument]) -> WorkspacePlan:
    question = normalize("NFKC", question)
    assets = _workspace_assets(question, instruments)
    as_of, period_start, period_end = _workspace_dates(question)
    horizon = _count(_HORIZON.search(question), 5)
    unsupported_horizon = None if 1 <= horizon <= 60 else "尚未支持此观察窗口，交易日窗口须在 1 至 60 日内。"
    earnings_topic = _EARNINGS_TOPIC.search(question)
    wants_margin = bool(_MARGIN.search(question))
    if earnings_topic and (
        any(term in question for term in ("回测", "股价"))
        or (not wants_margin and (_EARNINGS_AFTER.search(question)
                                  or any(term in question for term in ("历史表现", "涨跌", "收益", "走势"))))
    ):
        start, end = _disclosure_dates(question)
        count = _count(_OCCURRENCES.search(question), 4)
        reason = unsupported_horizon or (None if 1 <= count <= 12 else "尚未支持此样本数，每项财报研究须指定 1 至 12 次。")
        return WorkspacePlan(kind="earnings_event_study", instruments=[asset for asset in assets
                             if instruments[asset].assetClass == "equity"][:3], asOf=as_of,
                             dataNeeds=["已归档的官方业绩公告", "完整的美股日线"], horizon=horizon,
                             metric="event_returns", trigger="财报发布", unsupportedReason=reason,
                             eventCount=count, startDate=start, endDate=end)
    if _CORRELATION.search(question):
        window_question = _AS_OF.sub("", question)
        days = None if _MONTH_WINDOW.search(window_question) else _count(_WINDOW_DAYS.search(window_question), 30)
        compare_previous = any(term in question for term in ("变化", "对比", "相比"))
        reason = None
        metric = "pearson_daily_returns"
        if len(assets) != 2:
            reason = "请指定两项已注册的资产进行相关性计算。"
        elif days is None:
            reason = "尚未支持按月计算相关性，请指定 1 至 120 个自然日。"
        elif not 1 <= days <= 120 or _HORIZON.search(question) or re.search(r"\btrading days?\b", question, re.I):
            reason = "尚未支持此相关性窗口，请指定 1 至 120 个自然日。"
        elif re.search(r"spearman|kendall|斯皮尔曼|肯德尔|价格水平|盘中|分钟|小时", question, re.I):
            metric = None
            reason = "尚未支持所请求的相关性指标或频率。现支持日收益的皮尔逊相关系数。"
        elif as_of is not None and as_of.toordinal() < days * (2 if compare_previous else 1):
            raise InvalidWorkspaceDateRange
        return WorkspacePlan(kind="correlation", instruments=assets, asOf=as_of, dataNeeds=["两项资产的完整日线"],
                             metric=metric, windowDays=days, unsupportedReason=reason, comparePrevious=compare_previous)
    lower = question.lower()
    series = next((series for series, terms in _MACRO_TERMS if any(term in lower for term in terms)), None)
    if series and any(term in question for term in ("回测", "历史", "表现", "影响")):
        surprise = next((term for term in ("超预期", "低于预期", "预期差") if term in question), None)
        needs = "公告前已归档的市场一致预期" if surprise else "已归档的宏观观测更新"
        return WorkspacePlan(kind="macro_event_study", instruments=assets[:3], asOf=as_of, dataNeeds=[needs, "完整日线"],
                             horizon=horizon, series=series, metric="event_returns", trigger=surprise or "宏观观测更新",
                             unsupportedReason=unsupported_horizon or ("尚未支持预期差研究，缺少公告前归档的市场一致预期。" if surprise else None))
    lookback = _LOOKBACK.search(question)
    after = _AFTER_TRIGGER.search(question)
    technical = _MA_TRIGGER.search(question)
    if not earnings_topic and (technical or after or "回测" in question or "历史表现" in question or (lookback and "同向" in question)):
        if lookback:
            horizon = _count(_HORIZON.search(question[:lookback.start()] + " " + question[lookback.end():]), 5)
        sequence = _SEQUENCE.search(question)
        same_direction = sequence and (not after or after[1].strip().endswith(sequence[0].strip()))
        default_rule = False
        if not lookback and not after and len(assets) == 1:
            asset, = assets
            instrument = instruments[asset]
            bare = _AS_OF.sub("", question).strip(" ，,")
            replay = _DEFAULT_REPLAY.search(bare)
            aliases = (asset, instrument.name, instrument.symbol, instrument.base or "", *COMPANY_ALIASES.get(asset, ()))
            default_rule = bool(replay and bare[:replay.start()].strip(" $：:").casefold() in {name.casefold() for name in aliases if name})
        if technical or not (same_direction or default_rule):
            trigger = technical[0] if technical else (after[1].strip() if after else question)
            return WorkspacePlan(kind="price_replay", instruments=assets, asOf=as_of, horizon=horizon, metric="forward_returns",
                                 dataNeeds=["完整日线", "时点行情归档"], trigger=trigger,
                                 unsupportedReason="尚未支持该触发条件。现有价格回测支持连续同向变动规则。")
        days = _count(lookback, 3)
        reason = ("尚未支持此观察窗口或连续天数。观察窗口须在 1 至 60 个交易日内，连续天数须在 1 至 30 日内。"
                  if not (1 <= horizon <= 60 and 1 <= days <= 30) else None)
        return WorkspacePlan(kind="price_replay", instruments=assets[:3], asOf=as_of, dataNeeds=["完整日线", "时点行情归档"],
                             horizon=horizon, lookback=days, metric="directional_returns", trigger="连续同向", unsupportedReason=reason)
    financial = "net_margin" if wants_margin else "fundamentals" if _FINANCIAL.search(question) else None
    reason = None
    if financial and not period_end and _FISCAL_LABEL.search(question):
        reason = "尚未支持按财年或财季标签定位披露。请提供会计期末或会计期间的起止日期。"
    return WorkspacePlan(kind="evidence_review", instruments=assets, asOf=as_of, periodStart=period_start, periodEnd=period_end,
                         metric=financial, dataNeeds=["SEC 财务披露"] if financial else ["本地研究证据"], unsupportedReason=reason)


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
    asset: str, facts: list[FundamentalFact], now: datetime, *, as_of: date, include_margin: bool, include_facts: bool,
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

    if not facts:
        return [ToolFinding(title=f"{asset} · SEC 财务披露", text=f"截至 {as_of} 缺少可用披露。")], evidence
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
            claim = numeric_claim(asset, "net_margin", value, [evidence_id], start_date=income.start, end_date=income.end)
            findings.append(ToolFinding(title=title, text=f"{_fiscal_period(income)}，净利率 {value:.2f}%。",
                                        evidenceIds=[evidence_id], numericClaims=[claim]))
        else:
            findings.append(ToolFinding(title=title, text="缺少同一会计期间、同币种的净利润和正数营业收入。"))

    latest = {item.field: item for item in reversed(facts)} if include_facts else {}
    for fact in latest.values():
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
    start: date | None, end: date | None, now: datetime, before: datetime | None,
) -> list[ToolFinding]:
    findings = []
    for asset in assets:
        snapshot = store.snapshot(asset, before=before)
        names = {asset: snapshot.instrument.name if snapshot else asset}
        releases = []
        for item in store.official_news(asset):
            released, material = news_available_at(item), item.material
            if released is None or released > now or (item.observedAt is not None and item.observedAt > now) or not item.url:
                continue
            if before is not None and (released >= before or (item.observedAt is not None and item.observedAt >= before)):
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
        valid_windows = [window for window in windows if window.returnRatio is not None]
        mean = fmean(window.returnRatio for window in valid_windows) if valid_windows else None
        source = snapshot.marketMeta.source if snapshot else None
        source_note = f"日线来源 {source}。" if source and source != "demo" else "缺少可与公告匹配的实际日线归档。"
        text = (f"请求最近 {count} 次，归档找到 {len(windows)} 次，有效样本 {len(valid_windows)} 个。"
                f"{horizon} 个交易日平均收益 {_percent(mean)}。"
                f"公告后的首个完整交易日为第 1 日，以其前一交易日收盘为基准，第 {horizon} 日收盘为终点。{source_note}")
        if len(windows) > len(valid_windows):
            text += f"{len(windows) - len(valid_windows)} 次缺少完整日线，未纳入平均收益。"
        claims = [numeric_claim(asset, "mean_event_return", mean * 100, [row.evidenceId for row in valid_windows],
                                start_date=min(row.sessionDates[0] for row in valid_windows),
                                end_date=max(row.sessionDates[-1] for row in valid_windows))] if mean is not None else []
        findings.append(ToolFinding(title=f"{asset} · 财报事件研究", text=text, tool="earnings_event_study",
                                    sampleCount=len(valid_windows), earningsWindows=windows,
                                    evidenceIds=[window.evidenceId for window in windows], numericClaims=claims))
    return findings


def correlation_findings(
    plan: WorkspacePlan, store: ResearchStore, *, now: datetime, before: datetime | None,
) -> tuple[list[ToolFinding], list[EvidenceItem]]:
    left, right = plan.instruments
    days = plan.windowDays
    assert days is not None
    snapshots = {asset: snapshot for asset in plan.instruments if (snapshot := store.snapshot(asset, before=before))}
    sources = {asset: snapshot.marketMeta.source for asset, snapshot in snapshots.items()}
    comparable = len(sources) == 2 and len({source == "demo" for source in sources.values()}) == 1
    returns = [session_returns(snapshots[asset]) for asset in plan.instruments] if comparable else [{}, {}]
    left_returns, right_returns = returns
    common = left_returns.keys() & right_returns.keys()
    end = plan.asOf or max(common, default=now.astimezone(NEW_YORK).date())
    title = f"{left} / {right}"
    formula = "两项资产按会话日期匹配的收盘至收盘日收益的 Pearson 相关系数"
    evidence, descriptions, counts = [], [], []
    for offset in range(2 if plan.comparePrevious else 1):
        last = end - timedelta(days=offset * days)
        start = last - timedelta(days=days - 1)
        samples = [CalculationSample(sessionDate=day, leftReturn=left_returns[day], rightReturn=right_returns[day])
                   for day in sorted(day for day in common if start <= day <= last)]
        count = len(samples)
        counts.append(count)
        value = None
        if count >= 5:
            xs, ys = [row.leftReturn for row in samples], [row.rightReturn for row in samples]
            if len(set(xs)) > 1 and len(set(ys)) > 1:
                value = correlation(xs, ys)
        window = CalculationWindow(startDate=start, endDate=last, sampleCount=count, sources=sources,
                                   firstSampleDate=samples[0].sessionDate if samples else None,
                                   lastSampleDate=samples[-1].sessionDate if samples else None,
                                   alignment=_CORRELATION_ALIGNMENT, pairedReturns=samples)
        result = (f"相关系数 {value:.2f}" if value is not None else
                  "日收益样本不足或缺少有效变化" if comparable else "缺少同为样例或同为实际的两项行情")
        description = f'{start} 至 {last}，{count} 个共同日期，{result}。'
        descriptions.append(description)
        evidence.append(EvidenceItem(
            id=key('daily_return_correlation:v2', *plan.instruments, start, last, *(s.snapshotId for s in snapshots.values())),
            kind="calculation", title=f"{title} · 日收益相关性", source="calculation", observedAt=now,
            eventDate=last, instruments=plan.instruments, value=value, detail=description,
            calculation=CalculationTrace(formula=formula, inputEvidenceIds=[], window=window),
        ))
    return [ToolFinding(title=title, tool="correlation", text="".join(descriptions) + _CORRELATION_ALIGNMENT,
                        sampleCount=counts[0], evidenceIds=[item.id for item in evidence])], evidence


def research_tools(
    question: str, plan: WorkspacePlan, report: ResearchReport | None, store: ResearchStore, *,
    now: datetime, before: datetime | None,
) -> list[ToolFinding]:
    assets = plan.instruments
    if plan.kind == "earnings_event_study" and plan.horizon is not None and plan.eventCount is not None:
        return _earnings_findings(assets, store, plan.horizon, plan.eventCount, start=plan.startDate, end=plan.endDate,
                                  now=now, before=before)
    findings = []
    marks = report.marks if report else []
    by_id = {mark.id: mark for mark in marks}
    series, horizon = plan.series, plan.horizon
    if plan.kind == "macro_event_study" and series is not None and horizon is not None:
        updates = store.macro_updates(series, before=before)
        for asset in assets:
            snapshot = store.snapshot(asset, before=before)
            if snapshot and snapshot.marketMeta.source != "demo":
                result = event_study(snapshot, horizon, updates, macro=True)
                findings.append(ToolFinding(title=f"{snapshot.instrument.symbol} · {MACRO_NAMES[series]} 观测更新",
                                            text=f"本地捕获的历史更新中有 {result.sampleCount} 个可验证样本，{horizon} 个交易日平均标的收益 {_percent(result.meanReturnRatio)}。",
                                            tool="macro_event_study", sampleCount=result.sampleCount,
                                            evidenceIds=[sample.evidenceId for sample in result.samples[:5]]))
        return findings
    if plan.kind == "price_replay" and horizon is not None and plan.lookback is not None:
        for asset in assets:
            snapshot = store.snapshot(asset, before=before)
            if snapshot:
                result = store.price_replay(snapshot, horizon, plan.lookback, before=before)
                breakdown = " ".join(f"{label} {stats.sampleCount} 个，命中率 {_percent(stats.hitRate)}，"
                                     f"平均方向收益 {_percent(stats.meanDirectionalReturnRatio)}。"
                                     for label, stats in (("时点归档", result.pointInTime), ("回溯", result.retrospective)))
                findings.append(ToolFinding(title=f"{snapshot.instrument.symbol} · 连续同向价格规则",
                                            text=f"{result.sampleCount} 个样本，持有 {horizon} 个交易日。{breakdown}来源 {result.source}。{result.limitations[0]}",
                                            tool="price_replay", sampleCount=result.sampleCount,
                                            evidenceIds=[by_id[asset].evidenceId] if asset in by_id else []))
        return findings
    if plan.metric is not None:
        return findings
    if before is not None:
        if any(term in question for term in ("反证", "投资逻辑", "失效", "假设", "持仓", "组合", "预测验证", "预测表现")):
            findings.append(ToolFinding(title="历史时点资料", text="该时点的持仓、论点或预测统计需要可核验的历史归档。"))
    elif any(term in question for term in ("反证", "投资逻辑", "失效", "假设")):
        for thesis in store.theses():
            if thesis.title not in question and assets and not set(assets).intersection(thesis.instruments):
                continue
            opposition = [item for item in thesis.evidence if item.stance == "oppose"]
            conditions = list(dict.fromkeys(item for hypothesis in thesis.hypotheses for item in hypothesis.invalidation))
            findings.append(ToolFinding(title=f"{thesis.title} · 反证与失效条件",
                                        text=f"已记录 {len(opposition)} 条反证。" + ("失效条件包括" + "、".join(conditions[:4]) + "。" if conditions else "尚无已登记的失效条件。"),
                                        evidenceIds=[item.evidenceId for item in opposition[:8]]))
    if before is None and "预测" in question and any(term in question for term in ("验证", "表现", "命中", "准确", "校准")):
        predictions, evaluations = store.predictions()
        for demo in (False, True):
            relevant = [item for item in predictions if (item.source == "demo") == demo and (not assets or item.instrumentId in assets)]
            if relevant:
                stats = summarize_predictions(relevant, evaluations)
                findings.append(ToolFinding(title="样例预测记录" if demo else "实际行情预测记录",
                                            text=f"{stats.sampleCount} 条预测，已验证 {stats.evaluatedCount} 条，方向命中率 {_percent(stats.hitRate)}。"))
    lower = question.lower()
    if any(term in lower for term in ("polymarket", "预测市场", "隐含概率", "降息预期")):
        for mark in marks:
            if mark.category == "probability":
                findings.append(ToolFinding(title=mark.name, text=f"最新归档的隐含概率 {mark.value:.2f}%。{mark.liquidity or '盘口流动性未知'}。",
                                            evidenceIds=[mark.evidenceId]))
    if any(term in question for term in ("研究历史", "上次报告", "历次研判")):
        if before is None:
            findings.extend(ToolFinding(title=item.headline, text=f"{item.createdAt.isoformat()} · {item.period}", url=f"/history/{item.id}")
                            for item in store.history(5))
        elif report is not None:
            findings.append(ToolFinding(title=report.reading.headline, text=f"{report.createdAt.isoformat()} · {report.period}", url=f"/history/{report.id}"))
    if before is None and ("持仓" in question or "组合" in question):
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
