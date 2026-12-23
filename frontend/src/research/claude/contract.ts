export type Focus = 'weekReview' | 'nuclearSupply' | 'chipDivergence' | 'positionTurn' | 'ticDivergence' | 'capitalRotation' | 'capexCycle' | 'funding' | 'grid' | 'gridDemand' | 'etf' | 'reserves' | 'macroBrief' | 'curve' | 'realRates' | 'policy' | 'policyPath' | 'inflation' | 'positions' | 'positionRates' | 'flows' | 'quality' | 'cash' | 'balance' | 'profitBridge' | 'perShare' | 'workingCapital';

export interface PublicFact {
  label: string;
  value: number;
  unit: string;
  date: string;
  start: string | null;
  filed: string | null;
  source: string;
  url: string | null;
  basis: string;
}

export interface Packet {
  subject: string;
  focus: Focus;
  facts: PublicFact[];
  demo: boolean;
  purpose?: 'radar' | null;
}

export interface MonthUsage {
  month: string;
  limitUsd: number | null;
  estimatedUsd: number;
  reservedUsd: number;
  days: {
    day: string;
    requests: number;
    bytesRead: number;
    calls: number;
    successes: number;
    unpriced: number;
    reservedUsd: number;
    estimatedUsd: number;
  }[];
}

export interface ClaudeBudget {
  ledgerValid: boolean;
  month: MonthUsage | null;
  profile: 'direct' | 'local_gateway';
  configured: boolean;
  gatewayReachable: boolean | null;
  enabled: boolean;
  installed: boolean;
  model: string;
  callLimitUsd: number | null;
  dailyLimitUsd: number | null;
  reservedUsd: number;
  callsToday: number;
  successesToday: number;
  failedToday: number;
  pendingToday: number;
  estimatedTodayUsd: number;
  unpricedToday: number;
}

export interface Assessment { text: string; refs: string[] }

export interface RelatedReport {
  id: string;
  focus: Focus;
  createdAt: string;
  model: string;
  claims: {
    part: 'observation' | 'counterpoint' | 'nextCheck';
    original: Assessment;
    currentRefs: string[];
  }[];
}

export type OpportunityGap = 'timing' | 'conflict' | 'mechanism' | 'unmeasurable' | 'excluded' | 'tradeTerms' | 'quantified' | 'sameExplanation' | 'ideaFormat' | 'unsupportedTest';
export type Confirmation = 'crossZero' | 'outsideRange';
export interface Opportunity {
  confirmation?: Confirmation | null;
  hypothesis: string;
  expected: 'increase' | 'decrease';
  alternative: string;
}

interface CrossWatch {
  ref: string;
  trigger: 'increase' | 'decrease';
}

export interface IndexMove {
  start: string;
  end: string;
  sessions: number;
  soxPct: number;
  ndxPct: number;
  relativePp: number;
}
interface IndexPair { day: string; sox: number; ndx: number }
export interface LoadShape {
  windows: { through: string; earlierMWh: number; lastMWh: number }[];
  earlierPct: number;
  lastPct: number;
  shapePct: number;
  referenceMWh: number;
  position: 'above' | 'within' | 'below';
}
export interface RateHistory {
  asOf: string;
  retrievedAt: string;
  windows: {
    start: string;
    signal: string;
    yields: (number | null)[];
    entry: IndexPair;
    exit: IndexPair;
    changeBp: number | null;
    move: IndexMove | null;
  }[];
}

export interface WatchRange {
  registeredAt?: string | null;
  points: { date: string; value: number }[];
  low: number;
  high: number;
}
export interface CashColumn {
  end: string;
  income: number;
  depreciation: number;
  compensation: number;
  equity: number;
  receivables: number;
  inventories: number;
  payables: number;
  current: number;
  noncurrent: number;
  other: number;
  operatingCash: number;
}

export interface AgentTrace {
  watchRange?: WatchRange | null;
  priorRange?: WatchRange | null;
  crossWatch?: CrossWatch | null;
  crossUpdate?: (CrossWatch & { baseline: { date: string; value: number } }) | null;
  carried?: { topic: string; requestedAt: string }[];
  firstUpdate?: { date: string; value: number } | null;
  priorSeries?: {
    date: string;
    value: number;
    verdict: 'supports' | 'challenges' | 'unresolved';
    trigger: 'increase' | 'decrease' | 'change';
  }[];
  opportunity?: Opportunity | null;
  opportunityGap?: OpportunityGap | null;
  priorConfirmation?: Confirmation | null;
  priorExpectation?: Opportunity['expected'] | null;
  pendingGrid?: 'pjmForecast' | 'pjmRegion' | 'pjmWindow' | null;
  pursueRef?: string | null;
  pursueEvent?: string | null;
  proposedBy?: string | null;
  comparison: Assessment;
  verdict: 'supports' | 'challenges' | 'unresolved';
  watchRef: string;
  trigger: 'increase' | 'decrease' | 'change';
  steps: {
    tool: 'evidence' | 'previous' | 'web_fetch' | 'WebFetch' | 'trajectory' | 'sensitivity' | 'precedents';
    rateHistory?: RateHistory | null;
    officialDate?: string | null;
    cashColumn?: CashColumn | null;
    loadShape?: LoadShape | null;
    series?: {
      change: number;
      changeUnit: string;
      priorMedian: number;
      priorLow: number;
      priorHigh: number;
      sample: number;
      position: 'above' | 'below' | 'within' | 'short';
    } | null;
    topic: string;
    outcome: 'snapshot' | 'refreshed' | 'unchanged' | 'unavailable' | 'limited' | 'consulted' | 'queued';
    refs: string[];
  }[];
  evidence: { ref: string; topic: string; fact: PublicFact }[];
  turns: number | null;
  previousId: string | null;
  recoveryOf?: string | null;
  priorDate: string | null;
  recoveredTopic?: string | null;
}

export interface ClaudeResult {
  agent?: AgentTrace | null;
  id: string;
  createdAt: string;
  model: string;
  reading: { observation: Assessment; counterpoint: Assessment; nextCheck: Assessment };
  estimatedUsd: number | null;
  inputTokens: number | null;
  outputTokens: number | null;
  cached: boolean;
}

export interface PositionPoint {
  date: string;
  openInterest: number;
  managers: number;
  leveraged: number;
  sides: {
    managersLong: number;
    managersShort: number;
    leveragedLong: number;
    leveragedShort: number;
  } | null;
}

export interface FuturesSeries {
  name: string;
  contractCode: string;
  observations: PositionPoint[];
  breaks: string[];
}

export interface PositionWindow {
  start: string;
  end: string;
  tenYearBp: number | null;
  openInterestChange: number;
  managersChange: number;
  leveragedChange: number;
  managersSharePp: number;
  leveragedSharePp: number;
}

export interface SecurityFlow {
  name: string;
  netPurchases: number;
  holdings: number;
  valuationChange: number;
}

export interface TicMonth {
  month: string;
  categories: SecurityFlow[];
  segments: { name: string; code: string; categories: SecurityFlow[] }[];
}

interface WindowMove {
  through: string;
  twoYearBp: number;
  tenYearBp: number;
  spreadBp: number;
  realTenYearBp: number | null;
  compensationBp: number | null;
}

export interface MeetingWindow {
  decision: { dateOfStatement: string; lowerBp: number; upperBp: number; changeBp: number } | null;
  decisionRefreshable: boolean;
  decisionRetryAt: string | null;
  statementDate: string;
  statementUrl: string;
  baseDate: string;
  sameDay: WindowMove;
  afterFive: WindowMove | null;
  followingFive: WindowMove | null;
}

export interface EtfQuarter {
  end: string;
  issued: number;
  bonds: number;
  treasuries: number;
  municipals: number;
  corporates: number;
  equities: number;
  moneyFunds: number;
  other: number;
}

export interface AppleCashDelta {
  end: string;
  previousEnd: string;
  netIncome: number;
  operatingCashYtd: number;
  previousOperatingCashYtd: number;
  capexYtd: number;
  previousCapexYtd: number;
  operatingCash: number;
  capex: number;
  freeCash: number;
}

export interface AppleCash {
  quarter: number;
  url: string;
  previousUrl: string;
  current: AppleCashDelta;
  comparator: AppleCashDelta;
}

export interface MonthlyLevel {
  month: string;
  cpi: number | null;
  unemployment: number | null;
}

export interface ResearchPreview {
  monthlyHistory: MonthlyLevel[] | null;
  appleCash: AppleCash | null;
  etfHistory: EtfQuarter[] | null;
  meetingWindows: MeetingWindow[] | null;
  rateFetchedAt: string | null;
  realRateHistory: {
    sessionDate: string; nominalPct: number; realPct: number; compensationPct: number; connected: boolean;
  }[] | null;
  reserveHistory: {
    asOf: string; assets: number; reserves: number; treasury: number; repos: number; notes: number;
  }[] | null;
  rateHistory: {
    sessionDate: string;
    threeMonthPct: number | null;
    twoYearPct: number;
    fiveYearPct: number | null;
    tenYearPct: number;
    thirtyYearPct: number | null;
  }[] | null;
  flowHistory: TicMonth[] | null;
  positionHistory: FuturesSeries[] | null;
  positionWindows: PositionWindow[] | null;
  packet: Packet;
  provider: 'etf' | 'h41' | 'fred' | 'tips' | 'fomc' | 'treasury' | 'microsoft_ir' | 'apple_ir' | 'micron_ir' | 'nvidia_ir' | 'sec' | 'cftc' | 'tic' | 'local';
  packetId: string;
  prompt: string;
  instructions: string;
  question: string;
  promptBytes: number;
  companies: string[];
  feedState: 'empty' | 'refreshing' | 'ok' | 'unavailable';
  fetchedAt: string | null;
  checkedAt: string | null;
  previousSync: { fetchedAt: string; facts: PublicFact[] } | null;
  nextAttempt: string | null;
  refreshable: boolean;
  refreshId: string | null;
  eligible: boolean;
  notices: string[];
  budget: ClaudeBudget;
  publicUsage: {
    ledgerValid: boolean;
    minRequests: number;
    maxRequests: number;
    dailyLimit: number;
    requestsToday: number;
    sourceRequestsToday: number;
    pendingRequests: number;
    monthlyLimit: number | null;
    requestsThisMonth: number;
    pendingThisMonth: number;
    remaining: number;
    bodyBytesToday: number;
  };
  cached: ClaudeResult | null;
  related: RelatedReport[];
}

export interface SourceCard {
  provider: ResearchPreview['provider'];
  focus: Focus;
  subject: string;
  state: ResearchPreview['feedState'];
  availability: 'ready' | 'quota' | 'disabled' | 'cooldown';
  fetchedAt: string | null;
  checkedAt: string | null;
  nextAttempt: string | null;
  latestDates: string[];
  minRequests: number;
  maxRequests: number;
  requestsToday: number;
  bodyBytesToday: number;
}

export interface ArchivedReading {
  radarEventId: string | null;
  packet: Packet;
  result: ClaudeResult;
  receipt: {
    origin: 'recorded' | 'reconstructed';
    profile: 'direct' | 'local_gateway';
    configuredModel: string;
    callLimitUsd: number | null;
    periodLimitUsd?: number | null;
    prompt: string;
    instructions: string;
    responseSchema: string;
    promptSha256: string;
    cacheReadTokens: number | null;
    cacheWriteTokens: number | null;
    durationMs: number | null;
  } | null;
}
export interface ClaudeRecord extends Pick<ClaudeResult, 'id' | 'createdAt' | 'model' | 'estimatedUsd'> {
  subject: string;
  focus: Focus;
}

export interface BoardTopic {
  id: string;
  evidenceVersion: string | null;
  appleCash: AppleCash | null;
  packet: Packet;
  state: 'missing' | 'blocked' | 'reusable' | 'changed' | 'same_data' | 'available';
  reference: ClaudeRecord | null;
  relatedClaims: number;
  rolling: RollingStatement | null;
  feedState: ResearchPreview['feedState'];
  promptBytes: number | null;
  checkedAt: string | null;
}

export interface BoardSource extends SourceCard {
  topicIds: string[];
  refreshId: string | null;
}

export interface SyncReceipt {
  outcome: 'verified' | 'unchanged' | 'failed' | 'superseded';
  requests: number;
  bodyBytes: number;
}

export interface BoardPlan {
  sources: BoardSource[];
  remainingRequests: number | null;
  remainingCalls: number | null;
  modelAvailable: boolean;
  callLimitUsd: number | null;
}

export interface ResearchBoard {
  mcpChecks: Partial<Record<'macro' | 'capital' | 'earnings' | 'all', string>>;
  plan: BoardPlan | null;
  asOf: string;
  demo: boolean;
  consistent: boolean;
  topics: BoardTopic[];
}

interface CallTotals {
  calls: number;
  successes: number;
  unpriced: number;
  inputTokens: number | null;
  outputTokens: number | null;
  incompleteTokens: number;
  reservedUsd: number;
  estimatedUsd: number;
  overLimit: number;
}

export interface TopicUsage extends CallTotals {
  focus: Focus | null;
  outcome: 'saved' | 'expired' | 'pending' | 'timeout' | 'invalid' | 'citations' | 'login'
    | 'limit' | 'unavailable' | 'unreadable' | 'other';
  cacheReadTokens: number | null;
  cacheWriteTokens: number | null;
  incompleteCache: number;
}

export interface UsageDetail {
  month: string;
  models: (CallTotals & { model: string | null })[];
  topics: TopicUsage[];
  sources: { source: string; requests: number; bytesRead: number }[];
}

export interface CashConversion {
  quarter: string;
  prior: string;
  cash: number;
  profit: number;
  priorCash: number;
  priorProfit: number;
  operating: number;
  priorOperating: number;
  capex: number;
  priorCapex: number;
  principal: number | null;
  priorPrincipal: number | null;
  url: string | null;
  origin: 'snapshot' | 'archived' | 'imported' | 'extract' | 'unknown';
  operandRefs: string[];
  refs: string[];
}

export interface ResearchReview {
  radarEventId: string | null;
  nextInflation: {
    baseline: MonthlyLevel;
    observations: MonthlyLevel[];
    status: 'missing' | 'waiting' | 'complete';
  } | null;
  nextCurve: {
    originalPairs: ResearchPreview['realRateHistory'];
    followingPairs: ResearchPreview['realRateHistory'];
    anchor: string;
    status: 'waiting' | 'complete' | 'missing' | 'revised';
    observations: number;
    points: NonNullable<ResearchPreview['rateHistory']>;
    changes: PublicFact[];
  } | null;
  cashBaseline: CashConversion | null;
  nextQuarter: CashConversion | null;
  id: string;
  subject: string;
  focus: Focus;
  model: string;
  createdAt: string;
  observation: Assessment;
  counterpoint: Assessment;
  nextCheck: Assessment;
  evidence: 'changed' | 'unchanged' | 'unavailable';
  checks: {
    previous: PublicFact;
    previousRef: string;
    current: PublicFact | null;
    change: 'new_period' | 'revision' | 'metadata' | 'unchanged' | 'unmatched';
  }[];
}

export interface QuarterIncome {
  end: string;
  revenue: number;
  gross: number;
  operating: number;
  net: number;
}

export interface QuarterCash {
  operatingCash: number;
  purchases: number;
  principal: number | null;
  freeCash: number;
}

interface CashPair {
  basis: 'direct' | 'difference' | 'nvidia';
  baseUrl: string | null;
  current: QuarterCash;
  prior: QuarterCash;
}

export interface RollingStatement {
  current: QuarterIncome;
  prior: QuarterIncome;
  cash: CashPair | null;
  ends: string[];
  priorEnds: string[];
  imported: number;
  unknownOrigins: number;
}

export interface QuarterSeries {
  instrument: 'XNAS:AAPL' | 'XNAS:MSFT' | 'XNAS:NVDA' | 'XNAS:MU';
  anchor: string | null;
  continuous: boolean;
  annualConflict: boolean;
  remaining: number;
  rows: {
    period: string;
    imported: boolean | null;
    extracted: boolean;
    url: string;
    filed: string | null;
    collectedAt: string;
    current: QuarterIncome;
    prior: QuarterIncome;
    cash: CashPair | null;
  }[];
  gaps: {
    period: string;
    url: string | null;
    status: 'ready' | 'cooldown' | 'disabled' | 'quota' | 'invalid' | 'unlisted';
    nextAttempt: string | null;
  }[];
}

export interface ArchiveLimits {
  dailyRequests: number | null;
  monthlyRequests: number | null;
  callMicros: number | null;
  dailyMicros: number | null;
  monthlyMicros: number | null;
}

export interface LimitView {
  revision: string;
  limits: ArchiveLimits;
  server: ArchiveLimits;
  effective: ArchiveLimits;
  editable: boolean;
}
