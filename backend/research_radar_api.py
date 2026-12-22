"""Read-only inbox, acknowledgment and local cost controls. GET never starts a job."""
from datetime import UTC, datetime, timedelta
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel, Field

from .models import UtcDatetime
from .research_api import Engine
from . import research_agent_queue as agent
from .research_claude import ClaudeConfig, ClaudeError, ClaudeResult, budget, read_saved, remaining_model_calls
from .research_claude_api import _local_action, _no_store
from .research_review import CashConversion, cash_conversion
from .research_grid_outlook import Outlook, available, outlooks
from .research_capex import CycleRow, assemble, SYMBOLS as CYCLE_SYMBOLS
from .research_grid import HOUR, LoadSignal, load_signal
from .research_grid_demand import DemandWatch, fallback as demand_fallback
from .research_position_context import PositionContext, read as read_position_context
from .research_agent_models import Assessment, test_boundary, test_hit
from .research_micron_collection import CollectionPlan, plan_for as collection_plan
from .research_micron_timing import MicronTiming, read as read_timing
from .research_grid_early import EarlyDemand, read as read_early
from .research_grid_partial import PartialForecast, read as read_pairs
from .research_grid_sensitivity import Sensitivity, read as read_sensitivity
from .research_grid_split import RegionalSignal, regional_signal, monitor
from .research_reserve_funding import ReserveFunding, read as read_reserve_funding
from .research_chip_rates import RateBasis, read as read_chip_rates
from .research_chip_market import MarketReview, review as market_review
from .research_funding import Funding
from .research_grid_quality import GridQuality, quality
from .research_grid_replay import GridReplay, read_replay
from .research_models import Input
from .research_public import FeedBatch, PublicFact, _usage_snapshot
from .research_policy_split import PolicyReversal, reversal
from .research_usage import daily_totals
from .research_radar_weather import STATIONS, Reading, WeatherCheck, compare as compare_weather, context as weather_context
from .research_radar_rates import RateWatch, rate_watch
from .research_rate_history import RateHistory, study as rate_history
from .research_radar_policy import PolicyPulse, latest as policy_pulse
from .research_radar_balance import BalanceCheck, read_checks
from .research_radar_power import PowerBaseline, read_baseline
from .research_uprates import SupplyContext, summary as supply_context
from .research_treasury_demand import TreasuryPlan, plan_for as treasury_plan
from .research_strength import StrengthPlan, plan_for as strength_plan
from .research_etf import DebtMix, debt_mix
from .research_flow_split import FlowSplit, read as read_flow_split
from .research_rotation_rates import RotationBasis, read_basis
from .research_radar_positions import PositionReview, read_review
from .research_radar_tracking import Tracking, track, tracking
from .research_radar_activity import Activity, Pulse, activity, pulse, scan_version
from .research_radar_assessment import AssessmentSummary, assess
from .research_radar_desktop import DesktopStatus, available as desktop_available, status as desktop_status
from .research_radar_feeds import (Digest, FEEDS, Headline, RequestPlan, SourceStatus, clean_url,
                                   read_document, request_plan, sources)
from .research_radar_signals import Lead, electricity
from .research_release_checks import ReleaseCheck, review as release_review
from .research_transmission import ResearchPath, paths, route_for
from .research_radar_followup import FollowUp, followups, weather_check
from .research_radar_store import PolicyChanged, RadarPolicy, count, data_left, inbox_rows, policy, update_policy
from .vendor_config import demo_data_enabled

router = APIRouter(prefix="/api/v1/research/radar", tags=["Public radar"], dependencies=[Depends(_no_store)])


class NoticeReview(BaseModel):
    recoveredTopic: str | None = None
    opportunity: agent.Opportunity | None = None
    opportunityGap: agent.ScreenGap | None = None
    verdict: Literal["supports", "challenges", "unresolved"] | None = None
    comparison: str | None = None
    watchLabel: str | None = None
    id: str
    createdAt: UtcDatetime
    nextCheck: Assessment
    counterpoint: Assessment


class StudyWatch(BaseModel):
    watchRange: agent.WatchRange | None = None
    nextCheck: UtcDatetime | None = None
    sourceName: str | None = None
    awaiting: list[agent.SourceRequest] = Field(default_factory=list)
    baseline: PublicFact
    trigger: Literal["increase", "decrease", "change"]
    supplement: str | None


class NoticeBrief(BaseModel):
    watch: StudyWatch | None = None
    assessment: AssessmentSummary | None = None
    review: NoticeReview | None = None
    direction: Literal["opportunity", "risk", "mixed"]
    symbols: list[str]
    evidence: str
    condition: str
    invalidation: str
    actualModel: str | None


class Notice(BaseModel):
    id: str
    updatedAt: UtcDatetime
    title: str
    state: str
    priority: bool
    early: Literal["statement", "publication", "forecast", "observed", "withdrawn", "matched", "missed", "review"] | None = None
    brief: NoticeBrief | None = None


class Inbox(BaseModel):
    pulse: Pulse | None = None
    systemNotifications: bool = False
    enabled: bool
    paused: bool
    unread: int
    latest: list[Notice]


class SeenItem(Input):
    id: str = Field(pattern="^[a-f0-9]{32}$")
    updatedAt: UtcDatetime


class Acknowledge(Input):
    items: list[SeenItem] = Field(min_length=1, max_length=50)


class EpisodeStep(BaseModel):
    id: str
    level: Literal["watch", "priority"]
    openedAt: UtcDatetime
    observedAt: UtcDatetime
    observation: str
    checks: list[str]


class Event(BaseModel):
    policyReversal: PolicyReversal | None = None
    marketReview: MarketReview | None = None
    reserveFunding: ReserveFunding | None = None
    chipRates: RateBasis | None = None
    powerBaseline: PowerBaseline | None = None
    supplyContext: SupplyContext | None = None
    strengthPlan: StrengthPlan | None = None
    flowSplit: FlowSplit | None = None
    etfDebt: DebtMix | None = None
    treasuryPlan: TreasuryPlan | None = None
    rotationBasis: RotationBasis | None = None
    sensitivity: Sensitivity | None = None
    positionContext: PositionContext | None = None
    collectionPlan: CollectionPlan | None = None
    micronTiming: MicronTiming | None = None
    earlyDemand: EarlyDemand | None = None
    partialForecast: PartialForecast | None = None
    linkedStudyId: str | None = None
    positionReview: PositionReview | None = None
    assessment: AssessmentSummary | None = None
    linkedStep: EpisodeStep | None = None
    id: str
    openedAt: UtcDatetime
    updatedAt: UtcDatetime
    validUntil: UtcDatetime
    closedAt: UtcDatetime | None
    reason: str | None
    seen: bool
    lead: Lead
    modelState: str
    result: ClaudeResult | None
    checks: list[FollowUp] = Field(default_factory=list)
    ledgerEstimateUsd: float | None = None
    cash: CashConversion | None = None
    cycle: list[CycleRow] | None = None
    balances: list[BalanceCheck] = Field(default_factory=list)


class Consumption(BaseModel):
    calls: int
    requests: int
    remainingRequests: int
    plan: RequestPlan
    sharedRequests: int
    sharedLimit: int
    sharedReservedUsd: float
    sharedLimitUsd: float | None
    perCallUsd: float | None
    modelRoom: int | None
    sharedEstimatedUsd: float
    sharedUnpriced: int
    sharedCalls: int
    sharedInputTokens: int | None
    sharedOutputTokens: int | None
    incompleteTokens: int
    sharedMonthUsd: float | None
    sharedMonthLimitUsd: float | None
    configuredModel: str | None
    gatewayReady: bool
    gatewayReachable: bool | None = None
    estimatedUsd: float
    unpriced: int
    reservedUsd: float


class SourceItem(Headline):
    source: str


class ScanVersion(BaseModel):
    scanVersion: str | None = None


class Dashboard(ScanVersion):
    localImpactAvailable: bool
    releases: list[ReleaseCheck] = Field(default_factory=list)
    paths: list[ResearchPath] = Field(default_factory=list)
    gridQuality: GridQuality | None = None
    agentEnabled: bool = False
    toolActivity: agent.ToolActivity | None = None
    missions: list[agent.Mission] = Field(default_factory=list)
    tracking: Tracking | None = None
    policyPulse: PolicyPulse | None = None
    regional: RegionalSignal | None = None
    demand: DemandWatch | None = None
    activity: Activity | None = None
    desktopStatus: DesktopStatus | None = None
    now: UtcDatetime
    demo: bool
    enabled: bool
    running: bool
    lastScan: UtcDatetime | None
    nextScan: UtcDatetime | None
    issue: str | None
    policy: RadarPolicy
    usage: Consumption | None
    aihotEnabled: bool
    grid: LoadSignal | None
    outlook: list[Outlook]
    rateWatch: RateWatch | None = None
    rateHistory: RateHistory | None = None
    weather: WeatherCheck | None = None
    replay: GridReplay | None
    funding: Funding | None
    feeds: list[SourceStatus]
    headlines: list[SourceItem]
    events: list[Event]
    unread: int
    nextBefore: str | None = None


def _event(row):
    key, opened, updated, until, closed, reason, seen, raw, state, call, started, packet, result, micros = row
    lead = Lead.model_validate_json(raw)
    if key != lead.key():
        raise ValueError("invalid_lead")
    reading = None
    if state in ("ready", "cached"):
        try:
            saved, validated, _ = read_saved((call, started, packet, result))
            if (not lead.packet or saved.evidence_issue(validated.createdAt)
                    or saved.model_copy(update={"purpose": "radar"}) != lead.packet):
                raise ValueError("mismatched_packet")
            reading = validated.model_copy(update={"cached": state == "cached"})
        except (ValueError, ClaudeError):
            state = "invalid"
    cash = None
    cycle = None
    if (lead.topic == "policySplit") != bool(lead.policyFunding) or (
            lead.policyFunding and not lead.policyFunding.valid(lead.packet, datetime.fromisoformat(opened))):
        raise ValueError("invalid_policy_split")
    if lead.packet and lead.packet.focus == "positionTurn" and (
            lead.topic != "positions" or lead.packet.evidence_issue(datetime.fromisoformat(opened))):
        raise ValueError("invalid_position_turn")
    if (lead.topic == "rateTransmission") != bool(lead.linkedResearch) or (
            lead.linkedResearch and (not lead.packet or lead.packet.focus != "realRates"
                                     or lead.packet.evidence_issue(datetime.fromisoformat(opened)))):
        raise ValueError("invalid_study_links")
    if lead.topic == "weekReview" or lead.weeklyReports or (lead.packet and lead.packet.focus == "weekReview"):
        from .research_weekly import consistent
        if not consistent(lead, datetime.fromisoformat(opened)):
            raise ValueError("invalid_weekly")
    if lead.topic == "nuclearSupply" and (not lead.packet or lead.packet.focus != lead.topic
            or lead.packet.evidence_issue(datetime.fromisoformat(opened))
            or lead.sourceUrl != lead.packet.facts[0].url):
        raise ValueError("invalid_uprates")
    if lead.topic == "chipDivergence" and (not lead.packet or lead.packet.focus != lead.topic
            or lead.packet.evidence_issue(datetime.fromisoformat(opened))):
        raise ValueError("invalid_chip_signal")
    if lead.topic == "ticDivergence":
        from .research_tic_divergence import build
        if not lead.packet or lead != build(lead.packet.facts, datetime.fromisoformat(opened)):
            raise ValueError("invalid_tic_divergence")
    if lead.topic == "capitalRotation":
        if not lead.packet or lead.packet.focus != "capitalRotation" or lead.packet.evidence_issue(datetime.fromisoformat(opened)):
            raise ValueError("invalid_rotation")
    if lead.topic == "capexCycle":
        if not lead.packet or lead.packet.focus != "capexCycle" or lead.packet.evidence_issue():
            raise ValueError("invalid_cycle")
        cycle, _ = assemble(dict.fromkeys(CYCLE_SYMBOLS, lead.packet.facts))
    elif (lead.category == "earnings" and lead.packet and lead.packet.facts and not lead.packet.evidence_issue()):
        cash = cash_conversion(lead.packet, lead.packet.facts[0].source)
    return Event(id=key, openedAt=opened, cash=cash, cycle=cycle, updatedAt=updated, validUntil=until, closedAt=closed,
                 etfDebt=debt_mix(lead.packet.facts) if lead.topic == "etf" and lead.packet and lead.packet.focus == "etf" else None,
                 reason=reason, seen=seen is not None, lead=lead, modelState=state, result=reading,
                 ledgerEstimateUsd=micros/1e6 if reading and type(micros) is int and micros >= 0 else None)


def _linked_step(db, event, now):
    # Escalation closes the watch and opens its successor at the very same
    # transaction timestamp. Never guess from similar text or nearby hours.
    origin = event.lead
    if origin.family == "positions":
        from .research_position_turn import linked
        return linked(db, event, now)
    if origin.family not in ("grid", "funding") and origin.topic != "gridDemand":
        return None
    previous = origin.level == "priority"
    if previous:
        rows = db.execute("""SELECT id,opened,payload FROM radar_event WHERE family=?
                             AND closed=? AND reason='escalated' LIMIT 2""",
                          (origin.family, event.openedAt.isoformat())).fetchall()
    elif event.reason == "escalated" and event.closedAt:
        rows = db.execute("""SELECT id,opened,payload FROM radar_event WHERE family=?
                             AND opened=? AND id!=? LIMIT 2""",
                          (origin.family, event.closedAt.isoformat(), event.id)).fetchall()
    else:
        return None
    if len(rows) != 1:
        return None
    key, opened, raw = rows[0]
    try:
        other = Lead.model_validate_json(raw)
        at = datetime.fromisoformat(opened)
        if (key != other.key() or origin.family != other.family or origin.direction != other.direction
                or other.level == origin.level or not other.observedAt <= at <= now
                or (previous and (at > event.openedAt or other.observedAt > origin.observedAt))
                or (not previous and other.observedAt < origin.observedAt)):
            return None
        checks = [check.title for check in followups(db, key) if check.recordedAt <= now]
        return EpisodeStep(id=key, level=other.level, openedAt=at, observedAt=other.observedAt,
                           observation=other.observation, checks=checks)
    except (ValueError, TypeError, RecursionError):
        return None


def _usage(db, now, feeds, config):
    model = budget(db, config, now)
    tokens = daily_totals(db, now)
    public = _usage_snapshot(db, "grid", now)
    actual, missing, reserved = db.execute("""
        SELECT coalesce(sum(actual_micros),0),count(*)-count(actual_micros),coalesce(sum(reserved_micros),0)
        FROM radar_debit d LEFT JOIN claude_research_call c ON d.id=c.id WHERE d.kind='model' AND d.day=?
    """, (now.date().isoformat(),)).fetchone()
    from .research_claude import gateway_reachable
    gateway = config.profile == "local_gateway" and model.enabled and model.installed and model.configured
    reachable = gateway_reachable(config) if gateway else None
    remaining = data_left(db, now)
    return Consumption(plan=request_plan(db, now, remaining, feeds), calls=count(db, now, "model"), requests=count(db, now, "data"),
                       remainingRequests=remaining, sharedRequests=public.requestsToday,
                       sharedLimit=public.dailyLimit, sharedReservedUsd=model.reservedUsd,
                       sharedLimitUsd=model.dailyLimitUsd, perCallUsd=model.callLimitUsd, modelRoom=remaining_model_calls(model),
                       sharedEstimatedUsd=model.estimatedTodayUsd, sharedUnpriced=model.unpricedToday,
                       sharedCalls=model.callsToday, sharedInputTokens=tokens.inputTokens,
                       sharedOutputTokens=tokens.outputTokens, incompleteTokens=tokens.incompleteTokens,
                       sharedMonthUsd=model.month.estimatedUsd if model.month else None,
                       sharedMonthLimitUsd=model.month.limitUsd if model.month else None,
                       configuredModel=model.model if gateway else None, gatewayReady=gateway and reachable is not False,
                       gatewayReachable=reachable,
                       estimatedUsd=actual / 1e6, unpriced=missing, reservedUsd=reserved / 1e6)


def _demo(now, review=False):
    end = now.replace(minute=0, second=0, microsecond=0)
    samples = {end - i * HOUR: {"D": 89500 if i < 6 else 100000, "DF": 100000} for i in range(744)}
    grid = load_signal(samples, now)
    samples.update({end + i * HOUR: {"DF": 88000 if i <= 6 else 99000} for i in range(1, 13)})
    watch_at = end - 3 * HOUR
    early = load_signal({t: row for t, row in samples.items() if t <= watch_at}, watch_at)
    stations = Digest(temperatures=[
        Reading(station=site, end=end-i*HOUR, celsius=6 + index + (4 if i < 6 and index < 3 else 0))
        for index, site in enumerate(STATIONS) for i in (*range(6), *range(24, 30))
    ])
    weather = compare_weather(stations.temperatures, end, 6, now)
    events = []
    for signal in (grid, early):
        lead = electricity(signal)
        if not lead:
            continue
        if lead.packet:
            lead.packet.demo = True
        checks = list(weather_check(lead, stations, signal.through))
        for check in checks:
            check.source = "模拟气温"
            check.sourceUrl = None
        closed = signal is early
        events.append(Event(id=lead.key(), openedAt=signal.through, updatedAt=end, validUntil=lead.expiresAt,
                            closedAt=end if closed else None, reason="escalated" if closed else None, seen=True,
                            lead=lead, modelState="demo", result=None, checks=checks))
    for item in events:
        item.assessment = assess(item, now)
    if len(events) == 2:
        for item, other in (events, events[::-1]):
            item.linkedStep = EpisodeStep(id=other.id, level=other.lead.level, openedAt=other.openedAt,
                                          observedAt=other.lead.observedAt, observation=other.lead.observation,
                                          checks=[c.title for c in other.checks])
    for topic, category, title, observation, opportunity, invalidation, symbols in (
        ("capexCycle", "earnings", "云厂商扩张，供应商回款放慢",
         "模拟季报中，云厂商购置支出增长 25%，供应商收入增长 18%，应收账款增长 32%。",
         "若应收款增速回落且经营现金流改善，新增订单可能开始转化为现金。",
         "下一季若应收款继续快于收入增长，降低对回款改善的预期。", ["MSFT", "NVDA", "MU"]),
        ("reserves", "rates", "准备金减少，隔夜融资仍平稳",
         "模拟一周内，银行准备金下降 3%，隔夜融资利差持平。",
         "若融资条件保持平稳，需核对成长股的业绩因素。",
         "若隔夜利差持续走阔，重新评估融资压力。", ["XLF", "QQQ"]),
        ("flows", "flows", "境外股票买盘与债券买盘分化",
         "模拟月度数据中，境外股票净买入转负，国债净买入仍为正。",
         "若股债变化持续且配置数据同向，跟踪避险需求是否扩大。",
         "若下月股票净买入回正，撤销持续转向的假设。", ["SPY", "IEF"]),
    ):
        route = route_for(topic)
        lead = Lead(topic=topic, category=category, family=topic, title=title, observation=observation,
                    level="watch", direction="mixed", observedAt=end, expiresAt=end + timedelta(days=7),
                    chain=list(route.stages), opportunity=opportunity, alternative=route.alternative,
                    invalidation=invalidation, horizon="下一期公开数据", symbols=symbols,
                    sourceName="模拟数据", sourceUrl=None)
        events.append(Event(id=lead.key(), openedAt=end, updatedAt=end, validUntil=lead.expiresAt,
                            closedAt=None, reason=None, seen=True, lead=lead, modelState="demo", result=None))
    area = {t: 9500 if t > end - 6 * HOUR else 20000 for t in samples if t <= end}
    split = monitor(samples, area, now)
    planned = [track(e.lead, e.openedAt, bool(e.closedAt), e.checks, now, treasury=e.treasuryPlan, collection=e.collectionPlan) for e in events] if review else []
    return Dashboard(now=now, paths=paths(events, now), tracking=Tracking(items=planned, truncated=False, excluded=0) if review else None,
                     demo=True, localImpactAvailable=False, regional=split, enabled=False, running=False, lastScan=None, nextScan=None, issue=None,
                     policy=RadarPolicy(paused=True, dailyCalls=0, dailyRequests=0, revision="0"*32),
                     usage=None, aihotEnabled=False, grid=grid, outlook=outlooks(samples, now), weather=weather,
                     replay=None, funding=None, feeds=[], headlines=[], events=events, unread=0)


def _unread(db):
    return db.execute("SELECT count(*) FROM radar_event WHERE seen IS NULL AND reason IS NOT 'invalid' AND json_valid(payload)").fetchone()[0]


def _watch(db, event, now):
    trace = event.result.agent
    if not trace:
        return None
    note = None
    if rates := read_chip_rates(db, event.lead, event.openedAt, now):
        note = (f"截至 {rates.end.day}，十年期实际收益率单日 {rates.dayBp:+g} bp，"
                f"五个交易日 {rates.weekBp:+g} bp。")
    elif pair := read_reserve_funding(db, event.lead, event.openedAt, now):
        a, b = pair.start, pair.end
        note = (f"{a.day} 至 {b.day} 两个周三，SOFR {(b.sofr-a.sofr)*100:+.2f} bp，"
                f"IORB {(b.iorb-a.iorb)*100:+.2f} bp，利差 {b.spreadBp-a.spreadBp:+g} bp。")
    elif timing := read_timing(db, event.lead, event.openedAt, now):
        note = (f"美光 {timing.end} 季末应收环比 {timing.receivablesGrowthPct:+.2f}%，"
                f"营收环比 {timing.salesGrowthPct:+.2f}%。经营现金流率减净利率"
                f"从 {timing.priorGapPp:.2f} 变为 {timing.gapPp:.2f} 个百分点。")
    watch = trace.evidence[int(trace.watchRef[1:]) - 1]
    if not agent._eligible(event.lead, now) or event.reason not in (None, "expired"):
        return StudyWatch(baseline=watch.fact, trigger=trace.trigger, supplement=note, watchRange=agent.watch_range(db, event.result, now))
    targets = set(agent.providers_for(watch.topic))
    waiting = agent.requests_for(event.lead, event.result)
    wanted = targets.union(*(agent.providers_for(p.topic) for p in waiting))
    feeds = sources(db, now, only=wanted)
    matches = [f for f in feeds if f.key in targets]
    due = min((f.dueAt for f in matches if f.dueAt), default=None)
    pending = agent.source_requests(db, event.lead, event.result, feeds, now)
    return StudyWatch(baseline=watch.fact, trigger=trace.trigger, supplement=note, nextCheck=due,
                      watchRange=agent.watch_range(db, event.result, now),
                      sourceName=" / ".join(f.name for f in matches) or None,
                      awaiting=[item for item in pending if not item.receivedAt])


def _inbox(engine, db):
    now = engine.now().astimezone(UTC)
    rows = list(inbox_rows(db, now))
    latest = []
    # Reserve one summary for the most recent early warning even on a busy day.
    slots = 2 if any(row[5] for row in rows) else 3
    has_early = False
    for k, stamp, title, state, priority, early in rows:
        brief = stage = None
        if (priority and slots) or early:
            row = db.execute("""
                SELECT e.id,e.opened,e.updated,e.valid_until,e.closed,e.reason,e.seen,e.payload,e.model_state,
                       c.id,c.started,c.packet,c.result,c.actual_micros FROM radar_event e
                LEFT JOIN claude_research_call c ON e.call_id=c.id AND c.state='ok' WHERE e.id=?
            """, (k,)).fetchone()
            try:
                event = _event(row)
                lead = event.lead
                event.checks = followups(db, k)
                if early:
                    stage = {"gridAhead": "forecast", "fedStatement": "statement", "macroFirst": "publication",
                             "issuerRelease": "publication", "policyNotice": "publication"}.get(lead.topic, "review" if lead.category == "flows" else "observed")
                evidence = lead.observation
                if event.cash:
                    basis = "公司口径" if event.cash.principal is not None else "经营现金流减购置支出"
                    evidence += (f"{basis}的自由现金流为 {event.cash.cash / 1e8:,.2f} 亿美元，"
                                 f"相当于当季净利润的 {event.cash.cash / event.cash.profit:.2f} 倍。")
                condition = lead.opportunity
                direction = lead.direction
                if early and state == "revised" and lead.topic == "gridAhead":
                    stage = "withdrawn"
                    title = "PJM 日前预测修订，撤回早期观察"
                    evidence = "同一时段新预测已不满足原方向的门槛。原记录仅供复盘。"
                    condition = "原观察 · " + lead.title
                if state == "followup":
                    check = next(f for f in event.checks if f.title == title and f.recordedAt == event.updatedAt)
                    if early:
                        stage = "review"
                        if check.kind == "gridAhead":
                            stage = "matched" if check.outcome == "support" else "missed"
                    evidence = check.text
                    if check.kind == "chipStrength2" and check.strength:
                        direction = {"strength": "opportunity", "weakness": "risk"}.get(check.strength.state, "mixed")
                    if check.kind == "capital" and lead.topic == "positions":
                        if review := read_review(db, event, engine.now()):
                            evidence = review.summary()
                        if check.outcome == "challenge":
                            title = "净仓变化反向 · " + lead.title.split(" 杠杆资金")[0]
                    condition = "原预警 · " + lead.title
                # A later check is new information. Do not present the model's
                # earlier forecast as a fresh review of that check.
                review = None
                trace = event.result.agent if event.result else None
                if state == "agentSupplied" and trace:
                    request = agent.source_request(db, lead, event.result, (), now)
                    if not request or request.receivedAt != event.updatedAt:
                        continue
                    topic = request.topic
                    title = {"muCash": "美光 · 经营现金流九项调整已核平",
                             "pjmEarly": "预警后首段三小时实测已到", "pjmForecast": "原时段日前预测已补齐", "pjmRegion": "原时段分区用电已补齐",
                             "pjmWindow": "原时段预测与分区用电已补齐"}.get(topic)
                    if topic in agent.GRID_REVIEWS:
                        title = f"预警后第 {agent.GRID_REVIEWS[topic]} 小时 · 实测状态变化"
                    if not title:
                        title = "补采数据已到 · " + agent.TOPICS[topic][1]
                    evidence = "上轮研究申请的公开指标已通过本机校验，尚未纳入原报告。"
                    condition = "等待对照上轮假设与新数据，原始证据保持不变。"
                    if topic in agent.GRID_REVIEWS:
                        evidence = "完整六小时与最后三小时的偏离状态一致，较上一窗口发生变化。"
                        condition = "核对原判断是否仍成立。两个窗口有重叠，不能当作独立证据。"
                    if topic == "muCash":
                        evidence = "同一公告的现金流量表显示，其他非流动负债调整大于经营现金流超出净利润的部分。"
                        condition = "等待 Agent 复核原应收假设。期末余额没有更新。"
                    if topic == "pjmEarly":
                        evidence = "原窗口后连续三小时的实测已通过本机初筛。仍须等待独立六小时核查。"
                        condition = "后续实测不能代替原时段的日前预测或分区数据。"
                if state == "agentCross" and trace:
                    row = db.execute("SELECT checkpoint FROM radar_agent_cross WHERE report=? AND received=?",
                                     (event.result.id, stamp)).fetchone()
                    other = agent.secondary(lead, trace)
                    if not row or not other:
                        continue
                    step = agent.Checkpoint.model_validate_json(row[0])
                    watched = other.fact
                    if (not step.matched or not agent.comparable(step.fact, watched)
                            or not watched.date < step.fact.date <= event.updatedAt.date()
                            or step.direction != trace.crossWatch.trigger or watched.value == step.fact.value
                            or (step.fact.value > watched.value) != (step.direction == "increase")):
                        continue
                    title = "第二跟踪条件触发 · " + watched.label
                    evidence = (f"{watched.date} 的 {watched.value:,} {watched.unit} 更新为 "
                                f"{step.fact.date} 的 {step.fact.value:,} {step.fact.unit}。")
                    condition = "触发时已达到上轮设定的方向。复核前会重新核对两项指标。"
                if state == "agentChanged" and trace:
                    row = db.execute("SELECT checkpoint FROM radar_agent_run WHERE id=? AND detected=?",
                                     (event.result.id, stamp)).fetchone()
                    if not row:
                        continue
                    step = agent.Checkpoint.model_validate_json(row[0])
                    watched = trace.evidence[int(trace.watchRef[1:]) - 1].fact
                    if (not agent.comparable(step.fact, watched)
                            or not watched.date < step.fact.date <= event.updatedAt.date()
                            or step.direction != ("increase" if step.fact.value > watched.value else
                                                  "decrease" if step.fact.value < watched.value else "unchanged")):
                        continue
                    title = "复核指标变化 · " + watched.label
                    evidence = (f"{watched.date} 的 {watched.value:,g} {watched.unit} 更新为 "
                                f"{step.fact.date} 的 {step.fact.value:,g} {step.fact.unit}。")
                    if step.direction == "unchanged":
                        title = "回到跟踪基准 · " + watched.label
                        condition = "前次偏离已消失，继续观察，取消本次模型复核。"
                    else:
                        if trace.opportunity:
                            matched = step.direction == trace.opportunity.expected
                            title = ("符合机会假设的指标方向 · " if matched else "与机会假设方向相反 · ") + watched.label
                            condition = trace.opportunity.hypothesis + " 仍需核对其他解释。"
                            if rule := trace.opportunity.confirmation:
                                expected = trace.opportunity.expected
                                gate = test_boundary(rule, expected, trace.watchRange)
                                hit = test_hit(rule, expected, trace.watchRange, step.fact.value)
                                if gate is None:
                                    continue
                                title = ("已达到验证门槛" if hit else "同向但未过线" if matched else "与预期相反") + " · " + watched.label
                                relation = "高于" if expected == "increase" else "低于"
                                evidence += f"假设要求严格{relation} {gate:,g} {watched.unit}。"
                                if matched and not hit:
                                    condition = "本机继续跟踪。仅凭这次同向变化不启动模型复核。"
                            elif (watched.source == "treasury_tic" and not watched.start
                                    and watched.label.endswith(" · 境外净买入") and watched.value < 0 and matched
                                    and step.direction == "increase"):
                                status = ("转为净买入" if step.fact.value > 0 else "净额为零，尚未转正"
                                          if step.fact.value == 0 else "净卖出收窄，尚未转正")
                                title = status + " · " + watched.label
                        else:
                            condition = ("符合关注方向" if step.matched else "与关注方向相反") + "，已列入复核队列。"
                    if span := agent.watch_range(db, event.result, now):
                        where = {"above": "高于", "below": "低于", "within": "位于"}[span.locate(step.fact.value)]
                        evidence += (f"新值{where}跟踪登记的 {len(span.points)} 期范围"
                                     f"（{span.low:,g} 至 {span.high:,g} {watched.unit}）。")
                if event.result and state in ("ready", "cached") and (not event.closedAt or trace):
                    answer = event.result.reading
                    review = NoticeReview(id=event.result.id, createdAt=event.result.createdAt,
                                          nextCheck=answer.nextCheck, counterpoint=answer.counterpoint)
                    if trace:
                        review.opportunity = trace.opportunity
                        review.opportunityGap = trace.opportunityGap
                        review.comparison = trace.comparison.text
                        review.recoveredTopic = trace.recoveredTopic
                        review.verdict = trace.verdict
                        if trace.recoveredTopic == "muCash":
                            column = next(step.cashColumn for step in trace.steps if step.cashColumn)
                            gap = (column.operatingCash - column.income) / 1e8
                            title = "美光 · 现金覆盖对其他非流动负债调整敏感"
                            evidence = (f"截至 {column.end}，经营现金流比净利润多 {gap:,.2f} 亿美元。"
                                        f"仅扣除其他非流动负债调整后，比净利润少 {column.noncurrent/1e8-gap:,.2f} 亿美元。"
                                        "同一季度静态测算，尚未更新应收余额。")
                        if update := trace.crossUpdate:
                            fact = trace.evidence[int(update.ref[1:]) - 1].fact
                            title = "第二条件触发后复核 · " + lead.title
                            evidence = (f"{fact.label} 从 {update.baseline.date} 的 {update.baseline.value:,} "
                                        f"{fact.unit} 变为 {fact.date} 的 {fact.value:,} {fact.unit}。")
                        review.watchLabel = trace.evidence[int(trace.watchRef[1:]) - 1].fact.label
                if lead.topic == "gridDemand" and state not in ("followup", "agentChanged", "agentSupplied", "agentCross"):
                    pairs = read_pairs(db, lead, event.openedAt, now)
                    if pairs:
                        evidence += (f" 当时只有 {pairs.matched} / 6 小时可配对，实测较对应预测"
                                     f" {pairs.deviationPct:+.2f}%，不能代表整段。")
                    study = read_sensitivity(db, lead, event.openedAt, now)
                    if study and study.retained < 4:
                        evidence += (f" 逐一排除对照周后，仅 {study.retained} / 4 次仍满足三个窗口的全部条件。"
                                     "预警对历史周选择敏感，不能据此判断算力需求。")
                brief = NoticeBrief(watch=_watch(db, event, now) if review else None,
                                    assessment=assess(event, engine.now()), direction=direction, symbols=lead.symbols, evidence=evidence, review=review,
                                    condition=condition, invalidation=lead.invalidation,
                                    actualModel=event.result.model if event.result else None)
                if early:
                    if has_early:
                        brief = None
                    has_early = True
                else:
                    slots -= 1
            except (StopIteration, ValueError, RecursionError):
                continue
        latest.append(Notice(id=k, updatedAt=stamp, title=title, state=state, early=stage, priority=priority, brief=brief))
    settings = policy(db)
    system = desktop_status(db, engine.now().astimezone(UTC))
    return Inbox(enabled=engine.radar_enabled, paused=settings.paused, unread=_unread(db), latest=latest,
                 pulse=pulse(db, now) if engine.radar_enabled and not settings.paused else None,
                 systemNotifications=settings.desktop != "off" and system.available and system.state != "failed")


@router.get("/scan-version")
def check_scan(engine: Engine) -> ScanVersion:
    if demo_data_enabled() or engine.public_store.read_only or not engine.radar_enabled:
        return ScanVersion()
    with engine.public_store.connect() as db:
        db.execute("BEGIN")
        return ScanVersion(scanVersion=scan_version(db, engine.now().astimezone(UTC)))


@router.get("/inbox")
def inbox(engine: Engine) -> Inbox:
    if demo_data_enabled() or engine.public_store.read_only:
        return Inbox(enabled=False, paused=True, unread=0, latest=[])
    with engine.public_store.connect() as db:
        db.execute("BEGIN")
        return _inbox(engine, db)


Queue = Literal["all", "active", "unread", "priority", "checked", "history", "opportunity", "risk", "reports"]
ACTIVE = "e.closed IS NULL AND e.valid_until>:now"
STRENGTH_STAGE = """(SELECT CASE
    WHEN EXISTS(SELECT 1 FROM radar_followup x WHERE x.event=p.event AND x.kind='chipRates5') THEN 'finished'
    WHEN f.event IS NULL THEN 'waiting'
    WHEN json_valid(f.payload) THEN json_extract(f.payload,'$.strength.state') END
    FROM radar_strength p LEFT JOIN radar_followup f ON f.event=p.event AND f.kind='chipStrength2'
    WHERE p.event=e.id AND p.registered<=:now)"""
FILTERS = {
    "active": ACTIVE,
    "unread": "e.seen IS NULL",
    "priority": ACTIVE + " AND json_extract(e.payload,'$.level')='priority'",
    "checked": "EXISTS (SELECT 1 FROM radar_followup f WHERE f.event=e.id)",
    "history": "NOT (" + ACTIVE + ")",
    "opportunity": ACTIVE + f""" AND (json_extract(e.payload,'$.direction')='opportunity'
        OR {STRENGTH_STAGE} IN ('waiting','strength')
        OR (e.model_state IN ('ready','cached') AND c.state='ok' AND
            CASE WHEN json_valid(c.result) THEN json_type(c.result,'$.agent.opportunity')='object' ELSE 0 END))""",
    "risk": ACTIVE + f" AND (json_extract(e.payload,'$.direction')='risk' OR {STRENGTH_STAGE}='weakness')",
    "reports": "e.model_state IN ('ready','cached') AND c.state='ok'",
    "all": "1",
}


@router.get("")
def dashboard(engine: Engine,
              review: bool = False,
              event_id: Annotated[str | None, Query(alias="eventId", pattern="^[a-f0-9]{32}$")] = None,
              queue: Annotated[Queue, Query(alias="filter")] = "all",
              before: Annotated[str | None, Query(pattern="^[a-f0-9]{32}$")] = None) -> Dashboard:
    now = engine.now().astimezone(UTC)
    if demo_data_enabled():
        return _demo(now, review)
    if engine.public_store.read_only:
        raise HTTPException(409, "radar_read_only")
    with engine.public_store.connect() as db:
        db.execute("BEGIN")
        status = db.execute("SELECT lease_until,completed,next_scan,error FROM radar_control WHERE id=1").fetchone()
        lease, last, upcoming, issue = status or (None,) * 4
        events = []
        if not issue and db.execute("SELECT 1 FROM radar_event WHERE reason='invalid' LIMIT 1").fetchone():
            issue = "archive"
        # Filter before the page limit. Only the closed set of SQL fragments above is interpolated.
        # Opening time never changes when a later report is appended.
        rows = db.execute(f"""
            SELECT e.id,e.opened,e.updated,e.valid_until,e.closed,e.reason,e.seen,e.payload,e.model_state,
                   c.id,c.started,c.packet,c.result,c.actual_micros FROM radar_event e
            LEFT JOIN claude_research_call c ON e.call_id=c.id AND c.state='ok'
            WHERE e.reason IS NOT 'invalid' AND CASE WHEN json_valid(e.payload) THEN ({FILTERS[queue]}) ELSE 0 END
            AND (:before IS NULL OR (e.opened,e.id) < (SELECT opened,id FROM radar_event WHERE id=:before))
            ORDER BY coalesce(e.id=:target,0) DESC,e.opened DESC,e.id DESC LIMIT 51
        """, {"target": event_id, "before": before, "now": now.isoformat()}).fetchall()
        next_before = rows[49][0] if len(rows) > 50 else None
        for row in rows[:50]:
            try:
                item = _event(row)
                item.checks = followups(db, item.id)
                item.strengthPlan = strength_plan(db, item.lead, item.openedAt, now)
                if queue in ("opportunity", "risk") and item.lead.direction != queue:
                    stage = None
                    if item.strengthPlan and not any(c.kind == "chipRates5" for c in item.checks):
                        stage = next((c.strength.state if c.strength else None
                                      for c in item.checks if c.kind == "chipStrength2"), "waiting")
                    if queue == "risk" and stage != "weakness":
                        continue
                    if (queue == "opportunity" and stage not in ("waiting", "strength")
                            and not (item.result and item.result.agent and item.result.agent.opportunity)):
                        continue
                item.assessment = assess(item, now)
                if item.modelState == "linked":
                    item.linkedStudyId = agent.forecast_study(db, item.lead, now)
                item.treasuryPlan = treasury_plan(db, item.lead, item.openedAt, now)
                item.reserveFunding = read_reserve_funding(db, item.lead, item.openedAt, now)
                item.chipRates = read_chip_rates(db, item.lead, item.openedAt, now)
                item.marketReview = market_review(db, item.lead, item.openedAt, now)
                item.positionContext = read_position_context(db, item.lead, item.openedAt, now)
                item.collectionPlan = collection_plan(db, item.lead, item.openedAt, now)
                item.micronTiming = read_timing(db, item.lead, item.openedAt, now)
                item.earlyDemand = read_early(db, item.lead, item.openedAt, now)
                item.partialForecast = read_pairs(db, item.lead, item.openedAt, now)
                item.sensitivity = read_sensitivity(db, item.lead, item.openedAt, now)
                if item.lead.policyFunding:
                    item.policyReversal = reversal(item.lead, item.openedAt, FeedBatch(engine.public_store, db, now), now)
                item.supplyContext = supply_context(db, item.lead, now)
                item.flowSplit = read_flow_split(db, item.lead, item.openedAt, now)
                item.rotationBasis = read_basis(db, item.lead, item.openedAt, now)
                item.powerBaseline = read_baseline(db, item.lead, item.openedAt, now)
                if item.lead.topic == "positions":
                    item.positionReview = read_review(db, item, now)
                item.linkedStep = _linked_step(db, item, now)
                try:
                    item.balances = read_checks(db, item, now)
                except (ValueError, RecursionError):
                    issue = "archive"
                events.append(item)
            except (ValueError, RecursionError):
                issue = "archive"
        grid = read_document(db, "grid", now)
        funding = read_document(db, "funding", now)
        stations = read_document(db, "weather", now)
        weather = None
        if grid and grid.grid and stations:
            hours = 3 if grid.grid.state == "watch" else 6
            weather = compare_weather(stations.temperatures, grid.grid.through, hours, now)
            if weather:
                try:
                    weather.context = weather_context(db, weather, stations.temperatures, now)
                except (ValueError, TypeError, RecursionError):
                    issue = "archive"
        headlines = []
        for source in FEEDS:
            if doc := read_document(db, source, now):
                for item in doc.headlines[:5]:
                    if item.at <= now and clean_url(source, item.url) == item.url:
                        headlines.append(SourceItem(source=source, **item.model_dump()))
        feeds = sources(db, now, aihot_enabled=engine.aihot_enabled)
        settings = policy(db)
        config = ClaudeConfig.from_settings(engine.integrations.values)
        usage = _usage(db, now, feeds, config)
        running = bool(lease and lease > now.isoformat())
        trace = activity(db, now, usage.remainingRequests, feeds, settings, running, config=config) if engine.radar_enabled else None
        return Dashboard(now=now, paths=paths(events, now), demo=False,
                         localImpactAvailable=engine.local_impact_available,
                         releases=release_review(FeedBatch(engine.public_store, db, now), now), enabled=engine.radar_enabled, activity=trace,
                         scanVersion=scan_version(db, now) if engine.radar_enabled else None,
                         toolActivity=agent.tool_activity(db, now, usage.plan),
                         agentEnabled=engine.radar_enabled and agent.enabled(config),
                         missions=agent.missions(db, now, store=engine.public_store, feeds=feeds),
                         tracking=tracking(db, now) if review else None,
                         running=running, lastScan=last, nextScan=upcoming,
                         issue=issue, policy=settings, usage=usage, aihotEnabled=engine.aihot_enabled,
                         desktopStatus=desktop_status(db, now),
                         gridQuality=quality(db, grid.grid, now) if grid else None,
                         grid=grid.grid if grid else None, replay=read_replay(db, now),
                         rateWatch=rate_watch(engine.public_store, db, now),
                         rateHistory=rate_history(FeedBatch(engine.public_store, db, now), now),
                         demand=demand_fallback(db, grid.grid, now) if grid else None,
                         regional=regional_signal(db, now),
                         policyPulse=policy_pulse(engine.public_store, db, now, read_document(db, "fed", now)),
                         outlook=available(grid.outlook, now) if grid else [],
                         funding=funding.funding if funding else None, feeds=feeds, weather=weather,
                         headlines=sorted(headlines, key=lambda h: h.at, reverse=True), events=events,
                         unread=_unread(db), nextBefore=next_before)


@router.post("/policy")
def save_policy(engine: Engine, request: Request, change: RadarPolicy) -> RadarPolicy:
    _local_action(request)
    if demo_data_enabled() or not engine.radar_enabled or engine.public_store.read_only:
        raise HTTPException(409, "radar_disabled")
    try:
        if change.desktop != "off" and not desktop_available():
            with engine.public_store.connect() as db:
                if policy(db).desktop != change.desktop:
                    raise HTTPException(409, "radar_desktop_unavailable")
        return update_policy(engine.public_store, change, engine.now())
    except PolicyChanged:
        raise HTTPException(409, "radar_policy_changed") from None


@router.post("/seen")
def acknowledge(engine: Engine, request: Request, data: Acknowledge) -> Inbox:
    _local_action(request)
    if demo_data_enabled() or engine.public_store.read_only:
        raise HTTPException(409, "radar_disabled")
    now = engine.now().astimezone(UTC)
    with engine.public_store.connect() as db:
        db.execute("BEGIN IMMEDIATE")
        # A stale browser tab must not acknowledge a later analysis or resolution.
        db.executemany("UPDATE radar_event SET seen=? WHERE id=? AND updated=? AND seen IS NULL",
                       [(now.isoformat(), i.id, i.updatedAt.astimezone(UTC).isoformat()) for i in data.items])
        return _inbox(engine, db)
