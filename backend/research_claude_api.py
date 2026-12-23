"""The browser selects a research question, never an executable, prompt, credential or URL."""

from datetime import UTC, date, datetime, timedelta
from os import getenv
from typing import Literal
from urllib.parse import urlsplit

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from pydantic import BaseModel, Field, PrivateAttr

from .models import UtcDatetime
from .research_api import Engine
from .research_cftc import FuturesSeries, PositionWindow, position_windows
from .research_fomc import MeetingWindow, meeting_windows
from .research_claude import remaining_model_calls
from .research_claude import (
    MAX_PACKET_BYTES, QUESTIONS, SYSTEM, ClaudeBudget, ClaudeConfig, ClaudeError, ClaudeResult, Focus, Packet,
    analyze, archived_record, budget, cached_result, focus_facts, gateway_reachable, load_record, retry_state,
)
from .research_models import Input, InstrumentId
from .research_policy_path import SUBJECT as PATH_SUBJECT, policy_path
from .research_macro_brief import SUBJECT as MACRO_SUBJECT, macro_brief
from .research_working_capital import SUBJECT as CAPITAL_SUBJECT, cached_coverage
from .research_eps import SUBJECT as EPS_SUBJECT, cached_eps
from .research_months import MonthlyLevel, verified_months
from .research_metering import data_meter_ok, model_meter_ok
from .research_limits import ArchiveLimits, InvalidLimits, LimitChange, LimitView, describe, read_limits, set_limits
from .research_apple_cash import AppleCash
from .research_profit import ISSUERS, SUBJECT, cached_bridges
from .research_rates import TreasuryDay
from .research_real_rates import SUBJECT as REAL_SUBJECT, RealRatePair, real_rate_study
from .research_public import (
    FeedBatch, FeedReads, FeedState, PublicSnapshot, PublicUsage, _month_request_limit, _request_limit,
    balance_facts, cached_feed, company_map, policy_facts,
    SourceOverview, SyncReceipt, decision_key, load_decisions, position_rate_facts, refresh_feed, refresh_version, source_overviews,
)
from .research_etf import SUBJECT as ETF_SUBJECT, EtfQuarter
from .research_reserves import SUBJECT as RESERVE_SUBJECT, ReserveWeek
from .research_public_packets import BUNDLES, TOPICS, Bundle, bundle_version, projection_version
from .research_quarters import (
    Issuer, QuarterSeries, RollingStatement, apple_history_cash, quarter_key, quarter_series, rolling_statement,
)
from .research_receipt import ResearchReceipt
from .research_review import RelatedReport, ResearchReview, compare, latest_reports, related_reports, retained_followup
from .research_tic import TicMonth
from .research_usage import UsageDetail, usage_detail
from .vendor_config import demo_data_enabled


def _no_store(response: Response):
    response.headers["Cache-Control"] = "no-store"


router = APIRouter(prefix="/api/v1/research/claude", tags=["Claude research"], dependencies=[Depends(_no_store)])


class ClaudeSelection(Input):
    focus: Focus = "curve"
    instrument: InstrumentId | None = None


class ClaudeSubmission(ClaudeSelection):
    packetId: str = Field(pattern="^[a-f0-9]{64}$")


class FeedRefresh(ClaudeSelection):
    refreshId: str | None = Field(default=None, pattern="^[a-f0-9]{64}$")


class DecisionRequest(Input):
    statementDate: date


Provider = Literal["etf", "h41", "treasury", "tips", "fred", "fomc", "sec", "microsoft_ir", "apple_ir", "micron_ir", "nvidia_ir", "cftc", "tic", "local"]


class SourceCard(SourceOverview):
    provider: Provider
    focus: Focus
    subject: str
    availability: Literal["ready", "cooldown", "quota", "disabled"]


class ResearchPreview(BaseModel):
    _reads: FeedReads = PrivateAttr()
    _blocked: bool = PrivateAttr()
    packet: Packet
    appleCash: AppleCash | None
    provider: Provider
    positionHistory: list[FuturesSeries] | None
    positionWindows: list[PositionWindow] | None
    monthlyHistory: list[MonthlyLevel] | None
    flowHistory: list[TicMonth] | None
    reserveHistory: list[ReserveWeek] | None
    etfHistory: list[EtfQuarter] | None
    rateHistory: list[TreasuryDay] | None
    realRateHistory: list[RealRatePair] | None
    meetingWindows: list[MeetingWindow] | None
    rateFetchedAt: UtcDatetime | None
    packetId: str
    prompt: str
    instructions: str
    question: str
    promptBytes: int
    companies: list[str]
    feedState: FeedState
    fetchedAt: UtcDatetime | None
    checkedAt: UtcDatetime | None
    previousSync: PublicSnapshot | None
    nextAttempt: UtcDatetime | None
    refreshable: bool
    refreshId: str | None
    eligible: bool
    notices: list[str]
    budget: ClaudeBudget
    publicUsage: PublicUsage
    cached: ClaudeResult | None
    related: list[RelatedReport] = Field(default_factory=list)


class ArchivedReading(BaseModel):
    radarEventId: str | None = None
    receipt: ResearchReceipt | None
    packet: Packet
    result: ClaudeResult


class ClaudeRecord(BaseModel):
    id: str
    subject: str
    focus: Focus
    createdAt: UtcDatetime
    model: str
    estimatedUsd: float | None


def _local_action(request: Request, *, authenticated_proxy: bool = False):
    # Custom header defeats cross-origin form submits. Vite changes Host on proxying.
    if request.headers.get("X-Richman-Action") != "research" or request.headers.get("Sec-Fetch-Site", "same-origin") != "same-origin":
        raise HTTPException(403, "research_local_only")
    allowed = {"127.0.0.1", "localhost", "::1"}
    if not request.client or request.url.hostname not in allowed:
        raise HTTPException(403, "research_local_only")
    if request.client.host not in allowed and not authenticated_proxy:
        raise HTTPException(403, "research_local_only")
    origin = request.headers.get("origin")
    if origin:
        try:
            parsed = urlsplit(origin)
            if parsed.scheme not in ("http", "https") or parsed.hostname not in allowed:
                raise HTTPException(403, "research_local_only")
            if str(parsed.port) not in {getenv("RICHMAN_PORT", "5173"), str(request.url.port)}:
                raise HTTPException(403, "research_local_only")
        except ValueError:
            raise HTTPException(403, "research_local_only") from None


RADAR_FOCUS = ("weekReview", "nuclearSupply", "chipDivergence", "grid", "gridDemand", "funding", "capexCycle", "capitalRotation", "positionTurn")


def _target(engine, choice: ClaudeSelection) -> tuple[str, str, list[str]]:
    if choice.focus in RADAR_FOCUS:
        raise HTTPException(422, "claude_radar_only")
    companies = company_map(engine.integrations.values)
    supported = sorted(key for key in companies if key in engine.instruments)
    for ticker in ISSUERS:
        if ticker in engine.instruments and ticker not in companies:
            supported.insert(0, ticker)
    if choice.focus in ("etf", "reserves", "macroBrief", "curve", "realRates", "inflation", "policy", "policyPath", "positions", "flows", "positionRates", "profitBridge", "perShare", "workingCapital"):
        if choice.instrument is not None:
            raise HTTPException(422, "claude_unexpected_instrument")
        if choice.focus == "etf":
            return "etf", ETF_SUBJECT, supported
        if choice.focus == "reserves":
            return "h41", RESERVE_SUBJECT, supported
        if choice.focus == "macroBrief":
            return "local", MACRO_SUBJECT, supported
        if choice.focus == "realRates":
            return "tips", REAL_SUBJECT, supported
        if choice.focus == "flows":
            return "tic", "美国跨境证券资金", supported
        if choice.focus == "workingCapital":
            return "local", CAPITAL_SUBJECT, supported
        if choice.focus == "perShare":
            return "local", EPS_SUBJECT, supported
        if choice.focus == "profitBridge":
            return "local", SUBJECT, supported
        if choice.focus == "positions":
            return "cftc", "金融期货持仓", supported
        if choice.focus == "positionRates":
            return "cftc", "美债收益率与期货净仓", supported
        if choice.focus == "curve":
            return "treasury", "美国国债", supported
        if choice.focus == "policyPath":
            return "local", PATH_SUBJECT, supported
        if choice.focus == "policy":
            return "fomc", "美联储议息窗口", supported
        return "fred", "美国宏观", supported
    if choice.focus == "balance":
        supported = [key for key in supported if key in ISSUERS]
        if choice.instrument not in supported:
            raise HTTPException(422, "claude_company_unavailable")
        return ISSUERS[choice.instrument], choice.instrument, supported
    if not choice.instrument or choice.instrument not in supported:
        raise HTTPException(422, "claude_company_unavailable")
    sec_contact = engine.integrations.values.get("RICHMAN_SEC_USER_AGENT", "").strip()
    if choice.instrument in ISSUERS and (choice.instrument not in companies or not sec_contact):
        return ISSUERS[choice.instrument], choice.instrument, supported
    return f"sec:{companies[choice.instrument]}", choice.instrument, supported


@router.get("/sources")
def sources(engine: Engine) -> list[SourceCard]:
    if demo_data_enabled():
        return []
    now = engine.now().astimezone(UTC)
    _, _, companies = _target(engine, ClaudeSelection())
    choices = [ClaudeSelection(focus=focus) for focus in ("curve", "realRates", "policy", "inflation", "reserves", "etf", "flows", "positions")]
    choices.extend(ClaudeSelection(focus="quality", instrument=c) for c in companies)
    choices.extend(ClaudeSelection(focus="balance", instrument=c) for c in companies if c in ISSUERS)
    targets = {}
    for choice in choices:
        key, subject, _ = _target(engine, choice)
        targets.setdefault(key, (choice.focus, subject))
    return list(_source_cards(engine, targets, now).values())


def _source_cards(engine, targets, now: datetime, batch: FeedBatch | None = None) -> dict[str, SourceCard]:
    store = engine.public_store
    if batch is None:
        with store.connect() as db:
            db.execute("BEGIN")
            return _source_cards(engine, targets, now, FeedBatch(store, db, now))
    views = source_overviews(store, list(targets), now, batch=batch)
    usage = batch.usage("treasury")
    contact = engine.integrations.values.get("RICHMAN_SEC_USER_AGENT", "").strip()
    result = {}
    for key, (focus, subject) in targets.items():
        row = views[key]
        availability = "ready"
        if (engine.store.read_only or store.read_only or key in ("fred", "h41") and "fred" not in engine.sources.macro_vendors
                or key.startswith("sec:") and (not contact or "sec_edgar" not in engine.sources.filing_vendors)):
            availability = "disabled"
        elif row.nextAttempt and row.nextAttempt > now:
            availability = "cooldown"
        elif usage.remaining < row.minRequests:
            availability = "quota"
        result[key] = SourceCard(**row.model_dump(), provider=key.split(":")[0], focus=focus, subject=subject,
                                 availability=availability)
    return result


class _ResearchReads(FeedBatch):
    """Reuse costs and feeds only within the same read transaction."""
    def __init__(self, store, db, now):
        super().__init__(store, db, now)
        self.limits = None


def _preview(engine, choice: ClaudeSelection, config: ClaudeConfig, *, related: bool = False) -> ResearchPreview:
    now = engine.now().astimezone(UTC)
    with engine.public_store.connect() as db:
        db.execute("BEGIN")
        view = _render_preview(engine, choice, config, _ResearchReads(engine.public_store, db, now))
        if (related and not view._blocked and not view.cached and not view.packet.demo
                and choice.focus in ("quality", "cash", "macroBrief", "inflation", "realRates", "policy")):
            view.related = related_reports(view.packet, latest_reports(db, now))
        return view


def _render_preview(engine, choice: ClaudeSelection, config: ClaudeConfig, batch: _ResearchReads) -> ResearchPreview:
    now = batch.now
    reads = FeedReads(now, batch)
    source_key, subject, companies = _target(engine, choice)
    demo = demo_data_enabled()
    usage = (PublicUsage(dailyLimit=0, requestsToday=0, sourceRequestsToday=0, bodyBytesToday=0)
             if demo else batch.usage(source_key))
    notices = []
    locked = demo or engine.store.read_only or engine.public_store.read_only
    refreshable = not locked
    apple_difference = None
    monthly_history = None
    flow_history = None
    reserve_history = None
    etf_history = None
    rate_history = None
    real_history = None
    meetings = None
    rate_fetched = None
    position_history = None
    paired = None
    next_attempt = None
    fetched = None
    checked = None
    previous = None
    state = "empty"
    facts = []
    if demo:
        notices.append("离线样例不会读取正式归档或调用模型。请在真实模式使用公开数据。")
    elif choice.focus == "policyPath":
        refreshable = False
        usage.minRequests = usage.maxRequests = 0
        facts, notes = policy_path(engine.public_store, reads)
        state = "ok" if facts else "empty"
        notices.append("只读归档。声明当日与随后五次观测分开计算，变化包括其他市场信息，无法单独识别政策影响。")
        notices.extend(notes)
    elif choice.focus == "macroBrief":
        refreshable = False
        usage.minRequests = usage.maxRequests = 0
        facts, notes = macro_brief(engine.public_store, reads)
        state = "ok" if facts else "empty"
        notices.append("只读公开归档。月度数据与日度市场观察分列，观测月不是发布日期。")
        notices.extend(notes)
    elif choice.focus == "workingCapital":
        refreshable = False
        usage.minRequests = usage.maxRequests = 0
        facts, missing, retained = cached_coverage(engine.public_store, reads)
        state = "ok" if facts else "empty"
        notices.append("只读已同步的发行人公告，各公司报告期和应收口径不同。此处不合计跨公司余额。")
        if missing:
            notices.append("缺少可核对的资产负债表，未纳入 " + "、".join(missing) + "。可到资产负债表页同步。")
        if retained:
            notices.append("同步未完成或报表日距今超过 120 天，沿用归档 " + "、".join(retained) + "。")
    elif source_key == "local":
        refreshable = False
        usage.minRequests = usage.maxRequests = 0
        if choice.focus == "perShare":
            facts, missing, retained = cached_eps(engine.public_store, reads)
            if missing:
                notices.append("仅使用含可核对股数及每股收益的发行人公告，可到资产负债表页同步。")
        else:
            targets = {key: _target(engine, ClaudeSelection(focus="quality", instrument=key))[0]
                       for key in ISSUERS if key in companies}
            facts, missing, retained = cached_bridges(engine.public_store, targets, now, reads=reads)
        state = "ok" if facts else "empty"
        notices.append("只读各公司已同步财报。按各自上年同期分解，报告期不同，金额不可相加。")
        if missing:
            notices.append("缺少可比单季，未纳入 " + "、".join(missing) + ("。" if choice.focus == "perShare" else "。可到盈利质量页同步。"))
        if retained:
            notices.append("同步未完成或财季末距今超过 120 天，沿用归档 " + "、".join(retained) + "。")
    else:
        feed = cached_feed(engine.public_store, source_key, reads=reads)
        fetched, next_attempt, state = feed.fetchedAt, feed.nextAttempt, feed.state
        checked = feed.checkedAt
        if feed.providerPaused:
            notices.append("提供方限流或暂时不可用，共用该服务的来源已暂停同步。仍可查看已保存的数据。")
        if source_key == "treasury" and feed.batch:
            rate_history = feed.batch.rates
        facts = focus_facts(choice.focus, feed.batch.facts) if feed.batch else []
        if choice.focus == "balance":
            facts = balance_facts(feed.batch) if feed.batch else []
            previous = feed.batch.previousBalance if feed.batch else None
            notices.append("仅比较同一份公告中列示的两个时点。两列间隔因财季而异，期末余额不代表期间现金流。")
            if feed.batch and not facts:
                notices.append("缓存缺少可核对的资产负债表。冷却结束后可重新同步发行人公告。")
        elif feed.batch and feed.batch.previous and choice.focus not in ("positionRates", "realRates"):
            before = feed.batch.previous
            prior = focus_facts(choice.focus, before.facts)
            if prior and prior != facts:
                previous = PublicSnapshot(fetchedAt=before.fetchedAt, facts=prior)
        if source_key == "tips":
            rates = cached_feed(engine.public_store, "treasury", reads=reads)
            history = rates.batch.rates if rates.batch and rates.fetchedAt else None
            rate_fetched = rates.fetchedAt if history else None
            tips = feed.batch.tips if feed.batch and fetched else None
            real_history, facts = real_rate_study(history or [], tips or [])
            notices.append("同日十年期名义平价收益率减 TIPS 实际平价收益率。利差含风险与流动性溢价，不能直接视为预期通胀。")
            if not history:
                notices.append("请先同步美债曲线。本页只同步财政部 TIPS 实际收益率。")
            elif not facts and tips:
                notices.append("两组最新日期未配对，暂停研判。下方仍可查看历史观测。")
            if history and rates.state != "ok":
                notices.append("名义收益率同步尚未成功，已使用归档的历史观测。")
            if facts and (now.date() - facts[0].date).days > 5:
                notices.append("最近配对日期距今已超过五天。")
        if source_key == "fomc":
            rates = cached_feed(engine.public_store, "treasury", reads=reads)
            days = feed.batch.meetings if feed.batch else None
            history = rates.batch.rates if rates.batch and rates.fetchedAt and rates.fetchedAt <= now else None
            rate_fetched = rates.fetchedAt if history else None
            notices.append("仅统计美联储日历中已列出声明原文的日期。同步日历只请求美联储，收益率复用本库美债曲线。")
            if not history:
                notices.append("请在美债收益率曲线页面同步历史观测。")
            elif days and fetched and fetched <= now:
                # Local context only. TIPS never changes the policy prompt, its
                # confirmation, or whether an existing paid result can be reused.
                tips = cached_feed(engine.public_store, "tips", reads=FeedReads(now, batch))
                points = tips.batch.tips if tips.batch and tips.fetchedAt else None
                real = {r.sessionDate: r.realPct for r in points or [] if r.sessionDate <= now.date()}
                if len(real) != len(points or []):
                    real.clear()
                if real and tips.state != "ok":
                    notices.append("实际利率同步未完成，声明窗口沿用先前归档的同日 TIPS 观测。")
                meetings = meeting_windows(days, history, real=real)
                load_decisions(engine.public_store, meetings, now, reads=reads,
                               allow_refresh=not locked and usage.remaining > 0)
                facts = policy_facts(meetings)
                if not meetings or days[-1] != meetings[0].statementDate:
                    notices.append("最近声明日尚无可用的完整配对，请核对美债数据日期。")
                if (now.date() - history[-1].sessionDate).days > 5 or rates.state != "ok":
                    notices.append("美债数据可能滞后，请核对最近一次采集。")
                if (now.date() - days[-1]).days > 70:
                    notices.append("最近收录的声明距今超过 70 天，日历可能未更新。")
        if source_key == "tic":
            flow_history = feed.batch.flows if feed.batch else None
            notices.append("美国财政部 TIC 表 1，按境外投资者视角统计。正值为净买入，负值为净卖出。月份以首日标识，发布时间滞后。")
            if facts and (now.date() - facts[0].date).days > 120:
                notices.append("最近一期观测月距今超过 120 天。")
        if source_key == "cftc":
            notices.append("CFTC 金融期货持仓报告。日期为持仓截面，公布有延迟。净仓为多头减空头，不代表资金净流入。")
            if facts and (now.date() - facts[0].date).days > 12:
                notices.append("持仓截面距今已超过 12 天，数据可能滞后。")
            if choice.focus == "positionRates":
                rates = cached_feed(engine.public_store, "treasury", reads=reads)
                history = rates.batch.rates if rates.batch and rates.fetchedAt and rates.fetchedAt <= now else None
                rate_fetched = rates.fetchedAt if history else None
                positions = feed.batch.positions if feed.batch and fetched and fetched <= now else None
                paired = position_windows(positions or [], history or [])
                facts = position_rate_facts(paired, max((f.date for f in facts), default=None))
                if not history:
                    notices.append("请先同步美债收益率曲线。这里同步只请求 CFTC。")
                elif rates.state != "ok":
                    notices.append("美债同步尚未成功，已使用归档的历史观测。")
                if not facts:
                    notices.append("最近一期没有完整的起止日配对，暂停研判，不用更早的窗口替代。")
            else:
                position_history = feed.batch.positions if feed.batch else None
        if source_key == "etf":
            etf_history = feed.batch.etf if feed.batch else None
            notices.append("季调年率，单位为十亿美元。净发行与金融资产净取得是同一总额。资产变化可含实物申赎，不能当作现金买盘。")
            if facts and facts[0].filed and (now.date() - facts[0].filed).days > 105:
                notices.append("上次发布距今已超过 105 天，请核对美联储最新版本。")
        if source_key == "h41":
            reserve_history = feed.batch.reserves if feed.batch else None
            if "fred" not in engine.sources.macro_vendors:
                notices.append("请在数据源设置中启用 FRED。")
                refreshable = False
            notices.append("美联储 H.4.1 周三余额，单位为百万美元。合并下载五条 FRED 序列，按最新版本回看，非历史首发口径。")
            if facts and (now.date() - facts[0].date).days > 10:
                notices.append("最新观测距今已超过十天，请核对数据日期。")
        if source_key == "fred":
            if feed.batch:
                monthly_history = verified_months(feed.batch.months, facts, now.date())
            if "fred" not in engine.sources.macro_vendors:
                notices.append("请在数据源设置中启用 FRED。")
                refreshable = False
            notices.append("观测日期为月份首日。按同一版本计算变动，环比缺月时不跨月补算。")
        if source_key.startswith("sec:"):
            if not engine.integrations.values.get("RICHMAN_SEC_USER_AGENT", "").strip():
                refreshable = False
                notices.append("请在系统设置填写 SEC 联系标识后再同步公司财报。")
            if "sec_edgar" not in engine.sources.filing_vendors:
                refreshable = False
            notices.append("只配对同一份 SEC 申报、同一期间和美元口径。现金流不以年初至今金额替代单季。")
        if source_key == "apple_ir" and choice.focus != "balance":
            notices.append("苹果合并财报按表头区分单季、财年累计和全年。仅标明期末日，模型输入中的现金流沿用公告期间。")
            if feed.batch:
                apple_difference = apple_history_cash(engine.public_store, feed.batch, now, batch=batch)
        if source_key == "microsoft_ir" and choice.focus != "balance":
            notices.append("微软投资者关系公告，按单季美元口径配对去年同期。固定资产支出按现金流出正值展示。")
        if source_key == "micron_ir" and choice.focus != "balance":
            notices.append("美光通过 GlobeNewswire 发布的单季报表。公司调整后自由现金流采用净资本开支，和下方扣除购置支出总额的结果分列。")
        if source_key == "nvidia_ir" and choice.focus != "balance":
            notices.append("英伟达财报按单季配对。公司口径自由现金流从经营现金流中扣除固定资产及无形资产购置支出和相关本金偿付。")
        if source_key.endswith("_ir") and facts and (now.date() - facts[0].date).days > 120:
            notices.append("最近可核实季度距今已超过 120 天，可能有新公告尚未收录。")
        if state == "refreshing":
            notices.append("正在同步，稍后可重读本地数据。")
        if state == "unavailable":
            notices.append("本次同步失败。保留上次成功的数据和时间。")
        if next_attempt and next_attempt > now:
            refreshable = False
    if not usage.ledgerValid:
        refreshable = False
        notices.append("公开请求计数异常，暂停同步。仍可查阅缓存，请检查公开归档。")
    elif not demo and source_key != "local" and not usage.remaining:
        refreshable = False
        if usage.monthlyLimit is not None and usage.requestsThisMonth >= usage.monthlyLimit:
            notices.append("本月公开数据请求额度已用完或关闭，仍可读取缓存。")
        elif usage.requestsToday >= usage.dailyLimit:
            notices.append("公开研判的每日数据请求额度已用完或关闭，仍可读取缓存。")
        else:
            notices.append("剩余请求已为正在同步的公告预留，完成后可重读本地数据。")
    elif not demo and usage.remaining < usage.minRequests:
        refreshable = False
        notices.append("剩余额度不足以完整获取目录和公告，已暂停同步，未发起请求。")
    elif not demo and usage.remaining < usage.maxRequests:
        notices.append("剩余额度只够尝试最新季度，无法回退到上一季。")
    if facts and source_key in ("treasury", "fred"):
        if (now - fetched > timedelta(days=3) if fetched else True):
            notices.append("上次采集已超过三天，仅适合历史分析。")
        if source_key == "treasury" and (now.date() - facts[0].date).days > 5:
            notices.append("最近完整收益率曲线已超过五天。")
    packet = Packet(subject=subject, focus=choice.focus, facts=facts, demo=demo)
    issue = packet.evidence_issue(now)
    if reads.refreshing:
        issue = "相关数据正在同步，暂不发起模型研判。请在同步结束后重读预览。"
    if issue and not demo:
        notices.append(issue)
    cache_key = config.cache_key(packet)
    size = len(packet.prompt().encode())
    if size > MAX_PACKET_BYTES:
        notices.append("数据超过本次输入上限，已暂停发送。")
    retry = ""
    db = batch.db
    if demo or (engine.public_store.read_only and not db.execute(
            "SELECT 1 FROM sqlite_master WHERE name='claude_research_call'").fetchone()):
        limits = ClaudeBudget(profile=config.profile, configured=False, enabled=False, installed=False,
                              model=config.model, callLimitUsd=0, dailyLimitUsd=0, reservedUsd=0, callsToday=0,
                              successesToday=0, failedToday=0, pendingToday=0, estimatedTodayUsd=0, unpricedToday=0)
        cached = None
    else:
        if batch.limits is None:
            batch.limits = budget(db, config, now)
            batch.limits.gatewayReachable = gateway_reachable(config)
        limits = batch.limits
        if not limits.ledgerValid:
            notices.append("模型费用记录异常，暂停新研判。已有研判仍可查看，请检查公开归档。")
        try:
            cached = cached_result(db, cache_key, packet)
            if not issue and limits.ledgerValid:
                retry, active, warning = retry_state(db, cache_key, now)
                if not cached and warning:
                    notices.append(warning)
                    if active:
                        issue = warning
        except ClaudeError:
            cached = None
            issue = "已有留档与本次证据无法核对，已暂停重复付费。请检查公开归档。"
            notices.append(issue)
    view = ResearchPreview(
        monthlyHistory=monthly_history, appleCash=apple_difference, etfHistory=etf_history, reserveHistory=reserve_history, flowHistory=flow_history, rateHistory=rate_history, realRateHistory=real_history, positionHistory=position_history, positionWindows=paired,
        meetingWindows=meetings, rateFetchedAt=rate_fetched,
        packet=packet, provider=source_key.split(":")[0],
        packetId=config.consent_id(cache_key, now, retry, revision=limits._revision),
        prompt=packet.prompt(), instructions=SYSTEM, question=QUESTIONS[choice.focus],
        promptBytes=size, companies=companies, feedState=state, fetchedAt=fetched, checkedAt=checked,
        previousSync=previous, nextAttempt=next_attempt,
        refreshId=refresh_version(source_key, now, reads.rows[source_key], revision=usage._revision,
                                  latest_only=usage.remaining < usage.maxRequests)
        if refreshable else None,
        refreshable=refreshable, notices=notices, budget=limits, publicUsage=usage, cached=cached,
        eligible=not (locked or issue) and (limits.ledgerValid or cached is not None) and size <= MAX_PACKET_BYTES,
    )
    # Keep only the dependency rows for the independent pre-charge check.
    reads.batch = None
    view._reads = reads
    view._blocked = bool(issue) or size > MAX_PACKET_BYTES
    return view


@router.get("/preview")
def preview(engine: Engine, focus: Focus = "curve", instrument: InstrumentId | None = None) -> ResearchPreview:
    choice = ClaudeSelection(focus=focus, instrument=instrument)
    return _preview(engine, choice, ClaudeConfig.from_settings(engine.integrations.values), related=True)


@router.post("/refresh", dependencies=[Depends(_local_action)])
def refresh(engine: Engine, choice: FeedRefresh) -> ResearchPreview:
    config = ClaudeConfig.from_settings(engine.integrations.values)
    view = _preview(engine, choice, config)
    if choice.refreshId is not None and choice.refreshId != view.refreshId:
        raise HTTPException(409, "claude_source_changed")
    if view.refreshable:
        source, _, _ = _target(engine, choice)
        usage = view.publicUsage
        receipt = refresh_feed(
            engine.public_store, source, engine.now().astimezone(UTC),
            engine.integrations.values.get("RICHMAN_SEC_USER_AGENT", "").strip(),
            version=view.refreshId, latest_only=usage.remaining < usage.maxRequests,
        )
        if choice.refreshId is not None and receipt is None:
            raise HTTPException(409, "claude_source_changed")
    return _preview(engine, choice, config)


class QuarterRequest(Input):
    instrument: Issuer
    period: date
    anchor: date


@router.get("/quarters")
def quarters(engine: Engine, instrument: Issuer) -> QuarterSeries:
    if demo_data_enabled() or instrument not in engine.instruments:
        raise HTTPException(404, "claude_company_unavailable")
    return quarter_series(engine.public_store, instrument, engine.now().astimezone(UTC), disabled=engine.store.read_only)


@router.post("/quarters", dependencies=[Depends(_local_action)])
def fill_quarter(engine: Engine, request: QuarterRequest) -> QuarterSeries:
    series = quarters(engine, request.instrument)
    if not series.anchor or series.anchor != request.anchor:
        raise HTTPException(409, "claude_quarter_changed")
    gap = next((row for row in series.gaps if row.period == request.period), None)
    if not gap:
        if request.period not in {row.period for row in series.rows}:
            raise HTTPException(422, "claude_invalid_quarter")
        return series
    if gap.status == "ready":
        key = quarter_key(ISSUERS[request.instrument], gap.period)
        refresh_feed(engine.public_store, key, engine.now().astimezone(UTC), anchor=request.anchor)
    current = quarters(engine, request.instrument)
    if current.anchor != request.anchor:
        raise HTTPException(409, "claude_quarter_changed")
    return current


@router.post("/decision", dependencies=[Depends(_local_action)])
def sync_decision(engine: Engine, request: DecisionRequest) -> ResearchPreview:
    config = ClaudeConfig.from_settings(engine.integrations.values)
    choice = ClaudeSelection(focus="policy")
    view = _preview(engine, choice, config)
    day = request.statementDate
    event = next((w for w in (view.meetingWindows or [])[:3] if w.statementDate == day), None)
    if event is None:
        raise HTTPException(409, "claude_statement_unavailable")
    if event.decisionRefreshable:
        refresh_feed(engine.public_store, decision_key(day), engine.now())
    return _preview(engine, choice, config)


@router.post("/analyze", dependencies=[Depends(_local_action)])
def run_analysis(engine: Engine, choice: ClaudeSubmission) -> ClaudeResult:
    config = ClaudeConfig.from_settings(engine.integrations.values)
    view = _preview(engine, choice, config)
    if view.packetId != choice.packetId:
        raise HTTPException(409, "claude_packet_changed")
    if not view.eligible:
        raise HTTPException(422, "claude_ineligible")
    try:
        return analyze(engine.public_store, config, view.packet, engine.now(), reads=view._reads, consent_id=choice.packetId)
    except ClaudeError as exc:
        code = str(exc)
        status = {"claude_archive_invalid": 409, "claude_packet_changed": 409, "claude_busy": 409, "claude_daily_limit": 429, "claude_monthly_limit": 429, "claude_call_limit": 429,
                  "claude_disabled": 503, "claude_login_required": 503, "claude_timeout": 504}.get(code, 502)
        raise HTTPException(status, code) from None


def _limits(engine, change: LimitChange | None = None) -> LimitView:
    if demo_data_enabled():
        raise HTTPException(403, "claude_limits_disabled")
    editable = not engine.store.read_only and not engine.public_store.read_only
    if change and not editable:
        raise HTTPException(403, "claude_limits_disabled")
    config = ClaudeConfig.from_settings(engine.integrations.values)
    server = ArchiveLimits(dailyRequests=_request_limit(), monthlyRequests=_month_request_limit(),
                           callMicros=config.per_call, dailyMicros=config.daily, monthlyMicros=config.monthly)
    try:
        with engine.public_store.connect() as db:
            db.execute("BEGIN IMMEDIATE" if change else "BEGIN")
            if change and not set_limits(db, change):
                raise HTTPException(409, "claude_limits_changed")
            return describe(read_limits(db), server, editable)
    except InvalidLimits:
        raise HTTPException(409, "claude_archive_invalid") from None


@router.get("/limits")
def limits(engine: Engine) -> LimitView:
    return _limits(engine)


@router.put("/limits", dependencies=[Depends(_local_action)])
def change_limits(engine: Engine, change: LimitChange) -> LimitView:
    return _limits(engine, change)


@router.get("/usage")
def usage(engine: Engine, month: str = Query(pattern=r"^[0-9]{4}-[0-9]{2}$")) -> UsageDetail:
    now = engine.now().astimezone(UTC)
    today = now.date()
    try:
        first = date.fromisoformat(month + "-01")
    except ValueError:
        raise HTTPException(422, "claude_invalid_month") from None
    if first > today:
        raise HTTPException(422, "claude_invalid_month")
    if demo_data_enabled():
        return UsageDetail(month=month, models=[], topics=[], sources=[])
    with engine.public_store.connect() as db:
        db.execute("BEGIN")
        if not data_meter_ok(db, first) or (db.execute(
                "SELECT 1 FROM sqlite_master WHERE name='claude_research_call'").fetchone()
                and not model_meter_ok(db, first)):
            raise HTTPException(409, "claude_archive_invalid")
        return usage_detail(db, first, now)


class BoardSource(SourceCard):
    topicIds: list[str]
    refreshId: str | None


class BoardPlan(BaseModel):
    sources: list[BoardSource]
    remainingRequests: int | None
    remainingCalls: int | None
    modelAvailable: bool = False
    callLimitUsd: float | None


class BoardTopic(BaseModel):
    id: str
    evidenceVersion: str | None
    packet: Packet
    appleCash: AppleCash | None
    state: Literal["missing", "blocked", "reusable", "changed", "same_data", "available"]
    reference: ClaudeRecord | None
    relatedClaims: int = 0
    rolling: RollingStatement | None = None
    feedState: FeedState
    promptBytes: int | None
    checkedAt: UtcDatetime | None


class ResearchBoard(BaseModel):
    asOf: UtcDatetime
    demo: bool
    consistent: bool
    topics: list[BoardTopic]
    plan: BoardPlan | None
    mcpChecks: dict[Bundle, str] = Field(default_factory=dict)


def _mcp_checks(views: dict[str, ResearchPreview]) -> dict[Bundle, str]:
    # MCP uses the fixed public IR feeds, never user-configured SEC mappings.
    # Only advertise a version if every topic is visible and eligible.
    versions = {topic: projection_version(view.prompt) for topic, view in views.items()
                if not view._blocked and not view.packet.demo and view.packet.facts
                and all(f.source != "sec_edgar" for f in view.packet.facts)}
    return {name: bundle_version(name, versions) for name, keys in BUNDLES.items()
            if versions.keys() >= set(keys)}


def _board_topic(topic_id: str, view: ResearchPreview, prior: tuple[Packet, ClaudeResult] | None) -> BoardTopic:
    packet = view.packet
    saved = prior[1] if prior else None
    if not packet.facts:
        state = "missing"
    elif view._blocked:
        state = "blocked"
    elif view.cached:
        state, saved = "reusable", view.cached
    elif prior:
        state = "same_data" if prior[0] == packet else "changed"
    else:
        state = "available"
    if state == "blocked":
        packet = packet.model_copy(update={"facts": []})
    reference = None
    if saved:
        reference = ClaudeRecord(id=saved.id, subject=packet.subject, focus=packet.focus,
                                 createdAt=saved.createdAt, model=saved.model, estimatedUsd=saved.estimatedUsd)
    # Local watch marks track evidence, including citation targets. Neither
    # a gateway switch nor a cache recheck should generate a change marker.
    version = projection_version(packet.model_dump_json()) if packet.facts else None
    return BoardTopic(id=topic_id, evidenceVersion=version, packet=packet,
                      appleCash=view.appleCash if state != "blocked" else None,
                      state=state, reference=reference, feedState=view.feedState,
                      promptBytes=view.promptBytes if packet.facts else None, checkedAt=view.checkedAt)


def _board_choices(engine):
    return {topic: ClaudeSelection(focus=focus, instrument=subject if subject in ISSUERS else None)
            for topic, (_, subject, focus) in TOPICS.items() if subject not in ISSUERS or subject in engine.instruments}


def _board_targets(engine, choices: dict[str, ClaudeSelection]):
    # Project only the sources the fixed board actually read. Do not expose
    # custom instruments, CIKs or keys from the user's general source catalog.
    targets = {}
    for choice in choices.values():
        if choice.focus in ("positionRates", "cash"):
            continue
        key, subject, _ = _target(engine, choice)
        if key != "local":
            targets.setdefault(key, (choice.focus, subject))
    return targets


class BoardRefresh(Input):
    provider: Provider
    refreshId: str = Field(pattern="^[a-f0-9]{64}$")


@router.post("/board/refresh", dependencies=[Depends(_local_action)])
def sync_board_source(engine: Engine, choice: BoardRefresh) -> SyncReceipt:
    """Exactly one built-in feed. No user-supplied identifiers, contact strings, URLs or model calls."""
    key = choice.provider
    now = engine.now().astimezone(UTC)
    if demo_data_enabled() or key in ("sec", "local"):
        raise HTTPException(403, "board_source_disabled")
    target = _board_targets(engine, _board_choices(engine)).get(key)
    if target and _source_cards(engine, {key: target}, now)[key].availability == "ready":
        receipt = refresh_feed(engine.public_store, key, now, version=choice.refreshId)
        if receipt is not None:
            return receipt
    raise HTTPException(409, "board_source_changed")


def _board_plan(engine, choices: dict[str, ClaudeSelection], views: dict[str, ResearchPreview],
                now: datetime, batch: _ResearchReads) -> BoardPlan:
    cards = _source_cards(engine, _board_targets(engine, choices), now, batch)
    sources = []
    for key, card in cards.items():
        used = [topic for topic, view in views.items() if key in view._reads.rows]
        if used:
            version = None
            if card.availability == "ready" and card.provider != "sec":
                version = refresh_version(key, now, batch.get(engine.public_store, key, now)[0],
                                          revision=views["curve"].publicUsage._revision)
            sources.append(BoardSource(**card.model_dump(), topicIds=used, refreshId=version))
    sample = views["curve"]
    limits, usage = sample.budget, sample.publicUsage
    available = per_call = None
    ready = (limits.enabled and limits.configured and limits.installed and limits.ledgerValid
             and limits.gatewayReachable is not False and
             not engine.store.read_only and not engine.public_store.read_only)
    if ready:
        per_call = limits.callLimitUsd
        if (room := remaining_model_calls(limits)) is not None:
            available = room
    return BoardPlan(sources=sources, remainingRequests=usage.remaining if usage.ledgerValid else None,
                     remainingCalls=available, modelAvailable=ready, callLimitUsd=per_call)


@router.get("/board")
def board(engine: Engine) -> ResearchBoard:
    """All built-in research views, without starting a download or a model process."""
    now = engine.now().astimezone(UTC)
    result = ResearchBoard(asOf=now, demo=demo_data_enabled(), consistent=True, topics=[], plan=None)
    if result.demo:
        return result
    config = ClaudeConfig.from_settings(engine.integrations.values)
    choices = _board_choices(engine)
    # Each preview uses the exact same selection, evidence and reuse rules as the desk.
    # A concurrent update may change several cards. Retry the local read once, never mix versions.
    with engine.public_store.connect() as db:
        for _ in range(2):
            version = db.execute("PRAGMA data_version").fetchone()
            db.execute("BEGIN")
            batch = _ResearchReads(engine.public_store, db, now)
            previous = {(p.focus, p.subject): (p, r) for p, r in latest_reports(db, now)}
            views = {topic: _render_preview(engine, choice, config, batch) for topic, choice in choices.items()}
            plan = _board_plan(engine, choices, views, now, batch)
            topics = [_board_topic(topic, view, previous.get((view.packet.focus, view.packet.subject)))
                      for topic, view in views.items()]
            for row in topics:
                if row.state in ("available", "changed"):
                    row.relatedClaims = sum(len(r.claims) for r in related_reports(row.packet, previous.values()))
                if row.packet.focus == "quality" and row.packet.subject in ISSUERS and row.packet.facts:
                    series = quarter_series(engine.public_store, row.packet.subject, now, batch=batch)
                    if series.rows and all(f.url == series.rows[0].url for f in row.packet.facts):
                        row.rolling = rolling_statement(series)
            db.commit()
            if db.execute("PRAGMA data_version").fetchone() == version:
                result.plan = plan
                result.topics = topics
                result.mcpChecks = _mcp_checks(views)
                return result
    result.consistent = False
    return result


@router.get("/review")
def review(engine: Engine, record_id: str | None = Query(None, alias="recordId", min_length=1, max_length=64)) -> list[ResearchReview]:
    """Only read public snapshots. Opening the list never refreshes data or runs the CLI."""
    now = engine.now().astimezone(UTC)
    if demo_data_enabled():
        if record_id is not None:
            raise HTTPException(404, "claude_record_not_found")
        return []
    config = ClaudeConfig.from_settings(engine.integrations.values)
    with engine.public_store.connect() as db:
        db.execute("BEGIN")
        if record_id is None:
            reports = latest_reports(db, now)
        else:
            archive = _read_archive(db, record_id)
            if archive.result.createdAt > now or archive.packet.evidence_issue(now):
                raise HTTPException(409, "claude_archive_invalid")
            reports = [(archive.packet, archive.result)]
        batch = _ResearchReads(engine.public_store, db, now)
        return _compare_reports(engine, reports, config, batch)


def _linked_event(db, record_id):
    if not db.execute("SELECT 1 FROM sqlite_master WHERE name='radar_event'").fetchone():
        return None
    row = db.execute("""SELECT id FROM radar_event WHERE call_id=? AND model_state IN ('cached','ready')
                        ORDER BY opened DESC,id DESC LIMIT 1""", (record_id,)).fetchone()
    if not row and db.execute("SELECT 1 FROM sqlite_master WHERE name='radar_agent_run'").fetchone():
        row = db.execute("SELECT event FROM radar_agent_run WHERE id=?", (record_id,)).fetchone()
    return row[0] if row else None


def _compare_reports(engine, reports, config, batch: _ResearchReads) -> list[ResearchReview]:
    now = batch.now
    result = []
    for packet, saved in reports:
        if packet.focus in RADAR_FOCUS:
            report = compare(packet, saved, None)
            report.radarEventId = _linked_event(batch.db, saved.id)
            result.append(report)
            continue
        company = packet.focus in ("quality", "cash", "balance")
        current = rates = months = tips = None
        try:
            choice = ClaudeSelection(focus=packet.focus, instrument=packet.subject if company else None)
            view = _render_preview(engine, choice, config, batch)
            if not view._reads.refreshing and not view.packet.evidence_issue(now):
                if packet.focus == "curve":
                    real = cached_feed(engine.public_store, "tips", reads=FeedReads(now, batch))
                    if real.batch and real.state == "ok" and real.fetchedAt and real.fetchedAt <= now:
                        tips = real.batch.tips
                current = view.packet.model_copy(update={"purpose": packet.purpose})
                rates, months = view.rateHistory, view.monthlyHistory
        except HTTPException as exc:
            if exc.detail != "claude_company_unavailable":
                raise
        report = compare(packet, saved, current, rates=rates, tips=tips, months=months)
        report.radarEventId = _linked_event(batch.db, saved.id)
        if (report.cashBaseline and not report.nextQuarter and current and packet.subject in ISSUERS
                and current.facts[0].source == ISSUERS[packet.subject]
                and (max(f.date for f in current.facts) - report.cashBaseline.quarter).days > 105):
            report.nextQuarter = retained_followup(batch.db, packet, report.cashBaseline, now)
        result.append(report)
    return result


@router.get("/history")
def history(engine: Engine, focus: Focus | None = None, instrument: InstrumentId | None = None,
            before: str | None = Query(None, max_length=64),
            limit: int = Query(30, ge=1, le=31)) -> list[ClaudeRecord]:
    """Stable cursor even when newer results arrive while browsing the local archive."""
    if demo_data_enabled():
        return []
    filters = ["state='ok'", "json_valid(packet)", "json_valid(result)"]
    args = []
    if focus:
        filters.append("json_extract(packet,'$.focus')=?")
        args.append(focus)
    if instrument:
        filters.append("json_extract(packet,'$.subject')=?")
        args.append(instrument)
    with engine.public_store.connect() as db:
        db.execute("BEGIN")
        if not db.execute("SELECT 1 FROM sqlite_master WHERE name='claude_research_call'").fetchone():
            return []
        if before:
            anchor = db.execute("SELECT started,id FROM claude_research_call WHERE id=? AND state='ok'",
                                (before,)).fetchone()
            if not anchor:
                return []
            filters.append("(started,id) < (?,?)")
            args.extend(anchor)
        rows = db.execute(f"""
            SELECT id,started,packet,result FROM claude_research_call
            WHERE {" AND ".join(filters)} ORDER BY started DESC,id DESC
        """, args)
        records = []
        for row in rows:
            try:
                packet, result = load_record(row)
            except ClaudeError:
                continue
            records.append(ClaudeRecord(id=result.id, createdAt=result.createdAt, subject=packet.subject,
                                        focus=packet.focus, model=result.model, estimatedUsd=result.estimatedUsd))
            if len(records) == limit:
                break
        return records


@router.get("/history/{record_id}")
def archived_reading(engine: Engine, record_id: str) -> ArchivedReading:
    if demo_data_enabled():
        raise HTTPException(404, "claude_record_not_found")
    with engine.public_store.connect() as db:
        return _read_archive(db, record_id)


def _read_archive(db, record_id: str) -> ArchivedReading:
    row = None
    if db.execute("SELECT 1 FROM sqlite_master WHERE name='claude_research_call'").fetchone():
        row = db.execute("""
            SELECT id,started,packet,result,cache_key,reserved_micros FROM claude_research_call WHERE id=? AND state='ok'
        """, (record_id,)).fetchone()
    if not row:
        raise HTTPException(404, "claude_record_not_found")
    try:
        packet, result, receipt = archived_record(row)
    except ClaudeError:
        raise HTTPException(409, "claude_archive_invalid") from None
    return ArchivedReading(packet=packet, result=result, receipt=receipt, radarEventId=_linked_event(db, result.id))
