from datetime import date as Date
from typing import Any, Annotated, Literal

from pydantic import BaseModel, BeforeValidator, ConfigDict, Field, FiniteFloat, StringConstraints, computed_field

from .credentials import CredentialProvider
from .market import MarketPhase, equity_window
from .models import ArticleReference, SourceMeta, UtcDatetime
from .research_materials import ResearchMaterial
from .polymarket import CONDITION_ID
from .research_macro_events import CpiSourceStatus
from .research_sources import CalendarRelease, CalendarSubscription, FilingReference


ResearchPeriod = Literal["premarket", "intraday", "close", "weekly"]
Trigger = Literal["interval", "premarket", "intraday", "close", "weekly", "probability", "signal"]
Text = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=240)]
InstrumentId = Annotated[str, StringConstraints(pattern=r"^[A-Z0-9]+:[A-Z0-9.\-]+$", max_length=48)]
ConditionId = Annotated[str, StringConstraints(pattern=CONDITION_ID, to_lower=True)]
Nature = Literal["official", "report", "rumor"]
ThesisStatus = Literal["watch", "supported", "challenged", "invalidated"]
Stance = Literal["support", "oppose", "unclassified"]
MarkStatus = Literal["fresh", "stale", "empty", "unavailable"]
AgentIssue = Literal["credentials", "configuration", "rate_limit", "timeout", "unavailable"]
ModelStatus = Literal[
    "ok", "not_configured", "invalid_config", "busy", "no_evidence", "connection_failed", "timeout",
    "http_error", "invalid_json", "invalid_output", "invalid_citations",
]


class Input(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class CalculationSample(BaseModel):
    sessionDate: Date
    leftReturn: FiniteFloat
    rightReturn: FiniteFloat


class CalculationWindow(BaseModel):
    startDate: Date
    endDate: Date
    firstSampleDate: Date | None
    lastSampleDate: Date | None
    sampleCount: int
    sources: dict[str, str]
    alignment: str
    pairedReturns: list[CalculationSample] | None = Field(
        default=None, description='Close-to-close return ratios in evidence instrument order. Null for older archives.',
    )


class CalculationTrace(BaseModel):
    formula: str
    inputEvidenceIds: list[str]
    window: CalculationWindow | None = None


class PolymarketAssociation(Input):
    instruments: list[InstrumentId] = Field(min_length=1, max_length=12)
    topic: Text | None = None
    reason: Text
    status: Literal["candidate", "confirmed"]


class PolymarketEvidence(BaseModel):
    conditionId: ConditionId
    marketEndUtc: UtcDatetime | None
    rulesText: str | None
    association: PolymarketAssociation | None


class EvidenceItem(BaseModel):
    id: str
    kind: Literal["price", "volume", "news", "macro", "probability", "derivative", "fundamental", "calculation"]
    title: str
    source: str
    publishedAt: UtcDatetime | None = None
    observedAt: UtcDatetime | None = None
    eventDate: Date | None = None
    url: str | None = None
    instruments: list[str] = Field(default_factory=list)
    value: FiniteFloat | None = None
    unit: str | None = None
    detail: str | None = None
    nature: Nature | None = None
    filing: FilingReference | None = None
    calculation: CalculationTrace | None = None
    polymarket: PolymarketEvidence | None = None
    material: ResearchMaterial | None = None


class MarketMark(BaseModel):
    id: str
    name: str
    category: Literal["equity", "crypto", "macro", "probability", "derivative"]
    value: FiniteFloat
    unit: str
    move: FiniteFloat | None
    moveUnit: Literal["percent", "pp", "points"]
    asOf: UtcDatetime | None
    date: Date | None = None
    source: str
    status: MarkStatus
    evidenceId: str
    liquidity: str | None = None
    quality: str | None = None
    currentStatus: MarkStatus | None = None


class Change(BaseModel):
    id: str
    name: str
    delta: FiniteFloat
    unit: Literal["percent", "pp", "points"]
    previousValue: FiniteFloat
    previousEvidenceId: str
    evidenceId: str


NumericMetric = Literal[
    "gross_margin", "gross_margin_change", "net_margin", "daily_return", "weekly_return", "intraday_return",
    "mean_event_return", "implied_probability", "probability_change", "btc_window_return",
]


class NumericFact(BaseModel):
    subject: str
    metric: NumericMetric
    value: FiniteFloat
    unit: Literal["%", "pp"]
    startDate: Date | None = None
    endDate: Date | None = None
    startAt: UtcDatetime | None = None
    endAt: UtcDatetime | None = None


class Claim(Input):
    text: Annotated[str, StringConstraints(min_length=1, max_length=450)]
    evidenceIds: list[str] = Field(min_length=1, max_length=12)
    numericFact: NumericFact | None = Field(default=None, exclude_if=lambda value: value is None)


class Reading(Input):
    headline: Annotated[str, StringConstraints(min_length=1, max_length=90)]
    summary: list[Claim] = Field(max_length=5)
    risks: list[Claim] = Field(max_length=5)
    nextChecks: list[Claim] = Field(max_length=5)
    pendingJudgments: list[Claim] = Field(default_factory=list, max_length=5)


class ReportClaimRef(Input):
    reportId: Text
    section: Literal["summary", "nextChecks"]
    claimIndex: int = Field(ge=0, lt=5)


class EventConclusion(BaseModel):
    direction: Literal["positive", "negative", "uncertain"] = "uncertain"
    horizon: str
    reasoning: str
    counterpoint: str
    expectation: str
    nextCheck: str


class EventAnalysis(BaseModel):
    revision: int
    evidenceVersion: str
    analyzedAt: UtcDatetime
    model: str
    reportId: str
    evidenceIds: list[str]
    changedFields: list[str]


class StoredEventAnalysis(EventAnalysis):
    conclusion: EventConclusion
    evidenceVersions: dict[str, str]


class FinancialEvent(EventConclusion):
    id: str
    title: str
    firstSeenAt: UtcDatetime
    lastSeenAt: UtcDatetime
    publishedAt: UtcDatetime
    nature: Nature
    evidence: list[EvidenceItem]
    instruments: list[str]
    topics: list[str] = Field(default_factory=list)
    thesisIds: list[str] = Field(default_factory=list)
    analysis: EventAnalysis | None = None
    analysisPending: bool = False


class StoredFinancialEvent(FinancialEvent):
    firstPublishedAt: UtcDatetime | None = None
    legacyEvidenceVersion: str | None = None


class Signal(BaseModel):
    id: str
    kind: Literal["price", "volume", "relative", "divergence", "probability", "thesis", "event", "derivative", "arbitrage"]
    title: str
    detail: str
    instruments: list[str]
    evidenceIds: list[str]


class Relationship(BaseModel):
    left: str
    right: str
    observations: int
    correlation: FiniteFloat | None
    window: str
    asOf: Date | None


class Analogue(BaseModel):
    date: Date
    assets: list[str]
    moves: list[FiniteFloat]
    similarity: FiniteFloat


class ThesisHypothesis(Input):
    text: Text
    status: ThesisStatus = "watch"
    indicators: list[Text] = Field(default_factory=list, max_length=12)
    invalidation: list[Text] = Field(default_factory=list, max_length=12)
    nextCheck: Text | None = None


class ThesisEvidence(Input):
    evidenceId: str = Field(min_length=1, max_length=80)
    reportId: Text | None = None
    stance: Stance
    note: Text | None = None


class CounterEvidenceRef(Input):
    reportId: Text
    hypothesisIndex: int = Field(ge=0, lt=12)
    matchIndex: int = Field(ge=0, lt=12)


class CounterEvidenceDecision(Input):
    source: CounterEvidenceRef
    disposition: Literal["confirmed", "dismissed", "deferred"]


class SavedCounterEvidenceDecision(CounterEvidenceDecision):
    hypothesisText: Text
    match: Claim


class ThesisDraft(Input):
    title: Text
    description: Text | None = None
    keywords: list[Text] = Field(default_factory=list, max_length=16)
    instruments: list[InstrumentId] = Field(default_factory=list, max_length=16)
    hypotheses: list[ThesisHypothesis] = Field(min_length=1, max_length=12)
    status: ThesisStatus = "watch"
    evidence: list[ThesisEvidence] = Field(default_factory=list, max_length=80)
    updateNote: Text | None = None


class Thesis(ThesisDraft):
    id: str
    revision: int
    createdAt: UtcDatetime
    updatedAt: UtcDatetime
    counterEvidenceDecisions: list[SavedCounterEvidenceDecision] = Field(default_factory=list)


class ThesisEdit(ThesisDraft):
    revision: int = Field(ge=1)
    counterEvidenceDecision: CounterEvidenceDecision | None = None


class HypothesisReview(BaseModel):
    hypothesisIndex: int = Field(ge=0, description="Zero-based position in the saved thesis revision.")
    text: str
    savedStatus: ThesisStatus
    supportEvidenceIds: list[str]
    invalidationMatches: list[Claim]
    nextCheck: str


class ThesisReview(BaseModel):
    thesisId: str
    title: str
    revision: int
    eventIds: list[str]
    evidenceIds: list[str]
    conclusion: str
    nextCheck: str | None
    hypothesisReviews: list[HypothesisReview] = Field(default_factory=list)


class ModelCooldown(BaseModel):
    until: UtcDatetime
    reason: AgentIssue


class ModelDiagnostic(BaseModel):
    status: ModelStatus
    model: str | None = None
    httpStatus: int | None = None
    cooldown: ModelCooldown | None = Field(default=None, exclude_if=lambda value: value is None)


class ReportStamp(BaseModel):
    id: str
    period: ResearchPeriod
    createdAt: UtcDatetime

    @computed_field
    @property
    def createdPhase(self) -> MarketPhase:
        """A manual report's requested scope can differ from its actual exchange session."""
        return equity_window(self.createdAt).phase


class StockSelection(BaseModel):
    evidenceId: str
    asOf: Date
    membersOf: list[str]
    checkedIndexes: list[str]
    periodEnd: Date | None
    availableAt: UtcDatetime | None
    profitPoints: int | None
    cashFlowPoints: int | None
    indexPoints: int
    score: int | None = Field(ge=0, le=100)


class ResearchReport(ReportStamp):
    stockSelections: dict[str, StockSelection] = Field(default_factory=dict)
    previousId: str | None
    taskId: str | None
    method: Literal["rules", "local_model"]
    model: str | None
    modelDiagnostic: ModelDiagnostic | None = None
    statusLabel: str
    focus: list[str]
    marks: list[MarketMark]
    changes: list[Change]
    evidence: list[EvidenceItem]
    sources: list[SourceMeta]
    events: list[FinancialEvent]
    signals: list[Signal]
    relationships: list[Relationship]
    analogues: list[Analogue]
    theses: list[ThesisReview]
    calendar: list[CalendarRelease]
    limitations: list[str]
    reading: Reading
    dailyStatusLabel: str | None = None
    freshnessCheckedAt: UtcDatetime | None = None


class ReportSummary(ReportStamp):
    headline: str
    method: Literal["rules", "local_model"]
    taskId: str | None
    modelDiagnostic: ModelDiagnostic | None


class PolymarketTracking(Input):
    mode: Literal["adjacent", "rolling_hour"] = "adjacent"
    marketEndUtc: UtcDatetime | None = None
    associationReason: Text | None = None


class MonitorDraft(Input):
    name: Text
    prompt: Text | None = None
    trigger: Trigger = "interval"
    intervalMinutes: int = Field(default=240, ge=15, le=10_080)
    period: ResearchPeriod = "intraday"
    instruments: list[InstrumentId] = Field(default_factory=list, max_length=12)
    conditionId: ConditionId | None = None
    probabilityOutcome: Text = "Yes"
    polymarketTracking: PolymarketTracking | None = None
    thresholdPp: FiniteFloat = Field(default=8, gt=0, le=100)
    thesisId: str | None = None
    notify: bool = False
    enabled: bool = True
    sourceClaim: ReportClaimRef | None = None


class Monitor(MonitorDraft):
    id: str
    revision: int
    nextRunAt: UtcDatetime
    lastRunAt: UtcDatetime | None = None
    lastSuccessAt: UtcDatetime | None = None
    retryCount: int = 0
    nextRetryAt: UtcDatetime | None = None
    lastError: str | None = None


class MonitorEdit(MonitorDraft):
    revision: int = Field(ge=1)


class PlanInput(Input):
    prompt: Text


class RunRequest(Input):
    period: ResearchPeriod = "intraday"


class NotificationDelivery(BaseModel):
    signalId: str
    channelId: str
    channel: str
    status: Literal["pending", "sent", "retry"]
    attempts: int
    nextAttemptAt: UtcDatetime | None
    sentAt: UtcDatetime | None


class RunRecord(BaseModel):
    id: str
    period: ResearchPeriod
    taskId: str | None
    startedAt: UtcDatetime
    completedAt: UtcDatetime | None = None
    status: Literal["running", "completed", "failed", "skipped"] = "running"
    reason: str | None = None
    retryAttempt: int = 0
    deliveries: list[NotificationDelivery] = Field(default_factory=list)


class StoredRun(RunRecord):
    monitorRevision: int | None = None
    scheduled: bool = False
    bootstrap: bool = False


class CalendarSubscriptionsEdit(Input):
    revision: str = Field(pattern=r"^[0-9a-f]{64}$")
    subscriptions: list[CalendarSubscription] = Field(max_length=4)


class SourceSettings(BaseModel):
    dataMode: Literal["demo", "live"]
    feedRoutes: dict[str, list[str]] = Field(description="Ordered feed identifiers by market. Keys and secrets are never included.")
    feedChoices: dict[str, list[str]] = Field(description="Available vendors for each locally editable feed.")
    feedOverrides: list[str] = Field(description="Feeds with a saved local order.")
    automatic: bool
    localModel: str | None
    modelConfigError: str | None = None
    notify: bool
    configured: list[str]
    credentials: list[CredentialProvider]
    calendarSubscriptions: list[CalendarSubscription]
    calendarSubscriptionsRevision: str
    instruments: list[str]
    unknownInstruments: list[str]
    conditionId: str | None
    statuses: list[SourceMeta]
    cpiStudySources: list[CpiSourceStatus]
    cpiProviders: list[str] = []


class WatchlistEntry(Input):
    instrumentId: InstrumentId


class ResearchQuery(Input):
    question: Text


class AgentTaskRequest(Input):
    question: Text
    maxRounds: int = Field(strict=True, default=10, ge=1, le=32)
    maxToolCalls: int = Field(strict=True, default=24, ge=1, le=96)
    priority: int = Field(strict=True, default=50, ge=0, le=100)
    maxRetries: int = Field(strict=True, default=2, ge=0, le=5)
    scopes: list[Literal["public", "portfolio"]] = Field(default_factory=lambda: ["public"], max_length=2)
    template: Literal["cross_asset"] | None = None


class AgentToolDefinition(BaseModel):
    name: str
    description: str
    inputSchema: dict[str, Any]
    readOnly: bool = True
    scopes: list[str] = Field(default_factory=lambda: ["public"])


class AgentTaskStep(BaseModel):
    round: int = Field(ge=1)
    tool: str
    requestedBy: Literal["model", "system"] = "model"
    arguments: dict[str, Any]
    status: Literal["ok", "error"]
    output: Any | None = None
    error: str | None = None
    evidenceIds: list[str] = Field(default_factory=list)
    durationMs: int = Field(ge=0)


class AgentRecoveredQuery(Input):
    tool: Literal["price_window", "relative_window", "risk_window", "volume_window", "macro_window",
                  "previous_observations", "compare_report"]
    arguments: dict[str, str | int]
    evidenceIds: list[str] = Field(min_length=1)
    fingerprint: str


class AgentRecovery(AgentRecoveredQuery):
    taskId: str
    additionalQueries: list[AgentRecoveredQuery] = Field(default_factory=list, max_length=95,
                                                        exclude_if=lambda value: not value)

    @property
    def queries(self) -> tuple[AgentRecoveredQuery, ...]:
        return (self, *self.additionalQueries)


class AgentOrigin(BaseModel):
    reportId: str
    reportAsOf: UtcDatetime | None = None
    articleVersions: list[ArticleReference] = Field(default_factory=list, max_length=4)
    asOf: UtcDatetime
    topic: str
    instruments: list[str]
    trigger: Literal["signal", "disclosure", "baseline", "follow_up"]
    reason: str
    evidenceIds: list[str] = Field(min_length=1)
    evidenceFingerprint: str | None = None
    recovery: AgentRecovery | None = None
    newEvidenceIds: list[str] = Field(default_factory=list)
    focusEvidenceIds: list[str] = Field(default_factory=list)
    volumeSignal: bool = False
    previousTaskId: str | None = None
    previousHeadline: str | None = None
    previousCheck: str | None = None


class AgentContrast(BaseModel):
    kind: Literal["relative_return", "filing", "macro_revision"]
    detail: str
    evidenceIds: list[str] = Field(min_length=2, max_length=2)


AgentDirection = Literal["higher", "lower", "unchanged"]


class AgentDirectionCheck(Input):
    evidenceId: str
    referenceValue: int = Field(strict=True, ge=0, le=1)
    direction: AgentDirection


class AgentReview(BaseModel):
    round: int = Field(ge=1)
    outcome: Literal["revise", "draft", "verified", "insufficient"]
    detail: str
    directionChecks: list[AgentDirectionCheck] = Field(default_factory=list, max_length=120,
                                                      exclude_if=lambda rows: not rows)


class AgentModelCall(BaseModel):
    """One request observed by Richman. Adapters may perform multiple internal turns."""

    attempt: int = Field(ge=1)
    round: int = Field(ge=1)
    phase: Literal["analysis", "challenge"]
    startedAt: UtcDatetime
    durationMs: int = Field(ge=0)
    outcome: Literal["tools", "final", "insufficient", "invalid", "timeout", "error"]
    httpStatus: int | None = None
    requestedModel: str | None = Field(default=None, max_length=120)
    reportedModel: str | None = Field(default=None, max_length=120)
    inputTokens: int | None = Field(default=None, ge=0)
    outputTokens: int | None = Field(default=None, ge=0)
    cacheReadTokens: int | None = Field(default=None, ge=0)
    cacheWriteTokens: int | None = Field(default=None, ge=0)
    estimatedUsd: FiniteFloat | None = Field(default=None, ge=0)


def _integer_period(value: Any) -> int:
    # Literal[1] alone accepts True and 1.0. Do not silently turn an invalid
    # model argument into an actionable date or an observation window.
    if type(value) is not int:
        raise ValueError("invalid_period")
    return value


IntegerPeriod = BeforeValidator(_integer_period)
AgentSessions = Annotated[Literal[1, 5, 20, 60], IntegerPeriod]


class AgentCondition(Input):
    evidenceId: str = Field(min_length=1, max_length=256)
    direction: AgentDirection
    sessions: AgentSessions | None = None
    targetDate: Date | None = None


AgentCheckResult = Literal["met", "missed", "pending", "revision", "incomparable", "unobserved"]


class AgentComparison(BaseModel):
    condition: AgentCondition
    result: AgentCheckResult
    observedId: str | None = None
    deltaId: str | None = None
    revisedInReportId: str | None = None
    observedInReportId: str | None = None
    fromSeries: bool = False


class AgentCheckedOutcome(BaseModel):
    sessions: AgentSessions | None = None
    taskId: str
    asOf: UtcDatetime
    kind: Literal["price", "macro", "probability", "derivative"]
    metric: str
    expected: AgentDirection
    observed: AgentDirection
    result: Literal["met", "missed"]


class AgentOutcomeWindow(BaseModel):
    inspected: int = Field(ge=0, le=24)
    items: list[AgentCheckedOutcome] = Field(max_length=24)


class AgentRetestRequest(Input):
    evidenceId: str = Field(min_length=1, max_length=256)
    test: Literal["repeat", "change"]


class AgentMetricCheck(Input):
    sourceTaskId: str
    sourceEvidenceId: str
    title: str
    value: FiniteFloat
    unit: str
    eventDate: Date
    referenceValue: int = Field(strict=True, ge=0, le=1)
    test: Literal["repeat", "change"]
    tool: Literal["price_window", "relative_window", "risk_window", "volume_window"]
    arguments: dict[str, str | int]
    methodKey: str
    status: Literal["pending", "continued", "changed", "unavailable", "incomparable"] = "pending"
    observedEvidenceId: str | None = None
    observedDate: Date | None = None
    observedValue: FiniteFloat | None = None


class AgentTracking(Input):
    condition: AgentCondition | None = None
    retest: AgentRetestRequest | None = Field(default=None, exclude_if=lambda value: value is None)
    verdict: Literal["initial", "supported", "challenged", "inconclusive"]
    watch: Literal["any", "price", "news", "fundamental", "macro", "probability", "derivative"]


class AgentAutomationPolicy(Input):
    revision: int = Field(strict=True, ge=0)
    paused: bool = Field(strict=True)
    allowAcp: bool = Field(strict=True)
    acpRoute: str | None = Field(default=None, pattern=r"^[0-9a-f]{64}$")


class AgentProbeRequest(Input):
    policy: AgentAutomationPolicy
    provider: Literal["local_model", "acp"]
    model: str
    reviewModel: str | None = Field(default=None, max_length=120)


class AgentProbeResult(BaseModel):
    verified: bool
    benchmarkCited: bool
    drawdownCited: bool
    challengePassed: bool
    model: str
    calls: list[AgentModelCall]
    toolCalls: int
    detail: str


class AgentFailure(BaseModel):
    code: AgentIssue
    httpStatus: int | None = None
    retryable: bool
    retryAfterSeconds: int = Field(default=0, ge=0, le=604800)


class AgentWebSource(Input):
    url: str = Field(max_length=1024)
    via: Literal["sitemap", "datacite", "openalex", "brave", "link", "revisit"]
    trust: Literal["publisher", "curated", "unknown", "same_origin"]
    result: Literal["matched", "rounded", "conflict", "unverified", "no_data", "unavailable", "blocked"]
    value: FiniteFloat | None = None
    digest: str | None = Field(default=None, pattern="^[0-9a-f]{64}$")
    format: Literal["csv", "json", "html"] | None = None


class AgentWebSearch(Input):
    strategy: Literal["datasets", "publications"]
    query: str = Field(max_length=200)
    searchedAt: UtcDatetime
    indexes: list[Literal["sitemap", "datacite", "openalex", "brave"]] = Field(max_length=4)
    candidates: list[AgentWebSource] = Field(max_length=8)


class AgentSourceCheck(Input):
    reportId: str
    topic: str
    sessionDate: Date
    checkedAt: UtcDatetime
    primary: str
    primaryValue: FiniteFloat
    unit: str
    alternate: str | None = None
    alternateValue: FiniteFloat | None = None
    tolerance: FiniteFloat = Field(ge=0)
    state: Literal["matched", "conflict", "unavailable", "unsupported"]
    gap: Literal["history", "single_source"]
    sessions: int = Field(ge=0, le=61)
    comparedSessions: int = Field(ge=0, le=61)
    divergentDates: list[Date] = Field(max_length=61)
    attempted: list[str] = Field(max_length=10)
    search: AgentWebSearch | None = Field(default=None, exclude_if=lambda value: value is None)
    reason: Literal["missing", "denied", "rate_limit", "timeout", "invalid", "unsupported"] | None = None


class AgentAutomationStatus(BaseModel):
    sourceChecks: list[AgentSourceCheck] = Field(default_factory=list, exclude_if=lambda values: not values)
    newsEnabled: bool = False
    policy: AgentAutomationPolicy
    state: Literal["read_only", "scheduler_off", "paused", "model_required", "acp_approval",
                   "waiting_report", "watching", "no_evidence", "degraded", "cooldown"]
    blockedUntil: UtcDatetime | None = None
    blockedReason: AgentIssue | None = None
    blockedPhase: Literal["analysis", "challenge"] | None = None
    model: str | None
    reviewModel: str | None = Field(default=None, max_length=120)
    provider: Literal["local_model", "acp"] | None
    lastScanAt: UtcDatetime | None
    lastReportId: str | None
    nextScanAt: UtcDatetime | None
    active: int
    pending: int
    tracked: int
    completed: int
    needsAttention: int
    awaitingEvidence: int = Field(default=0, ge=0)
    tokenLimit: int | None
    adminRequired: bool


AgentState = Literal["queued", "running", "completed", "failed", "needs_review", "cancelled"]
AgentTopicFilter = Literal["all", "follow_up", "challenged", "missed", "events", "retests", "waiting", "attention"]


class AgentEventWindow(BaseModel):
    """A host-scheduled observation after a public disclosure, not a causal attribution."""

    sourceTaskId: str
    sourceEvidenceId: str
    title: str
    availableAt: UtcDatetime
    entryDate: Date
    endDate: Date
    sessions: Annotated[Literal[1, 5], IntegerPeriod]
    status: Literal["pending", "observed", "missing"] = "pending"
    returnEvidenceId: str | None = None
    relativeEvidenceId: str | None = None


class AgentTopic(BaseModel):
    topic: str
    taskId: str
    asOf: UtcDatetime
    reason: str
    status: AgentState
    updates: int
    headline: str | None
    nextCheck: str | None
    tracking: AgentTracking | None
    previousTaskId: str | None
    previousHeadline: str | None
    issue: str | None
    checkResult: AgentCheckResult | None = None
    waitingForEvidence: bool = False
    eventWindows: list[AgentEventWindow] = Field(default_factory=list)
    metricChecks: list[AgentMetricCheck] = Field(default_factory=list, max_length=2, exclude_if=lambda rows: not rows)


class AgentTopicPage(BaseModel):
    reportId: str | None = None
    unverifiedOnPage: int = Field(default=0, ge=0, le=8)
    items: list[AgentTopic]
    total: int
    page: int
    pages: int
    filter: AgentTopicFilter
    history: str | None = None
    outcomes: AgentOutcomeWindow | None = None


class AgentArchiveCorrection(BaseModel):
    """A read-time restatement with references into the original task."""
    kind: Literal["price_window", "drawdown", "insufficient"]
    locations: list[str] = Field(min_length=1)
    text: str = Field(min_length=1)
    evidenceIds: list[str] = Field(min_length=1)


class AgentTaskResult(BaseModel):
    id: str
    createdAt: UtcDatetime
    question: str
    status: AgentState
    model: str | None = None
    reviewModel: str | None = Field(default=None, max_length=120)
    template: Literal["cross_asset"] | None = None
    priority: int = Field(default=50, ge=0, le=100)
    attempts: int = Field(default=0, ge=0)
    automaticRetries: int = Field(default=0, ge=0, le=5)
    nextRetryAt: UtcDatetime | None = None
    retryBlocked: Literal["invalid_archive", "superseded", "expired"] | None = None
    waitingForEvidence: bool = False
    eventWindows: list[AgentEventWindow] = Field(default_factory=list)
    metricChecks: list[AgentMetricCheck] = Field(default_factory=list, max_length=2, exclude_if=lambda rows: not rows)
    rounds: int = Field(ge=0)
    toolCalls: int = Field(ge=0)
    reading: Reading | None = None
    evidence: list[EvidenceItem] = Field(default_factory=list)
    # Index in the original task, supplied only for a compact finding whose inputs were omitted.
    evidenceNumbers: list[Annotated[int, Field(ge=1)]] = Field(default_factory=list, exclude_if=lambda value: not value)
    # Derived on full detail reads. Never part of an archived finding or an input to a model.
    archiveWarnings: list[str] = Field(default_factory=list, exclude_if=lambda value: not value)
    archiveCorrections: list[AgentArchiveCorrection] = Field(default_factory=list, exclude_if=lambda rows: not rows)
    steps: list[AgentTaskStep] = Field(default_factory=list)
    modelCalls: list[AgentModelCall] = Field(default_factory=list)
    origin: AgentOrigin | None = None
    reviews: list[AgentReview] = Field(default_factory=list)
    crossChecks: list[AgentContrast] = Field(default_factory=list)
    tracking: AgentTracking | None = None
    comparison: AgentComparison | None = None
    priorOutcomes: AgentOutcomeWindow | None = None
    failure: AgentFailure | None = None
    limitations: list[str] = Field(default_factory=list)


class AgentQueueMetrics(BaseModel):
    queued: int = Field(ge=0)
    running: int = Field(ge=0)
    completed: int = Field(ge=0)
    failed: int = Field(ge=0)
    needsReview: int = Field(ge=0)
    cancelled: int = Field(ge=0)
    total: int = Field(ge=0)
    activeWorkers: int = Field(ge=0)
    concurrency: int = Field(ge=1)
    oldestQueuedAt: UtcDatetime | None = None
    nextRetryAt: UtcDatetime | None = None
    updatedAt: UtcDatetime


class AgentQualityIssue(BaseModel):
    reason: Literal["waiting", "insufficient", "invalid_reply", "service", "review", "archive"]
    count: int = Field(ge=1)
    latestTaskId: str | None = None


class AgentFollowUp(BaseModel):
    topic: str
    taskId: str
    sourceTaskId: str
    sourceEvidenceId: str
    observedEvidenceId: str
    asOf: UtcDatetime
    metric: str
    referenceDirection: AgentDirection
    observedDirection: AgentDirection
    referenceValue: int | None = Field(default=None, ge=0, le=1)
    result: Literal["met", "missed", "continued", "changed"]


class AgentRunQuality(BaseModel):
    sampled: int = Field(ge=1, le=24)
    published: int = Field(ge=0)
    revised: int = Field(ge=0)
    checkedDirections: int = Field(ge=0)
    automaticRetries: int = Field(ge=0)
    issues: list[AgentQualityIssue]
    followUps: list[AgentFollowUp] = Field(default_factory=list, max_length=48)
    unverifiedFollowUps: int = Field(default=0, ge=0, le=48)
    calls: int = Field(ge=0)
    challengeCalls: int = Field(ge=0)
    invalidReplies: int = Field(ge=0)
    p50Ms: int | None = Field(default=None, ge=0)
    p95Ms: int | None = Field(default=None, ge=0)
    usageSamples: int = Field(ge=0)
    inputTokens: int | None = Field(default=None, ge=0)
    outputTokens: int | None = Field(default=None, ge=0)


class AgentTaskMonitor(BaseModel):
    metrics: AgentQueueMetrics
    quality: AgentRunQuality | None = Field(default=None, exclude_if=lambda value: value is None)
    automation: AgentAutomationStatus | None = None
    compact: bool = False
    topics: AgentTopicPage | None = None
    latestFinding: AgentTaskResult | None = None
    tasks: list[AgentTaskResult] = Field(default_factory=list, max_length=100)


WorkspaceTool = Literal["earnings_event_study", "price_replay", "macro_event_study", "correlation"]


class WorkspacePlan(BaseModel):
    kind: WorkspaceTool | Literal["evidence_review"]
    instruments: list[str]
    dataNeeds: list[str]
    horizon: int | None = None
    eventCount: int | None = None
    lookback: int | None = None
    series: str | None = None
    startDate: Date | None = None
    endDate: Date | None = None
    asOf: Date | None = None
    periodStart: Date | None = None
    periodEnd: Date | None = None
    metric: Literal["pearson_daily_returns", "directional_returns", "forward_returns", "event_returns", "net_margin", "fundamentals"] | None = None
    trigger: str | None = None
    windowDays: int | None = None
    comparePrevious: bool = False
    unsupportedReason: str | None = None


class EarningsWindow(BaseModel):
    evidenceId: str
    sessionDates: list[Date]
    baselineClose: FiniteFloat | None
    endClose: FiniteFloat | None
    returnRatio: FiniteFloat | None
    missingSessions: list[Date]


class ToolFinding(BaseModel):
    title: str
    text: str
    evidenceIds: list[str] = Field(default_factory=list)
    url: str | None = None
    tool: WorkspaceTool | None = None
    sampleCount: int | None = None
    earningsWindows: list[EarningsWindow] = Field(default_factory=list)
    numericClaims: list[Claim] = Field(default_factory=list)


class WorkspaceResult(BaseModel):
    id: str
    createdAt: UtcDatetime
    question: str
    reportId: str | None
    method: Literal["rules", "local_model"]
    reading: Reading
    evidence: list[EvidenceItem]
    tools: list[ToolFinding] = Field(default_factory=list)
    plan: WorkspacePlan | None = None
    limitations: list[str]


class AnswerSummary(BaseModel):
    id: str
    question: str
    headline: str
    createdAt: UtcDatetime
    method: Literal["rules", "local_model"]
    evidenceCount: int
    favorite: bool


class AnswerPage(BaseModel):
    items: list[AnswerSummary]
    hasMore: bool


class AnswerFavorite(Input):
    favorite: bool
