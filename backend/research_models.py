from datetime import date as Date
from typing import Any, Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, FiniteFloat, StringConstraints, computed_field

from .credentials import CredentialProvider
from .market import MarketPhase, equity_window
from .models import SourceMeta, UtcDatetime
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
    kind: Literal["price", "news", "macro", "probability", "derivative", "fundamental", "calculation"]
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


class ModelDiagnostic(BaseModel):
    status: ModelStatus
    model: str | None = None
    httpStatus: int | None = None


class ReportStamp(BaseModel):
    id: str
    period: ResearchPeriod
    createdAt: UtcDatetime

    @computed_field
    @property
    def createdPhase(self) -> MarketPhase:
        """A manual report's requested scope can differ from its actual exchange session."""
        return equity_window(self.createdAt).phase


class ResearchReport(ReportStamp):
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
    maxRounds: int = Field(default=4, ge=1, le=8)
    maxToolCalls: int = Field(default=12, ge=1, le=24)
    priority: int = Field(default=50, ge=0, le=100)
    maxRetries: int = Field(default=2, ge=0, le=5)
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
    arguments: dict[str, Any]
    status: Literal["ok", "error"]
    output: Any | None = None
    error: str | None = None
    evidenceIds: list[str] = Field(default_factory=list)
    durationMs: int = Field(ge=0)


class AgentTaskResult(BaseModel):
    id: str
    createdAt: UtcDatetime
    question: str
    status: Literal["queued", "running", "completed", "failed", "needs_review", "cancelled"]
    model: str | None = None
    template: Literal["cross_asset"] | None = None
    priority: int = Field(default=50, ge=0, le=100)
    attempts: int = Field(default=0, ge=0)
    nextRetryAt: UtcDatetime | None = None
    rounds: int = Field(ge=0)
    toolCalls: int = Field(ge=0)
    reading: Reading | None = None
    evidence: list[EvidenceItem] = Field(default_factory=list)
    steps: list[AgentTaskStep] = Field(default_factory=list)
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


class AgentTaskMonitor(BaseModel):
    metrics: AgentQueueMetrics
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
