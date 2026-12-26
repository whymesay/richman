import type { DailyBar, EquityDirection, EquitySignal, ExtendedSession, SourceMeta } from '../stocks/contract';
import type { ArticleReference } from '../shared/newsArchive';

export type Period = 'premarket' | 'intraday' | 'close' | 'weekly';
export interface DailyHistory {
  source: 'alphapilot';
  market: 'us' | 'crypto';
  symbol: string;
  year: number;
  basis: 'unadjusted' | 'perpetual';
  bars: DailyBar[];
}
export interface FilingFact {
  item: string; start: string | null; end: string; span: string; value: number; unit: string;
}
export interface FinancialHistory {
  source: 'alphapilot'; symbol: string; year: number; asOf: string;
  filings: { cik: string; accession: string; form: string; availableAt: string; facts: FilingFact[] }[];
}
export interface IndexSnapshot {
  source: 'alphapilot'; index: 'sp500' | 'nasdaq100' | 'dowjones'; asOf: string; coverageStart: string;
  members: { symbol: string; since: string }[];
}
export type Trigger = 'interval' | 'premarket' | 'intraday' | 'close' | 'weekly' | 'probability' | 'signal';
export type Nature = 'official' | 'report' | 'rumor';
export type ThesisStatus = 'watch' | 'supported' | 'challenged' | 'invalidated';
export type Stance = 'support' | 'oppose' | 'unclassified';
export type Unit = 'percent' | 'pp' | 'points';
export type Method = 'rules' | 'local_model';
export interface ModelDiagnostic {
  status: 'ok' | 'not_configured' | 'invalid_config' | 'busy' | 'no_evidence' | 'connection_failed' | 'timeout' |
    'http_error' | 'invalid_json' | 'invalid_output' | 'invalid_citations';
  model: string | null;
  httpStatus: number | null;
  cooldown?: { until: string; reason: AgentIssue };
}

export interface ResearchMaterial {
  accession: string | null; form: string | null; filed: string | null; reportDate: string | null;
  financials: { label: string; value: number; unit: string; start: string | null; end: string; url: string;
    previousValue: number | null; previousStart: string | null; previousEnd: string | null }[];
  outlook: { period: string; comparisonPeriod: string | null; url: string;
    ranges: { label: string; basis: string; low: number; high: number; unit: string; approximate: boolean }[] } | null;
  excerpts: { label: string; text: string; url: string | null; archive?: ArticleReference | null }[];
  reportedFrom: string | null; reportedFromUrl: string | null;
}

export interface Evidence {
  id: string; kind: 'price' | 'volume' | 'news' | 'macro' | 'probability' | 'derivative' | 'fundamental' | 'calculation'; title: string; source: string;
  publishedAt: string | null; observedAt: string | null; eventDate: string | null; url: string | null;
  instruments: string[]; value: number | null; unit: string | null; detail: string | null; nature: Nature | null;
  filing: { field: string; start: string | null; end: string; filed: string; cik: string; accession: string; form: string; conceptUrl: string } | null;
  calculation: { formula: string; inputEvidenceIds: string[]; window: {
    startDate: string; endDate: string; firstSampleDate: string | null; lastSampleDate: string | null;
    sampleCount: number; sources: Record<string, string>; alignment: string;
    pairedReturns?: { sessionDate: string; leftReturn: number; rightReturn: number }[] | null;
  } | null } | null;
  polymarket: {
    conditionId: string; marketEndUtc: string | null; rulesText: string | null;
    association: { instruments: string[]; topic: string | null; reason: string; status: 'candidate' | 'confirmed' } | null;
  } | null;
  material: ResearchMaterial | null;
}

export interface Mark {
  id: string; name: string; category: 'equity' | 'crypto' | 'macro' | 'probability' | 'derivative'; value: number;
  unit: string; move: number | null; moveUnit: Unit; asOf: string | null; date: string | null; source: string;
  status: SourceMeta['status']; evidenceId: string; liquidity: string | null; quality: string | null;
  currentStatus: SourceMeta['status'] | null;
}

export interface NumericFact {
  subject: string;
  metric: 'gross_margin' | 'gross_margin_change' | 'net_margin' | 'daily_return' | 'weekly_return' | 'intraday_return' |
    'mean_event_return' | 'implied_probability' | 'probability_change' | 'btc_window_return';
  value: number; unit: '%' | 'pp'; startDate: string | null; endDate: string | null; startAt: string | null; endAt: string | null;
}
export interface Claim { text: string; evidenceIds: string[]; numericFact?: NumericFact | null }
export interface ReportClaimRef { reportId: string; section: 'summary' | 'nextChecks'; claimIndex: number }
export interface Reading { headline: string; summary: Claim[]; risks: Claim[]; nextChecks: Claim[]; pendingJudgments?: Claim[] }
export interface Change {
  id: string; name: string; delta: number; unit: Unit; previousValue: number; previousEvidenceId: string; evidenceId: string;
}

interface EventAnalysis {
  revision: number; evidenceVersion: string; analyzedAt: string; model: string; reportId: string;
  evidenceIds: string[]; changedFields: string[];
}

export interface FinancialEvent {
  id: string; title: string; firstSeenAt: string; lastSeenAt: string; publishedAt: string; nature: Nature;
  evidence: Evidence[]; instruments: string[]; topics: string[]; thesisIds: string[]; direction: 'positive' | 'negative' | 'uncertain';
  horizon: string; reasoning: string; counterpoint: string; expectation: string; nextCheck: string;
  analysis: EventAnalysis | null; analysisPending: boolean;
}

export interface Signal { id: string; kind: string; title: string; detail: string; instruments: string[]; evidenceIds: string[] }
export interface Relationship { left: string; right: string; observations: number; correlation: number | null; window: string; asOf: string | null }
export interface Analogue { date: string; assets: string[]; moves: number[]; similarity: number }
export interface CalendarRelease { id: string; title: string; date: string; scheduledAt: string | null; url: string; source: string; instruments: string[] }

export interface Hypothesis { text: string; status: ThesisStatus; indicators: string[]; invalidation: string[]; nextCheck: string | null }
export interface ThesisEvidence { evidenceId: string; reportId?: string | null; stance: Stance; note: string | null }
export interface CounterEvidenceRef { reportId: string; hypothesisIndex: number; matchIndex: number }
export interface CounterEvidenceDecision { source: CounterEvidenceRef; disposition: 'confirmed' | 'dismissed' | 'deferred' }
export interface SavedCounterEvidenceDecision extends CounterEvidenceDecision { hypothesisText: string; match: Claim }
export interface ThesisDraft {
  title: string; description: string | null; keywords: string[]; instruments: string[];
  hypotheses: Hypothesis[]; status: ThesisStatus; evidence: ThesisEvidence[]; updateNote: string | null;
}
export interface Thesis extends ThesisDraft {
  id: string; revision: number; createdAt: string; updatedAt: string; counterEvidenceDecisions: SavedCounterEvidenceDecision[];
}
interface HypothesisReview {
  hypothesisIndex: number;
  text: string;
  savedStatus: ThesisStatus;
  supportEvidenceIds: string[];
  invalidationMatches: Claim[];
  nextCheck: string;
}
export interface ThesisReview {
  thesisId: string; title: string; revision: number; eventIds: string[]; evidenceIds: string[]; conclusion: string; nextCheck: string | null;
  hypothesisReviews: HypothesisReview[];
}

interface ReportStamp {
  id: string; period: Period; createdAt: string; createdPhase: MarketSession['phase'];
}
export interface Report extends ReportStamp {
  stockSelections: Record<string, StockSelection>;
  previousId: string | null; taskId: string | null; method: Method; model: string | null;
  modelDiagnostic: ModelDiagnostic | null;
  statusLabel: string; focus: string[]; marks: Mark[]; changes: Change[]; evidence: Evidence[]; sources: SourceMeta[];
  events: FinancialEvent[]; signals: Signal[]; relationships: Relationship[]; analogues: Analogue[]; theses: ThesisReview[];
  calendar: CalendarRelease[]; limitations: string[]; reading: Reading;
  dailyStatusLabel: string | null; freshnessCheckedAt: string | null;
}
export interface ResearchStatus {
  reportId: string | null; runningPeriod: Period | null; freshnessCheckedAt: string; markStatuses: Record<string, Mark['status']>;
}
export interface ReportSummary extends ReportStamp {
  headline: string; method: Method; taskId: string | null;
  modelDiagnostic: ModelDiagnostic | null;
}

export interface PolymarketTracking {
  mode?: 'adjacent' | 'rolling_hour'; marketEndUtc?: string | null; associationReason?: string | null;
}

export interface MonitorDraft {
  name: string; prompt: string | null; trigger: Trigger; intervalMinutes: number; period: Period; instruments: string[];
  conditionId: string | null; probabilityOutcome: string; thresholdPp: number; thesisId: string | null; notify: boolean; enabled: boolean;
  sourceClaim?: ReportClaimRef | null;
  polymarketTracking?: PolymarketTracking | null;
}
export interface MonitorSchedule {
  automatic: boolean;
  asOf: string;
  upcoming: string[];
}
export interface Monitor extends MonitorDraft {
  id: string; revision: number; nextRunAt: string; lastRunAt: string | null; lastSuccessAt: string | null;
  retryCount: number; nextRetryAt: string | null; lastError: string | null;
}
export interface Run {
  id: string; period: Period; taskId: string | null; startedAt: string; completedAt: string | null;
  status: 'running' | 'completed' | 'failed' | 'skipped'; reason: string | null;
  retryAttempt: number;
  deliveries: { signalId: string; channelId: string; channel: string; status: 'pending' | 'sent' | 'retry'; attempts: number;
    nextAttemptAt: string | null; sentAt: string | null }[];
}
export type CredentialProvider = 'alpaca' | 'massive' | 'alpha_vantage' | 'finnhub' | 'fred' | 'gdelt_cloud' | 'skewtape' | 'openai' | 'local_model';
export interface CalendarSubscription { name: string; url: string; instruments: string[] }
export interface FeedOrderEdit { vendors: string[] | null; previous: string[] | null }
export interface IntegrationField {
  env: string;
  value: string | null;
  source: 'default' | 'settings' | 'environment';
  secret: boolean;
}
export interface Integrations {
  revision: string;
  fields: Record<string, IntegrationField>;
}
export interface IntegrationEdit {
  revision: string;
  changes: Record<string, string | null>;
}
export interface Settings {
  dataMode: 'demo' | 'live';
  feedRoutes: Record<string, string[]>;
  feedChoices: Record<string, string[]>;
  feedOverrides: string[];
  automatic: boolean; localModel: string | null; modelConfigError: string | null; notify: boolean; configured: string[];
  credentials: CredentialProvider[];
  calendarSubscriptions: CalendarSubscription[];
  calendarSubscriptionsRevision: string;
  instruments: string[]; unknownInstruments: string[]; conditionId: string | null; statuses: SourceMeta[];
  cpiStudySources: CpiSourceStatus[]; cpiProviders: string[];
}
export interface MarketSession {
  dataMode: 'live' | 'demo';
  phase: Exclude<Period, 'weekly'>; extended: ExtendedSession | null;
  asOf: string; isOpen: boolean; opensAt: string; closesAt: string; nextOpen: string; lastClose: string;
  previousSessionClose: string; nextChangeAt: string;
}
export type FxCurrency = 'CNY' | 'HKD' | 'EUR' | 'JPY' | 'GBP';
export interface FxReference {
  base: 'USD'; quote: FxCurrency; source: 'frankfurter' | 'alpha_vantage' | 'demo' | 'none';
  status: 'fresh' | 'stale' | 'unavailable'; fetchedAt: string | null;
  points: { day: string; rate: number }[];
}
export interface ArchivedChart {
  reportId: string; snapshotId: string; instrumentId: string; source: string; bars: DailyBar[];
}
export interface MacroSeries { id: string; title: string; unit: string; url: string; observations: { date: string; value: number; vintageDate: string }[] }
export interface MacroData { latestVintageDate: string; macro: MacroSeries[]; calendar: CalendarRelease[]; statuses: SourceMeta[] }
type WorkspaceTool = 'earnings_event_study' | 'price_replay' | 'macro_event_study' | 'correlation';
export interface AnswerSummary {
  id: string; createdAt: string; question: string; headline: string;
  method: Method; evidenceCount: number; favorite: boolean;
}
export interface AnswerPage { items: AnswerSummary[]; hasMore: boolean }
interface WorkspacePlan {
  kind: WorkspaceTool | 'evidence_review'; instruments: string[]; dataNeeds: string[];
  horizon: number | null; eventCount: number | null; lookback: number | null; series: string | null;
  startDate: string | null; endDate: string | null;
  asOf: string | null; periodStart: string | null; periodEnd: string | null;
  metric: 'pearson_daily_returns' | 'directional_returns' | 'forward_returns' | 'event_returns' | 'net_margin' | 'fundamentals' | null;
  trigger: string | null; windowDays: number | null; comparePrevious: boolean; unsupportedReason: string | null;
}
interface EarningsWindow {
  evidenceId: string; sessionDates: string[]; baselineClose: number | null; endClose: number | null;
  returnRatio: number | null; missingSessions: string[];
}
export interface WorkspaceResult { id: string; createdAt: string; question: string; reportId: string | null; method: Method; reading: Reading; evidence: Evidence[];
  tools: { title: string; text: string; evidenceIds: string[]; url: string | null; tool: WorkspaceTool | null;
    sampleCount: number | null; earningsWindows: EarningsWindow[]; numericClaims?: Claim[] }[];
  plan: WorkspacePlan | null; limitations: string[] }

export interface AgentTaskStep {
  requestedBy: 'model' | 'system';
  round: number; tool: string; arguments: Record<string, unknown>; status: 'ok' | 'error'; output: unknown;
  error: string | null; evidenceIds: string[]; durationMs: number;
}
export interface AgentRecoveredQuery {
  tool: 'price_window' | 'relative_window' | 'risk_window' | 'volume_window' | 'macro_window' | 'previous_observations' | 'compare_report';
  arguments: Record<string, string | number>; evidenceIds: string[]; fingerprint: string;
}
export interface AgentOrigin {
  volumeSignal: boolean;
  evidenceFingerprint: string | null;
  reportAsOf: string | null; articleVersions: ArticleReference[];
  recovery: (AgentRecoveredQuery & { taskId: string; additionalQueries?: AgentRecoveredQuery[] }) | null;
  reportId: string; asOf: string; topic: string; instruments: string[];
  trigger: 'signal' | 'disclosure' | 'baseline' | 'follow_up';
  reason: string; evidenceIds: string[]; newEvidenceIds: string[]; focusEvidenceIds: string[];
  previousTaskId: string | null; previousHeadline: string | null; previousCheck: string | null;
}
export interface AgentCondition {
  evidenceId: string; direction: 'higher' | 'lower' | 'unchanged';
  sessions: 1 | 5 | 20 | 60 | null; targetDate: string | null;
}
export interface AgentOutcomeWindow {
  inspected: number;
  items: {
    taskId: string; asOf: string; kind: 'price' | 'macro' | 'probability' | 'derivative'; metric: string;
    sessions: AgentCondition['sessions'];
    expected: AgentCondition['direction']; observed: AgentCondition['direction']; result: 'met' | 'missed';
  }[];
}
export interface AgentComparison {
  condition: AgentCondition; result: 'met' | 'missed' | 'pending' | 'revision' | 'incomparable' | 'unobserved';
  fromSeries: boolean;
  observedId: string | null; deltaId: string | null;
  revisedInReportId: string | null; observedInReportId: string | null;
}
export interface AgentMetricCheck {
  sourceTaskId: string; sourceEvidenceId: string; title: string; value: number; unit: string;
  eventDate: string; referenceValue: 0 | 1; test: 'repeat' | 'change';
  tool: 'price_window' | 'relative_window' | 'risk_window' | 'volume_window';
  arguments: Record<string, string | number>; methodKey: string;
  status: 'pending' | 'continued' | 'changed' | 'unavailable' | 'incomparable';
  observedEvidenceId: string | null; observedDate: string | null; observedValue: number | null;
}
export interface AgentTracking {
  condition: AgentCondition | null;
  retest?: { evidenceId: string; test: 'repeat' | 'change' };
  verdict: 'initial' | 'supported' | 'challenged' | 'inconclusive';
  watch: 'any' | 'price' | 'news' | 'fundamental' | 'macro' | 'probability' | 'derivative';
}
export interface AgentReview {
  round: number; outcome: 'revise' | 'draft' | 'verified' | 'insufficient'; detail: string;
  directionChecks?: { evidenceId: string; referenceValue: number; direction: AgentCondition['direction'] }[];
}
export interface AgentModelCall {
  attempt: number; round: number; phase: 'analysis' | 'challenge'; startedAt: string; durationMs: number;
  outcome: 'tools' | 'final' | 'insufficient' | 'invalid' | 'timeout' | 'error';
  httpStatus: number | null; requestedModel: string | null; reportedModel: string | null; inputTokens: number | null; outputTokens: number | null;
  cacheReadTokens: number | null; cacheWriteTokens: number | null; estimatedUsd: number | null;
}
export interface AgentAutomationPolicy { revision: number; paused: boolean; allowAcp: boolean; acpRoute: string | null }
export interface AgentProbeResult {
  verified: boolean; benchmarkCited: boolean; drawdownCited: boolean; challengePassed: boolean;
  model: string; calls: AgentModelCall[]; toolCalls: number; detail: string;
}
export type AgentIssue = 'credentials' | 'configuration' | 'rate_limit' | 'timeout' | 'unavailable';
export interface AgentWebSource {
  url: string; via: 'sitemap' | 'datacite' | 'openalex' | 'brave' | 'link' | 'revisit';
  trust: 'publisher' | 'curated' | 'unknown' | 'same_origin';
  result: 'matched' | 'rounded' | 'conflict' | 'unverified' | 'no_data' | 'unavailable' | 'blocked';
  value: number | null; digest: string | null; format: 'csv' | 'json' | 'html' | null;
}
export interface AgentWebSearch {
  strategy: 'datasets' | 'publications'; query: string; searchedAt: string;
  indexes: Exclude<AgentWebSource['via'], 'link' | 'revisit'>[]; candidates: AgentWebSource[];
}
export interface AgentSourceCheck {
  search?: AgentWebSearch;
  reportId: string; topic: string; sessionDate: string; checkedAt: string;
  primary: string; primaryValue: number; unit: string; alternate: string | null; alternateValue: number | null;
  tolerance: number; state: 'matched' | 'conflict' | 'unavailable' | 'unsupported';
  gap: 'history' | 'single_source'; sessions: number; attempted: string[]; comparedSessions: number; divergentDates: string[];
  reason: 'missing' | 'denied' | 'rate_limit' | 'timeout' | 'invalid' | 'unsupported' | null;
}
export interface AgentAutomationStatus {
  sourceChecks?: AgentSourceCheck[];
  newsEnabled: boolean;
  policy: AgentAutomationPolicy;
  state: 'read_only' | 'scheduler_off' | 'paused' | 'model_required' | 'acp_approval' |
    'waiting_report' | 'watching' | 'no_evidence' | 'degraded' | 'cooldown';
  blockedUntil: string | null; blockedReason: AgentIssue | null; blockedPhase: 'analysis' | 'challenge' | null;
  model: string | null; reviewModel: string | null; provider: 'local_model' | 'acp' | null;
  lastScanAt: string | null; lastReportId: string | null; nextScanAt: string | null;
  active: number; pending: number; tracked: number; completed: number; needsAttention: number; awaitingEvidence: number;
  tokenLimit: number | null; adminRequired: boolean;
}
export interface AgentEventWindow {
  sourceTaskId: string; sourceEvidenceId: string; title: string; availableAt: string;
  entryDate: string; endDate: string; sessions: 1 | 5; status: 'pending' | 'observed' | 'missing';
  returnEvidenceId: string | null; relativeEvidenceId: string | null;
}
export interface AgentTaskResult {
  reviewModel: string | null;
  evidenceNumbers?: number[];
  archiveWarnings?: string[];
  archiveCorrections?: {
    kind: 'price_window' | 'drawdown' | 'insufficient'; locations: string[]; text: string; evidenceIds: string[];
  }[];
  eventWindows: AgentEventWindow[];
  metricChecks?: AgentMetricCheck[];
  crossChecks: { kind: 'relative_return' | 'filing' | 'macro_revision'; detail: string; evidenceIds: string[] }[];
  automaticRetries: number;
  waitingForEvidence: boolean;
  modelCalls: AgentModelCall[];
  retryBlocked: 'invalid_archive' | 'superseded' | 'expired' | null;
  comparison: AgentComparison | null;
  priorOutcomes: AgentOutcomeWindow | null;
  failure: { code: AgentIssue; httpStatus: number | null; retryable: boolean; retryAfterSeconds: number } | null;
  origin: AgentOrigin | null; reviews: AgentReview[]; tracking: AgentTracking | null;
  id: string; createdAt: string; question: string; status: 'queued' | 'running' | 'completed' | 'failed' | 'needs_review' | 'cancelled'; model: string | null;
  template: 'cross_asset' | null; priority: number; attempts: number; nextRetryAt: string | null; rounds: number; toolCalls: number; reading: Reading | null; evidence: Evidence[]; steps: AgentTaskStep[]; limitations: string[];
}
export interface AgentQueueMetrics {
  queued: number; running: number; completed: number; failed: number; needsReview: number; cancelled: number; total: number;
  activeWorkers: number; concurrency: number; oldestQueuedAt: string | null; nextRetryAt: string | null; updatedAt: string;
}
export interface AgentTopic {
  eventWindows: AgentEventWindow[];
  metricChecks?: AgentMetricCheck[];
  topic: string; taskId: string; asOf: string; reason: string; status: AgentTaskResult['status']; updates: number;
  headline: string | null; nextCheck: string | null; tracking: AgentTracking | null;
  previousTaskId: string | null; previousHeadline: string | null; issue: string | null;
  checkResult: AgentComparison['result'] | null; waitingForEvidence: boolean;
}
export type AgentTopicFilter = 'all' | 'follow_up' | 'challenged' | 'missed' | 'events' | 'retests' | 'waiting' | 'attention';
export interface AgentTopicPage {
  reportId: string | null; unverifiedOnPage: number;
  outcomes: AgentOutcomeWindow | null;
  items: AgentTopic[]; total: number; page: number; pages: number; filter: AgentTopicFilter; history: string | null;
}
export interface AgentQualityIssue {
  reason: 'waiting' | 'insufficient' | 'invalid_reply' | 'service' | 'review' | 'archive';
  count: number; latestTaskId: string | null;
}
export interface AgentFollowUp {
  topic: string; taskId: string; sourceTaskId: string; sourceEvidenceId: string; observedEvidenceId: string;
  asOf: string; metric: string; referenceValue: number | null;
  referenceDirection: AgentCondition['direction']; observedDirection: AgentCondition['direction'];
  result: 'met' | 'missed' | 'continued' | 'changed';
}
export interface AgentRunQuality {
  followUps: AgentFollowUp[]; unverifiedFollowUps: number;
  sampled: number; published: number; revised: number; checkedDirections: number; automaticRetries: number;
  issues: AgentQualityIssue[]; calls: number; challengeCalls: number; invalidReplies: number;
  p50Ms: number | null; p95Ms: number | null; usageSamples: number; inputTokens: number | null; outputTokens: number | null;
}
export interface AgentTaskMonitor {
  quality?: AgentRunQuality;
  automation: AgentAutomationStatus | null; metrics: AgentQueueMetrics; tasks: AgentTaskResult[];
  compact: boolean; topics: AgentTopicPage | null; latestFinding: AgentTaskResult | null;
}

export type ExecutionRule = 'next_open' | 'first_quote' | 'specified_close';
export type SimulationUnavailableReason = 'quote_missing' | 'open_missing' | 'open_invalid' | 'close_unavailable';

export interface PredictionDraft {
  instrumentId: string; horizon: number; direction: 'bullish' | 'bearish'; probability: number;
  signalType: string; modelVersion: string; evidenceIds: string[]; invalidationConditions: string[];
  evidenceReportId: string | null; sourceClaim: ReportClaimRef | null; judgment: string | null;
  feeBpsPerSide?: number;
  executionRule?: ExecutionRule; executionCloseDate?: string | null;
}
export interface Prediction extends PredictionDraft {
  id: string; predictionType: 'direction'; createdAt: string; baselineDate: string; baselineClose: number; source: string; benchmarkId: string | null;
  feeBpsPerSide: number;
  window: { firstDate: string; firstOpenAt: string; endDate: string; endAt: string } | null;
  executionRule: ExecutionRule; executionCloseDate: string | null; executionCloseAt: string | null;
}
export interface Evaluation {
  entryDate: string; entryAt: string; entryClose: number; endDate: string; endAt: string; endClose: number;
  returnRatio: number; relativeReturnRatio: number | null; maxAdverseExcursionRatio: number; hit: boolean; brierScore: number;
}
interface Calibration { lowerProbability: number; upperProbability: number; sampleCount: number; meanProbability: number | null; hitRate: number | null }
export interface Metrics {
  sampleCount: number; evaluatedCount: number; benchmarkCount: number; hitRate: number | null;
  meanRelativeReturnRatio: number | null; meanMaxAdverseExcursionRatio: number | null; brierScore: number | null; calibration: Calibration[];
}
export interface PredictionStats extends Metrics { bySignalType: Record<string, Metrics>; byModelVersion: Record<string, Metrics> }
interface PredictionSimulation {
  entryPrice: number; grossReturnRatio: number; feeRatio: number; netReturnRatio: number;
  entryAt: string | null; entryEvidenceId: string | null;
}
export interface PredictionRecord {
  prediction: Prediction;
  evaluation: (Omit<Evaluation, 'maxAdverseExcursionRatio'> & {
    maxAdverseExcursionRatio: number | null;
    simulation: PredictionSimulation | null; simulationUnavailableReason: SimulationUnavailableReason | null;
  }) | null;
  status: 'pending' | 'missing_history' | 'source_changed' | 'baseline_revised' | 'unscorable' | 'awaiting_evaluation' | 'evaluated';
}
export interface Lab {
  predictions: PredictionRecord[]; statistics: PredictionStats; demoStatistics: PredictionStats;
}
interface ReplayMetrics {
  sampleCount: number; hitRate: number | null; meanDirectionalReturnRatio: number | null;
  meanNetDirectionalReturnRatio: number | null; meanNetLongReturnRatio: number | null; meanExcessReturnRatio: number | null;
}
interface BacktestSample {
  signalStartDate: string; signalDate: string; retrospective: boolean; direction: PredictionDraft['direction'];
  entryDate: string; entryAt: string; entryClose: number; endDate: string; endAt: string; endClose: number;
  returnRatio: number; maxAdverseExcursionRatio: number; hit: boolean;
  directionalReturnRatio: number; feeRatio: number; netDirectionalReturnRatio: number; netLongReturnRatio: number; excessReturnRatio: number;
}
export interface EquityPoint {
  sessionDate: string; strategy: number; benchmark: number; drawdownRatio: number; entrySignalDate: string | null;
}
interface StrategyWindow {
  startDate: string | null; endDate: string | null; tradeCount: number; retrospectiveCount: number; overlapCount: number;
  depletedOn: string | null; netReturnRatio: number | null; maxDrawdownRatio: number | null;
  benchmarkReturnRatio: number | null; benchmarkMaxDrawdownRatio: number | null; excessReturnRatio: number | null;
  equityCurve: EquityPoint[];
}
export interface Backtest extends ReplayMetrics {
  instrumentId: string; source: string; horizon: number; lookback: number; rule: string; limitations: string[];
  lastSessionDate: string | null; feeBpsPerSide: number;
  meanMaxAdverseExcursionRatio: number | null; pointInTime: ReplayMetrics; retrospective: ReplayMetrics;
  samples: BacktestSample[];
  strategy: {
    splitDate: string | null; crossingCount: number; pointInTimeOnly: boolean;
    full: StrategyWindow; inSample: StrategyWindow; outOfSample: StrategyWindow;
  };
}
export interface EventStudy { instrumentId: string; source: string; horizon: number; candidateCount: number;
  sampleCount: number; meanReturnRatio: number | null; limitations: string[];
  samples: { title: string; evidenceId: string; availableAt: string; entryDate: string; endDate: string; returnRatio: number }[];
  exclusions: { title: string; evidenceId: string; availableAt: string; entryDate: string | null; endDate: string | null;
    reason: 'missing_sessions' | 'calendar_unavailable'; missingSessions: string[] }[] }
export interface CpiSourceStatus extends SourceMeta {
  missingSessions: number | null; pendingDue: number; lastAttemptAt: string | null; nextAttemptAt: string | null;
  errorCode: string | null; coverageStart: string | null; coverageEnd: string | null;
}
export interface CpiSync { status: 'synced' | 'busy' | 'throttled' | 'offline'; sources: CpiSourceStatus[] }
export type CpiHorizon = 0 | 1 | 5;
export type CpiSurprise = 'hot' | 'inline' | 'cool';
export interface CpiStudyRequest {
  asOf: string | null; startMonth: string; endMonth: string | null; rolling36?: boolean;
  mode: 'strict_archive' | 'as_operated' | 'exploratory';
  metric: 'headline_mom' | 'headline_yoy' | 'core_mom' | 'core_yoy';
  expectationKind: 'consensus' | 'nowcast'; provider: string;
}
export interface CpiEvidence {
  id: string; source: string; sourceUrl: string; rawHash: string; quality: string;
  knownAt: string | null; capturedAt: string; publishedAt: string | null; vintageDate: string | null;
  timePrecision: string; valuePp: number | null; evidenceNote: string; missingReason: string | null;
}
export interface CpiSummary {
  horizon: CpiHorizon; medianSoxxReturnRatio: number | null; medianQqqReturnRatio: number | null;
  medianExcessReturnRatio: number | null; wins: number; winRate: number | null;
  nReady: number; nPending: number; nMissingQuote: number; nMissingActual: number; nMissingExpectation: number;
  winRateLow: number | null; winRateHigh: number | null;
  walkForward: { nEvaluated: number; minHistory: number; meanAbsoluteErrorRatio: number | null } | null;
}
export interface CpiSample {
  referenceMonth: string; releasedAt: string; url: string; sessionDates: string[];
  actual: CpiEvidence | null; expectation: CpiEvidence | null; revisions: CpiEvidence[]; vintage: CpiEvidence | null;
  surprisePp: number | null; surpriseClass: CpiSurprise | null; missingReason: string | null;
  calendarNotes: { title: string; source: string; url: string; reportId: string; archivedAt: string; scheduledAt: string | null }[];
  windows: { horizon: CpiHorizon; baseDate: string; targetDate: string; status: 'pending' | 'missing_quote' | 'ready';
    reason: string | null; quoteEvidence: string[] }[];
  returns: { horizon: CpiHorizon; soxxReturnRatio: number; qqqReturnRatio: number; excessReturnRatio: number }[];
}
export interface CpiStudy extends Omit<CpiStudyRequest, 'rolling36'> {
  asOf: string; endMonth: string; priceBasis: 'historical_adjusted_event_study'; studyType: 'event_reaction';
  expectedSamples: number; samples: CpiSample[]; summaries: CpiSummary[];
  groupSummaries: { surpriseClass: CpiSurprise; summaries: CpiSummary[] }[];
  coverage: { nActual: number; nExpectation: number; nEligible: number; missingMonths: string[]; exclusions: Record<string, number> };
  pendingReleases: { referenceMonth: string; scheduledAt: string | null; url: string }[];
  excludedReleases: { referenceMonth: string; reason: string; url: string }[];
  missingQuoteMonths: string[];
  sources: CpiSourceStatus[];
}
export interface Position { instrumentId: string; quantity: number; entryPrice: number | null; sector: string; leverage: number; thesisId: string | null }
export interface PositionImportRow {
  before: Position | null; after: Position; currency: string; action: 'add' | 'update' | 'unchanged';
}
export interface PositionImportPreview { revision: number; rows: PositionImportRow[] }
export interface PositionOperation {
  id: string; instrumentId: string; recordedAt: string;
  kind: 'create' | 'edit' | 'import' | 'remove' | 'buy' | 'sell';
  currency: string | null; before: Position | null; after: Position | null;
  quantity: number | null; price: number | null; fee: number | null;
  realizedPnl: number | null; note: string | null;
}
export interface OperationPage { items: PositionOperation[]; nextCursor: string | null }
export interface PositionAnalysis extends Position {
  verifiedClose: boolean;
  status: 'fresh' | 'stale' | 'demo' | 'missing'; source: string | null; currency: string | null; priceDate: string | null;
  priceAt: string | null;
  close: number | null; marketValue: number | null; unrealizedPnl: number | null; unrealizedReturnRatio: number | null;
  day: { pnl: number; returnRatio: number; contributionRatio: number | null } | null;
}
export interface CurrencyAnalysis {
  marketValue: number; pricedPositionCount: number; stalePositionCount: number; oldestPriceAt: string; latestPriceAt: string;
  sectorExposures: Record<string, { marketValue: number; weightRatio: number }>;
  dailyAttributions: { startAt: string; endAt: string; positionCount: number; pnl: number; returnRatio: number;
    benchmarkReturnRatio: number | null; relativeReturnRatio: number | null; bySector: Record<string, { pnl: number; contributionRatio: number }> }[];
  scenarioImpacts: Record<string, { pnl: number; returnRatio: number }>;
}
export interface Portfolio {
  positions: Position[]; calendar: CalendarRelease[]; events: FinancialEvent[];
  revision: number; operations: OperationPage; realizedByCurrency: Record<string, number>;
  freshnessCheckedAt: string;
  analysis: { positions: PositionAnalysis[]; byCurrency: Record<string, CurrencyAnalysis>; demoByCurrency: Record<string, CurrencyAnalysis>; missingPositionCount: number;
    demoPositionCount: number; leveragedPositionCount: number; benchmarkId: string | null; limitations: string[];
    correlations: { instrumentId: string; otherInstrumentId: string; otherIsBenchmark: boolean; sampleCount: number; correlation: number | null }[];
    scenarioDefinitions: { id: string; label: string; rateShockBps: number | null }[] };
}

export type AutopilotActionKind = 'consider_buy' | 'consider_reduce' | 'hold' | 'watch' | 'review';
export type AutopilotRiskProfile = 'defensive' | 'balanced' | 'growth';
export type AutopilotBaseCurrency = 'USD' | 'CNY' | 'HKD' | 'EUR' | 'JPY' | 'GBP';
export interface AutopilotPreferences {
  revision: number; riskProfile: AutopilotRiskProfile; baseCurrency: AutopilotBaseCurrency; maxPositionWeightPct: number;
  buyThresholdPct: number; reduceThresholdPct: number; notifyBrowser: boolean;
}
export interface AutopilotAction {
  id: string; instrumentId: string; symbol: string; name: string; action: AutopilotActionKind;
  confidence: 'low' | 'medium' | 'high'; horizon: '1m' | '1y'; score: number; headline: string;
  rationale: string; invalidation: string; evidenceIds: string[]; reportEvidenceIds: string[]; asOf: string | null;
  dataStatus: 'fresh' | 'stale' | 'demo' | 'missing'; positionWeightPct: number | null; positionCapPct: number;
  return1mPct: number | null; return1yPct: number | null; trend: 'up' | 'down' | 'mixed' | 'unknown';
}
export interface AutopilotNotification {
  id: string; level: 'priority' | 'attention' | 'info'; kind: 'price' | 'thesis' | 'calendar' | 'data';
  title: string; detail: string; instrumentIds: string[]; action: string; dueAt: string | null; evidenceIds: string[];
}
export interface AutopilotThesis {
  thesisId: string; title: string; status: ThesisStatus; action: 'maintain' | 'increase_review' | 'reduce_risk' | 'rebuild';
  summary: string; nextCheck: string | null; instrumentIds: string[]; evidenceIds: string[];
}
export interface AutopilotFxRate {
  quote: AutopilotBaseCurrency; rate: number; day: string; source: 'frankfurter' | 'alpha_vantage' | 'demo'; status: 'fresh' | 'stale';
}
export interface AutopilotCheckpoint {
  horizon: '1m' | '1y'; dueAt: string; title: string; checklist: string[];
}
export interface AutopilotPortfolio {
  baseCurrency: AutopilotBaseCurrency; marketValue: number | null; dayStartAt: string | null; dayEndAt: string | null;
  dayPnl: number | null; dayReturnRatio: number | null; unrealizedPnl: number | null;
  unrealizedReturnRatio: number | null; positionCount: number; pricedPositionCount: number;
  stalePositionCount: number; missingPositionCount: number; fxMissingPositionCount: number;
  riskMarketValue: number; riskCoverageRatio: number | null; riskPositionCount: number;
  fxStatus: 'fresh' | 'mixed' | 'missing' | 'demo'; fxRates: AutopilotFxRate[]; fxMissingCurrencies: string[];
  concentration: { instrumentId: string; weightRatio: number }[]; positionWeights: Record<string, number>; limitations: string[];
}
export interface AutopilotDashboard {
  reportResearch: AgentTopicPage | null;
  automatic: boolean;
  generatedAt: string; asOf: string; dataMode: 'demo' | 'live'; reportId: string | null; reportPeriod: Period | null;
  method: Method; freshness: 'fresh' | 'mixed' | 'stale' | 'missing'; portfolio: AutopilotPortfolio;
  preferences: AutopilotPreferences;
  actions: AutopilotAction[]; notifications: AutopilotNotification[]; theses: AutopilotThesis[];
  checkpoints: AutopilotCheckpoint[]; limitations: string[];
}
export interface AutopilotPushRegistration {
  registered: boolean; failed: boolean;
}

export interface AutopilotPushConfig {
  keepSubscription: boolean;
  enabled: boolean; publicKey: string | null; subscribed: boolean; subscriptionCount: number; failedCount: number;
  lastSentAt: string | null; lastError: string | null; updatedAt: string | null;
}

export interface AutopilotPushSendResult {
  sent: number; removed: number;
}

export interface AutopilotPushCleanupResult {
  removed: number; subscriptionCount: number;
}

export interface RiskMember {
  windowStart: string;
  availableSessions: number;
  dailyReturnsPct: number[] | null;
  instrumentId: string;
  source: string;
  snapshotId: string;
  priceDate: string;
  stale: boolean;
  weightPct: number | null;
  contributionPct: number | null;
  volatilityPct: number | null;
  cmf20: number | null;
  weakDayContributionPp: number | null;
}

export interface RiskDay {
  sessionDate: string;
  changePct: number | null;
  drawdownPct: number;
  weakDay: boolean;
}

export interface CpiReaction {
  referenceMonth: string;
  releasedAt: string;
  sourceUrl: string | null;
  baseDate: string;
  dayZero: string;
  returnD0Pct: number;
  returnD5Pct: number | null;
  largestMover: string;
  contributionPp: number;
}

interface FactorSlope {
  per10Bp: number;
  omitOneMin: number | null;
  omitOneMax: number | null;
}

export interface RateCheckpoint {
  sessionDate: string;
  nominalPct: number;
  realPct: number;
  paired: number;
  issue: 'short_history' | 'flat' | 'collinear' | null;
  fit: {
    start: string;
    through: string;
    interceptPp: number;
    realPer10Bp: number;
    compensationPer10Bp: number;
    rSquared: number;
    realRangeBp: [number, number];
    compensationRangeBp: [number, number];
  } | null;
}

export interface RiskGroup {
  alignedSessions: number;
  rateCheckpoints: RateCheckpoint[];
  rateFactors: {
    paired: number;
    start: string | null;
    end: string | null;
    issue: 'short_history' | 'flat' | 'collinear' | null;
    factorCorrelation: number | null;
    rSquared: number | null;
    real: FactorSlope | null;
    compensation: FactorSlope | null;
  } | null;
  fomcReactions: {
    sourceUrl: string;
    baseDate: string;
    dayZero: string;
    dayFive: string | null;
    returnD0Pct: number;
    returnD5Pct: number | null;
    decision: { dateOfStatement: string; lowerBp: number; upperBp: number; changeBp: number } | null;
    afterD0Pct: number | null;
    twoYearD0Bp: number | null;
    twoYearD5Bp: number | null;
    tenYearD0Bp: number | null;
    tenYearD5Bp: number | null;
    largestMover: string;
    contributionPp: number;
  }[];
  rateExposure: {
    paired: number;
    start: string | null;
    end: string | null;
    correlation: number | null;
    slopePpPer10Bp: number | null;
    largestMoves: { start: string; end: string; moveBp: number; groupReturnPct: number }[];
  } | null;
  cpiReactions: CpiReaction[];
  assetClass: 'equity' | 'crypto';
  currency: string;
  demo: boolean;
  members: RiskMember[];
  issue: 'short_history' | 'dates_mismatch' | null;
  start: string | null;
  end: string | null;
  marketValue: number | null;
  volatilityPct: number | null;
  maxDrawdownPct: number | null;
  worstDay: string | null;
  worstReturnPct: number | null;
  peakDate: string | null;
  troughDate: string | null;
  recoveryDate: string | null;
  weakDayMeanPct: number | null;
  path: RiskDay[] | null;
}

export interface TradeFlow {
  currency: string;
  instrumentId: string;
  trades: number;
  bought: number;
  sold: number;
  fees: number;
  netInvested: number;
}

export interface RiskReview {
  publicSources: {
    source: 'treasury' | 'tips' | 'fomc';
    state: 'ok' | 'empty' | 'unavailable' | 'refreshing';
    through: string | null;
    fetchedAt: string | null;
    observations: number;
  }[];
  asOf: string;
  revision: number;
  sessions: number;
  groups: RiskGroup[];
  missing: string[];
  leveraged: string[];
  flowSince: string;
  flows: TradeFlow[];
}

export interface StockSelection {
  evidenceId: string;
  asOf: string;
  membersOf: string[];
  checkedIndexes: string[];
  periodEnd: string | null;
  availableAt: string | null;
  profitPoints: number | null;
  cashFlowPoints: number | null;
  indexPoints: number;
  score: number | null;
}

export interface OpinionAnchor {
  snapshotId: string;
  source: string;
  currency: string;
  signal: EquitySignal;
}

export interface OpinionEdit {
  snapshotId?: string | null;
  demo: boolean;
  revision: number;
  direction: Exclude<EquityDirection, 'neutral'> | null;
  note: string | null;
}

export interface EquityOpinion extends Omit<OpinionEdit, 'snapshotId'> {
  anchor: OpinionAnchor | null;
  instrumentId: string;
  recordedAt: string;
}

export interface OpinionBook {
  demo: boolean;
  readOnly: boolean;
  entries: EquityOpinion[];
}

export interface ScreenerRow {
  signal: EquitySignal | null;
  selection: StockSelection | null;
  cmf5: number | null;
  cmf20: number | null;
  instrumentId: string;
  symbol: string;
  name: string;
  assetClass: 'equity' | 'crypto';
  currency: string;
  closeHistory: { sessionDate: string; close: number }[];
  sessionDate: string | null;
  source: string | null;
  status: 'fresh' | 'stale' | 'unavailable';
  return1Pct: number | null;
  return5Pct: number | null;
  return20Pct: number | null;
  relative20Pp: number | null;
  benchmarkId: string | null;
  relativeVolume20: number | null;
  rsi14: number | null;
  aboveSma50: boolean | null;
  evidenceId: string | null;
}

export interface Screener {
  reportId: string | null;
  reportCreatedAt: string | null;
  freshnessCheckedAt: string;
  rows: ScreenerRow[];
}

export type EarningsProvider = 'issuer' | 'alpha_vantage:earnings' | 'finnhub:earnings' | 'massive:benzinga';

export interface EarningsCalendarRow {
  comparison: {
    epsSurprisePct: number | null;
    revenueSurprisePct: number | null;
    epsRevisionPct: number | null;
    revenueRevisionPct: number | null;
  };
  id: string;
  instrumentId: string;
  symbol: string;
  date: string;
  scheduledTime: string | null;
  confirmed: boolean;
  fiscalYear: number | null;
  fiscalPeriod: string | null;
  fiscalDateEnding?: string | null;
  currency: string | null;
  epsMethod: string | null;
  estimatedEps: number | null;
  estimatedRevenue: number | null;
  actualEps: number | null;
  actualRevenue: number | null;
  vendorUpdatedAt: string | null;
  source: EarningsProvider | 'demo';
  sourceUrl: string | null;
  confirmationUrl?: string | null;
  actualAvailableAt: string | null;
  estimate: EarningsEstimate | null;
  estimateHistory: EarningsEstimate[];
}

interface EarningsEstimate { capturedAt: string; eps: number | null; revenue: number | null }

export interface EarningsCalendar {
  status: 'not_configured' | 'ok' | 'access_denied' | 'rate_limited' | 'unavailable' | 'demo';
  checkedAt: string | null;
  rows: EarningsCalendarRow[];
  sources?: { source: EarningsProvider; checkedAt: string | null; status: EarningsCalendar['status'] }[];
}

interface EarningsStudyEvent {
  id: string;
  instrumentId: string;
  reportDate: string;
  actualAvailableAt: string;
  fiscalYear: number | null;
  fiscalPeriod: string | null;
  epsMethod: string | null;
  currency: string | null;
  actualEps: number;
  estimateEps: number | null;
  estimateCapturedAt: string | null;
  actualSourceUrl: string | null;
  estimateSourceUrl: string | null;
  demo: boolean;
}

interface EarningsStudyGroup {
  sampleCount: number;
  hitRate: number | null;
  meanDirectionalReturnRatio: number | null;
  meanReturnRatio: number | null;
  meanNetDirectionalReturnRatio: number | null;
  meanNetLongReturnRatio: number | null;
  meanExcessReturnRatio: number | null;
}

export interface EarningsSurpriseStudy {
  instrumentId: string;
  source: string | null;
  lastSessionDate: string | null;
  horizon: number;
  splitDate: string;
  feeBpsPerSide: number;
  candidateCount: number;
  training: EarningsStudyGroup;
  holdout: EarningsStudyGroup;
  samples: {
    event: EarningsStudyEvent;
    partition: 'training' | 'holdout';
    surpriseRatio: number;
    direction: 'bullish' | 'bearish';
    entryDate: string;
    endDate: string;
    entryAt: string;
    endAt: string;
    entryOpen: number;
    endClose: number;
    returnRatio: number;
    directionalReturnRatio: number;
    feeRatio: number;
    netDirectionalReturnRatio: number;
    netLongReturnRatio: number;
    excessReturnRatio: number;
    hit: boolean;
  }[];
  exclusions: {
    eventId: string;
    reportDate: string;
    fiscalYear: number | null;
    fiscalPeriod: string | null;
    reason: string;
    missingSessions: string[];
  }[];
  limitations: string[];
}

export interface ArticleVersion {
  id: string;
  version: string;
  capturedAt: string;
  publishedAt: string;
  url: string;
  title: string;
  publisher: string;
  author: string;
  summary: string;
  origin: 'feed' | 'page' | 'metadata';
  sources: string[];
  instruments: string[];
  state: 'pending' | 'ready' | 'retry' | 'failed' | 'fetching';
  attempts: number;
  issue: string | null;
  nextAttemptAt: string | null;
  current: boolean;
  prioritized: boolean;
}

export interface ArticleDetail extends ArticleVersion {
  body: string;
  versions: string[];
}

export interface ArticlePage {
  enabled: boolean;
  aihotEnabled: boolean;
  items: ArticleVersion[];
  hasMore: boolean;
  dailyLimit: number;
  requests: number;
  stats: {
    counts: Record<ArticleVersion['state'], number>;
    withBody: number;
    versions: number;
    blockedHosts: number;
    virtualDns: number;
  };
}

export interface RetrySummary {
  queued: number;
  skipped: number;
}

export type AddressCheck = ArticleReference & {
  result: 'public' | 'virtual_dns' | 'blocked_host' | 'unavailable' | 'skipped';
};

export interface AddressReview {
  checkedAt: string;
  items: AddressCheck[];
}
