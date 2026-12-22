import type { CashColumn, WatchRange, LoadShape, RateHistory, IndexMove, OpportunityGap, Opportunity, PositionPoint, AgentTrace, PublicFact, AppleCash, CashConversion, ClaudeResult, MeetingWindow, Packet } from '../claude/contract';

export interface LocalShares {
  checkedAt: string;
  matched: string[];
  unavailable: number;
  shares: { symbol: string; currency: string; priceDate: string; weight: number; leverageAdjusted: number }[];
}

export interface Policy {
  desktop: 'off' | 'private' | 'summary';
  paused: boolean;
  dailyCalls: number | null;
  dailyRequests: number;
  gridHours: 3 | 4 | 6 | 8 | 12;
  webMode: 'shared' | 'priority' | 'off';
  reviewHours: 0 | 1 | 4 | 12 | 24;
  revision: string;
}
export interface AssessmentSummary {
  status: 'challenged' | 'conflict' | 'supported' | 'pending';
  supporting: number;
  challenging: number;
  undecided: number;
  updatedAt: string;
  headline: string;
  evidence: string;
  nextCheck: string;
}

export interface Notice {
  id: string;
  updatedAt: string;
  title: string;
  state: string;
  priority: boolean;
  early: 'statement' | 'publication' | 'forecast' | 'observed' | 'withdrawn' | 'matched' | 'missed' | 'review' | null;
  brief: {
    watch: {
      watchRange?: WatchRange | null;
      baseline: PublicFact;
      trigger: AgentTrace['trigger'];
      supplement: string | null;
      sourceName: string | null;
      nextCheck: string | null;
      awaiting: NonNullable<Mission['sourceRequest']>[];
    } | null;
    assessment: AssessmentSummary | null;
    direction: Lead['direction'];
    symbols: string[];
    evidence: string;
    condition: string;
    invalidation: string;
    actualModel: string | null;
    review: (Pick<ClaudeResult, 'id' | 'createdAt'> & Pick<ClaudeResult['reading'], 'nextCheck' | 'counterpoint'> & {
      opportunity: Opportunity | null;
      opportunityGap?: OpportunityGap | null;
      recoveredTopic: string | null;
      verdict: AgentTrace['verdict'] | null; comparison: string | null; watchLabel: string | null;
    }) | null;
  } | null;
}
export interface Inbox {
  pulse: {
    state: 'starting' | 'running' | 'monitoring' | 'late' | 'issue';
    lastScan: string | null;
    gatewayReachable: boolean | null;
    gatewaySince: string | null;
    sharedEstimatedUsd: number;
    sharedUnpriced: number;
    sharedCalls: number;
  } | null;
  systemNotifications: boolean;
  enabled: boolean;
  paused: boolean;
  unread: number;
  latest: Notice[];
}
export interface LoadWindow {
  hours: number;
  demandMWh: number;
  forecastMWh: number;
  surprisePct: number;
  sameWeekdayPct: number | null;
  baselinePct: number | null;
  thresholdPp: number | null;
  weeks: number;
  alignedHours: number;
  direction: 'high' | 'low' | 'flat';
}
export interface LoadSignal {
  through: string;
  state: 'stale' | 'incomplete' | 'normal' | 'watch' | 'persistent';
  direction: LoadWindow['direction'];
  windows: LoadWindow[];
  sourceUrl: string;
}
export interface Outlook {
  capturedAt: string;
  endAt: string;
  forecastMWh: number;
  usualForecastMWh: number;
  usualDemandMWh: number;
  weeks: number;
  changePct: number;
  thresholdPct: number;
  alignedHours: number;
  direction: 'low' | 'high' | 'flat';
}

export interface Lead {
  weeklyReports?: {
    topic: 'chipDivergence' | 'positions' | 'reserves';
    report: string;
    verdict: AgentTrace['verdict'];
  }[] | null;
  policyFunding?: {
    publishedAt: string;
    quotes: { day: string; twoYearPct: number; sofr: number; iorb: number }[];
  } | null;
  linkedResearch: { marketReport: string; reserveReport: string } | null;
  family: string;
  topic: string;
  category: 'market' | 'grid' | 'earnings' | 'rates' | 'flows' | 'headline';
  level: 'watch' | 'priority';
  direction: 'opportunity' | 'risk' | 'mixed';
  title: string;
  observation: string;
  observedAt: string;
  expiresAt: string;
  chain: string[];
  opportunity: string;
  alternative: string;
  invalidation: string;
  horizon: string;
  symbols: string[];
  sourceName: string;
  sourceUrl: string | null;
  packet: Packet | null;
  appleCash: AppleCash | null;
  outlook: Outlook | null;
  tailWindow: Funding | null;
}
export interface LoadPair {
  through: string;
  domMWh: number;
  restMWh: number;
}

export interface PairedLoad {
  hours: 3 | 6;
  current: LoadPair;
  weeks: LoadPair[];
}

export interface FollowUp {
  netPurchases?: number | null;
  strength: { move: IndexMove; realBp: number; state: 'strength' | 'weakness' | 'relative' | 'unconfirmed' } | null;
  reportPair: { original: string; review: string } | null;
  demandWindows: [DemandWatch['windows'][number], DemandWatch['windows'][number]] | null;
  pairedLoad: PairedLoad | null;
  relatedEventId: string | null;
  kind: string;
  through: string;
  recordedAt: string;
  title: string;
  text: string;
  outcome: 'support' | 'challenge' | 'mixed';
  source: string;
  sourceUrl: string | null;
}
export interface CycleRow {
  symbol: 'MSFT' | 'NVDA' | 'MU';
  end: string;
  prior: string;
  filed: string;
  revenueGrowth: number;
  cashToProfit: number;
  priorCashToProfit: number;
  spendGrowth: number | null;
  cashBurden: number | null;
  priorCashBurden: number | null;
  remainingCash: number | null;
  priorRemainingCash: number | null;
  url: string | null;
}
export interface BalanceCheck {
  conversion: { sales: number; marginGap: number; previousGap: number; receivablesPct: number; inventoryPct: number };
  growth: {
    capturedAt: string;
    previousUrl: string;
    previousFiled: string;
    imported: boolean | null;
    extracted: boolean;
    sales: number;
    previousSales: number;
    salesGrowthPct: number;
    receivablesGrowthPct: number;
    spreadPp: number;
  } | null;
  symbol: CycleRow['symbol'];
  end: string;
  base: string;
  filed: string;
  capturedAt: string;
  url: string | null;
  adjacent: boolean;
  cashLessIncome: number;
  receivables: number;
  priorReceivables: number;
  inventories: number;
  priorInventories: number;
  strippedCoverage: number;
  priorStrippedCoverage: number;
  assets: number;
  obligations: number;
  priorAssets: number;
  priorObligations: number;
}
export interface PartialForecast {
  bounds: { highMax: number; lowMax: number; required: number; neutralMWh: number };
  through: string;
  fetchedAt: string;
  matched: number;
  missing: string[];
  demandMWh: number;
  forecastMWh: number;
  deviationPct: number;
}
export type { IndexMove } from '../claude/contract';
export interface MarketReview {
  baseDate: string;
  firstDate: string;
  fifthDate: string;
  lastEligible: string;
  dates: { day: string; sox: number; ndx: number }[];
  before: IndexMove | null;
  first: IndexMove | null;
  fifth: IndexMove | null;
  revised: boolean;
  capturedAt: string | null;
}
interface ChipRate {
  day: string;
  real: number;
}

export interface ChipRates {
  capturedAt: string;
  week: ChipRate;
  previous: ChipRate;
  end: ChipRate;
  due: string;
  weekBp: number;
  dayBp: number;
}

export interface RadarEvent {
  policyReversal?: {
    baseDate: string;
    basePct: number;
    endDate: string;
    endPct: number;
    revised: boolean;
    points: { day: string; nominalPct: number; realPct: number; gapBp: number; beforeDiscovery: boolean }[];
  } | null;
  supplyContext: {
    eventId: string;
    through: string;
    energyMwh: number;
    medianMwh: number;
    deviationPct: number;
    weatherDelta: number;
  } | null;
  strengthPlan: {
    reportId: string;
    registeredAt: string;
    baseline: { day: string; sox: number; ndx: number };
    real: number;
    due: string;
    final: string;
  } | null;
  chipRates: ChipRates | null;
  reserveFunding: {
    capturedAt: string;
    start: Funding['points'][number];
    end: Funding['points'][number];
  } | null;
  marketReview: MarketReview | null;
  positionContext: {
    capturedAt: string;
    fetchedAt: string;
    scheduledAt: string;
    first: IndexMove;
    second: IndexMove;
  } | null;
  collectionPlan: {
    reportId: string;
    registeredAt: string;
    end: string;
    sales: number;
    receivables: number;
    cashAfterSpend: number;
  } | null;
  micronTiming: MicronTiming | null;
  earlyDemand: EarlyDemand | null;
  partialForecast: PartialForecast | null;
  linkedStudyId: string | null;
  sensitivity: Sensitivity | null;
  treasuryPlan?: {
    reportId: string; registeredAt: string; first: string; nextMonth: string; quarterEnd: string;
    monthly: [number, number, number]; etfAnnualRate: number;
  } | null;
  etfDebt?: {
    previous: string; current: string; filed: string;
    debtChange: number; treasuryChange: number; exTreasuryChange: number;
    municipalChange: number; corporateForeignChange: number; reversal: boolean;
  } | null;
  flowSplit: {
    retrievedAt: string;
    reversal: boolean;
    months: { month: string; total: number[]; official: number[] }[];
  } | null;
  rotationBasis: {
    retrievedAt: string;
    capturedAt: string;
    rows: { sessionDate: string; nominalPct: number; realPct: number; compensationPct: number; connected: boolean }[];
  } | null;
  powerBaseline: { capturedAt: string; lastRetrievedAt: string; rows: CycleRow[] } | null;
  assessment: AssessmentSummary | null;
  positionReview: {
    contractCode: string;
    capturedAt: string;
    before: PositionPoint;
    initial: PositionPoint;
    subsequent: PositionPoint;
  } | null;
  balances: BalanceCheck[];
  cycle: CycleRow[] | null;
  linkedStep: {
    id: string;
    level: 'watch' | 'priority';
    openedAt: string;
    observedAt: string;
    observation: string;
    checks: string[];
  } | null;
  id: string;
  openedAt: string;
  updatedAt: string;
  validUntil: string;
  closedAt: string | null;
  reason: string | null;
  seen: boolean;
  lead: Lead;
  modelState: string;
  result: ClaudeResult | null;
  checks: FollowUp[];
  ledgerEstimateUsd: number | null;
  cash: CashConversion | null;
}
export interface Usage {
  calls: number;
  requests: number;
  remainingRequests: number;
  plan: { weeklyFor: string | null; flexibleLeft: number; released: number; nextRelease: string | null };
  sharedRequests: number;
  sharedLimit: number;
  sharedReservedUsd: number;
  sharedLimitUsd: number | null;
  perCallUsd: number | null;
  modelRoom: number | null;
  sharedEstimatedUsd: number;
  sharedUnpriced: number;
  sharedCalls: number;
  sharedInputTokens: number | null;
  sharedOutputTokens: number | null;
  incompleteTokens: number;
  sharedMonthUsd: number | null;
  sharedMonthLimitUsd: number | null;
  configuredModel: string | null;
  gatewayReady: boolean;
  gatewayReachable: boolean | null;
  estimatedUsd: number;
  unpriced: number;
  reservedUsd: number;
}
export interface Feed {
  release?: { series?: string | null; periodEnd: string; plannedAt: string } | null;
  key: string;
  name: string;
  group: string;
  state: string;
  checkedAt: string | null;
  fetchedAt: string | null;
  dueAt: string | null;
  items: number | null;
}
export interface Headline {
  title: string;
  url: string;
  at: string;
  updatedOnly: boolean;
  source: string;
}
export interface WeatherPeriod {
  through: string;
  demandMWh: number | null;
  stationCount: number;
  repeated: boolean;
}
export interface WeatherCheck {
  context: {
    current: WeatherPeriod;
    yesterday: WeatherPeriod;
    weeks: WeatherPeriod[];
    dailyPct: number | null;
    weeklyPct: number | null;
    weeklyDepartureC: number | null;
    commonStations: string[];
    pairedWeeks: number;
    archivedFrom: string | null;
  } | null;
  through: string;
  hours: number;
  sourceUrl: string;
  state: 'milder' | 'stronger' | 'mixed';
  medianC: number;
  stations: { station: string; name: string; currentC: number; previousC: number; departureChangeC: number }[];
}

export interface ScanActivity {
  scans: number;
  since: string | null;
  lastHour: number;
  issues: number;
  recent: {
    completed: string;
    source: string | null;
    outcome: string | null;
    model: string | null;
    issue: string | null;
  }[];
  nextReason: 'paused' | 'running' | 'cache' | 'limit' | 'ready' | 'waiting' | 'tomorrow';
  nextSource: string | null;
  eligibleAt: string | null;
}

export interface RateWatch {
  nominalDate: string | null;
  realDate: string | null;
  start: string | null;
  nominalBp: number | null;
  realBp: number | null;
  compensationBp: number | null;
  state: 'unavailable' | 'unpaired' | 'incomplete' | 'paired';
  trigger: 'nominal' | 'offsetWatch' | 'offsetPriority' | null;
}

export interface Verification {
  kind: string;
  question: string;
  feed: string;
  targetAt: string | null;
  state: 'waiting' | 'missing' | FollowUp['outcome'];
  check: FollowUp | null;
}

export interface ResearchTrack {
  id: string;
  topic: string;
  title: string;
  openedAt: string;
  observedAt: string;
  closed: boolean;
  symbols: string[];
  steps: Verification[];
}

export interface PolicyPulse {
  publishedAt: string;
  statementDate: string;
  statementUrl: string;
  treasuryUrl: string;
  tipsUrl: string;
  window: MeetingWindow | null;
  intervals: number;
}

export interface SplitWindow {
  through: string;
  domPct: number;
  restPct: number;
  spreadPp: number;
  weeks: number;
}

export interface RegionalSignal {
  paired: PairedLoad;
  through: string;
  checkedAt: string;
  latestGrid: string;
  latestRegion: string;
  state: 'stale' | 'flat' | 'low' | 'high';
  six: SplitWindow;
  first: SplitWindow;
  second: SplitWindow;
  domMWh: number;
  restMWh: number;
}

export interface Checkpoint {
  fact: PublicFact;
  direction: 'increase' | 'decrease' | 'unchanged';
  matched: boolean;
}

export interface Companion {
  ref: string;
  baseline: PublicFact;
  current: PublicFact | null;
}

export interface Mission {
  companions?: Companion[];
  recoveredTopic: string | null;
  watchRange?: WatchRange | null;
  sharedBaselineId: string | null;
  crossWatch?: {
    topic: string;
    trigger: 'increase' | 'decrease';
    baseline: PublicFact;
    latest: Checkpoint | null;
    dueAt: string | null;
    receivedAt: string | null;
    consumed: boolean;
  } | null;
  gridSlots: { hour: string; demand: number | null; forecast: number | null; dominion: number | null }[];
  studyCost: { calls: number; published: number; unpriced: number; estimatedUsd: number | null };
  failureStage: 'offline' | 'structure' | 'prose' | 'citations' | 'response' | 'timeout' | 'gateway' | 'budget' | 'interrupted' | null;
  opportunity: Opportunity | null;
  opportunityGap?: OpportunityGap | null;
  proposedBy: string | null;
  pursueEvent: string | null;
  pursueTopic: string | null;
  progress: {
    at: string;
    tool: AgentTrace['steps'][number]['tool'];
    topic: string;
    outcome: AgentTrace['steps'][number]['outcome'] | 'pending';
    observations: number;
  }[];
  alsoWaiting: NonNullable<Mission['sourceRequest']>[];
  sourceRequest: {
    topic: string;
    sourceName: string;
    dueAt: string | null;
    receivedAt: string | null;
  } | null;
  eventId: string;
  title: string;
  startedAt: string;
  reportId: string;
  previousId: string | null;
  recoveryOf: string | null;
  state: 'running' | 'waiting' | 'changed' | 'resumed' | 'failed' | 'ended';
  mode: 'automatic' | 'manual';
  detectedAt: string | null;
  checkpoint: Checkpoint | null;
  firstObservation: (Checkpoint & { detectedAt: string }) | null;
  changes: (Checkpoint & { detectedAt: string })[];
  reviewAfter: string | null;
  failedThrough: string | null;
  model: string | null;
  estimatedUsd: number | null;
  inputTokens: number | null;
  outputTokens: number | null;
  verdict: AgentTrace['verdict'] | null;
  comparison: string | null;
  watch: PublicFact | null;
  watchTopic: string | null;
  trigger: AgentTrace['trigger'] | null;
  turns: number | null;
  tools: string[];
  timeline: PublicFact[];
  localSeries: NonNullable<AgentTrace['steps'][number]['series']> | null;
  nextCheck: string | null;
  sourceName: string | null;
  sameDayRevision: boolean;
}

export interface Sensitivity {
  shape: LoadShape | null;
  through: string;
  fetchedAt: string;
  retained: number;
  cases: { omittedThrough: string; retained: boolean; windows: DemandWatch['windows'] }[];
}

export interface MicronTiming {
  cash: { checkedAt: string; columns: [CashColumn, CashColumn]; balanceChange: number } | null;
  capturedAt: string;
  base: string;
  end: string;
  salesGrowthPct: number;
  receivablesGrowthPct: number;
  spreadPp: number;
  priorGapPp: number;
  gapPp: number;
  priorMarginPct: number;
  marginPct: number;
  url: string;
}

export interface EarlyDemand {
  fetchedAt: string;
  through: string;
  first: DemandWatch['windows'][number];
  latest: DemandWatch['windows'][number] | null;
  rows: { hour: string; firstMWh: number; latestMWh: number | null; repeated: boolean }[];
  referenceChanged: boolean;
}

export interface DemandWatch {
  through: string;
  missingForecast: string[];
  previousDayPct: number | null;
  direction: 'high' | 'low' | 'flat';
  windows: {
    hours: number;
    actualMWh: number;
    usualMWh: number;
    changePct: number;
    thresholdPct: number;
    weeks: number;
    aligned: number;
    direction: 'high' | 'low' | 'flat';
  }[];
}

export interface GridQuality {
  rows: { at: string; actual: number | null; forecast: number | null; repeated: boolean }[];
  changed: number;
  recent: { observed: string; hour: string; series: 'D' | 'DF'; previous: number | null; latest: number | null }[];
  retained: DemandWatch['windows'][number] | null;
}

export interface ResearchPath {
  refs: { stage: number; eventId: string; ref: string }[];
  key: string;
  label: string;
  question: string;
  stages: string[];
  alternative: string;
  events: string[];
  sharedSources: number;
}
export interface ReleaseCheck {
  source: 'fed' | 'nvda';
  publishedAt: string;
  documents: Omit<Headline, 'source'>[];
  market: string | null;
  windowStart: string | null;
  marketUrls: string[];
  filing: string | null;
  filingUrl: string | null;
}
export interface Dashboard {
  localImpactAvailable: boolean;
  releases?: ReleaseCheck[];
  paths: ResearchPath[];
  gridQuality?: GridQuality | null;
  scanVersion?: string | null;
  demand: DemandWatch | null;
  missions: Mission[];
  agentEnabled: boolean;
  toolActivity: {
    webWindow: 'disabled' | 'used' | 'reserved' | 'staggered' | 'exhausted' | 'open';
    steps: (Pick<Mission['progress'][number], 'tool' | 'outcome' | 'observations'> & { calls: number })[];
  } | null;
  regional: RegionalSignal | null;
  policyPulse: PolicyPulse | null;
  tracking: { items: ResearchTrack[]; truncated: boolean; excluded: number } | null;
  rateWatch: RateWatch | null;
  rateHistory: RateHistory | null;
  activity: ScanActivity | null;
  weather: WeatherCheck | null;
  desktopStatus: {
    available: boolean;
    attemptedAt: string | null;
    state: 'pending' | 'submitted' | 'failed' | null;
  } | null;
  now: string;
  demo: boolean;
  enabled: boolean;
  running: boolean;
  lastScan: string | null;
  nextScan: string | null;
  issue: string | null;
  policy: Policy;
  usage: Usage | null;
  aihotEnabled: boolean;
  grid: LoadSignal | null;
  outlook: Outlook[];
  replay: GridReplay | null;
  funding: Funding | null;
  feeds: Feed[];
  headlines: Headline[];
  events: RadarEvent[];
  nextBefore: string | null;
  unread: number;
}

export interface RegionalCheck {
  paired: PairedLoad | null;
  at: string;
  weeks: number;
  domMWh: number;
  restMWh: number;
  domPct: number;
  restPct: number;
  spreadPp: number;
  state: 'concentrated' | 'broad' | 'opposite' | 'unclear';
}

export interface Episode {
  startAt: string;
  endAt: string;
  direction: 'high' | 'low';
  sustainedAt: string | null;
  hours: number;
  peakPct: number;
  peakAt: string;
  nextDay: 'continued' | 'reversed' | 'normal' | 'pending' | 'missing';
  regional: RegionalCheck | null;
}

export interface GridReplay {
  fromAt: string;
  through: string;
  validHours: number;
  missingHours: number;
  triggeredHours: number;
  episodes: Episode[];
  regionalThrough: string | null;
}

export interface Funding {
  iorbCheckedAt: string | null;
  points: {
    day: string;
    sofr: number;
    iorb: number;
    spreadBp: number;
    band: { p1: number; p25: number; p75: number; p99: number; volumeBillions: number } | null;
  }[];
  baselineBp: number;
  elevatedDays: number;
  state: 'normal' | 'watch' | 'persistent' | 'stale';
}
