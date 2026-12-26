import { clearRecentPrices } from '../stocks/recentQuotes';
import type { ArticleReference } from '../shared/newsArchive';
import type { LoaderFunctionArgs } from 'react-router';
import { readMarketDetail } from '../prediction-markets/api';
import { loadInstruments, readInstruments } from '../stocks/api';
import type {
  AddressReview, AnswerPage, ArchivedChart, ArticleDetail, ArticlePage, Claim, CounterEvidenceDecision, CpiStudy, CpiStudyRequest, CpiSync, EarningsCalendar, EarningsSurpriseStudy,
  Evidence, FeedOrderEdit, FinancialEvent, FxCurrency, FxReference, Lab, MacroData, MarketSession, Monitor, Period, Portfolio, Position, PositionImportPreview, PredictionRecord, Report, ReportClaimRef, ReportSummary,
  AgentTaskMonitor, AgentTaskResult, IntegrationEdit, Integrations, MonitorSchedule, ResearchStatus, RetrySummary, RiskReview, Run, Screener, Settings, Thesis, Trigger, WorkspaceResult,
  AutopilotDashboard, AutopilotPreferences, AutopilotPushCleanupResult, AutopilotPushConfig, AutopilotPushRegistration, AutopilotPushSendResult,
  DailyHistory, EquityOpinion, FinancialHistory, IndexSnapshot, OpinionBook, OpinionEdit,
} from './contract';
import { dispositionLabel, predictionPath, reportPath } from './researchActions';

export const researchApi = '/api/v1/research';
export type ResearchReadOptions = Pick<RequestInit, 'signal' | 'cache'>;

async function fetchResearch(path: string, options?: ResearchReadOptions) {
  const response = await fetch(`${researchApi}${path}`, {
    signal: options?.signal, cache: options?.cache, headers: { Accept: 'application/json' },
  });
  if (!response.ok) throw new Response(null, { status: response.status });
  return response;
}

export async function readResearch<T>(path: string, options?: ResearchReadOptions): Promise<T> {
  return (await fetchResearch(path, options)).json();
}

export async function writeResearch<T>(path: string, body?: unknown, method = 'POST', signal?: AbortSignal, localAction = false, adminToken = ''): Promise<T> {
  const response = await fetch(`${researchApi}${path}`, {
    method, signal, headers: { 'Content-Type': 'application/json', Accept: 'application/json',
      ...(localAction ? { 'X-Richman-Action': 'research' } : {}), ...(adminToken ? { 'X-Richman-Admin': adminToken } : {}) },
    body: body === undefined ? undefined : JSON.stringify(body),
  });
  if (!response.ok) {
    const payload = await response.json().catch(() => null);
    throw new Error(typeof payload?.detail === 'string' ? payload.detail : 'invalid_research_input');
  }
  return response.status === 204 ? undefined as T : response.json();
}

export async function readOpinions(instrument: string | undefined, signal: AbortSignal) {
  const path = '/equity-opinions' + (instrument ? '?' + new URLSearchParams({ instrument }) : '');
  const result = await readResearch<OpinionBook>(path, { signal, cache: 'no-store' });
  if (!Array.isArray(result.entries) || result.entries.some(entry => entry.demo !== result.demo ||
      (instrument && entry.instrumentId !== instrument))) throw new Response(null, { status: 502 });
  return result;
}

export async function saveOpinion(instrument: string, edit: OpinionEdit, signal: AbortSignal) {
  const entry = await writeResearch<EquityOpinion>('/equity-opinions/' + encodeURIComponent(instrument), edit, 'PUT', signal);
  if (entry.instrumentId !== instrument || entry.demo !== edit.demo || entry.revision !== edit.revision + 1 ||
    (entry.anchor?.snapshotId ?? null) !== (edit.snapshotId ?? null)) {
    throw new Response(null, { status: 502 });
  }
  return entry;
}

export const readSettings = (signal: AbortSignal) => readResearch<Settings>('/settings', { signal, cache: 'no-store' });
export const loadSettings = ({ request }: LoaderFunctionArgs) => readSettings(request.signal);
export function readAlphaPilot(market: DailyHistory['market'], symbol: string, year: string, signal: AbortSignal) {
  return readResearch<DailyHistory>('/alphapilot/daily?' + new URLSearchParams({ market, symbol, year }),
    { signal, cache: 'no-store' });
}
export function readAlphaPilotFinancials(symbol: string, year: string, asOf: string, signal: AbortSignal) {
  const query = new URLSearchParams({ symbol, year });
  if (asOf) query.set('asOf', asOf);
  return readResearch<FinancialHistory>('/alphapilot/financials?' + query, { signal, cache: 'no-store' });
}
export function readAlphaPilotMembers(index: IndexSnapshot['index'], asOf: string, signal: AbortSignal) {
  return readResearch<IndexSnapshot>('/alphapilot/index-members?' + new URLSearchParams({ index, asOf }),
    { signal, cache: 'no-store' });
}
export async function readQuoteMode(signal: AbortSignal) {
  const { dataMode } = await readSettings(signal);
  if (dataMode !== 'live' && dataMode !== 'demo') throw new Response(null, { status: 502 });
  return { dataMode };
}

// The ledger or instrument list remains useful if the settings service is temporarily down.
export async function withQuoteMode<T>(page: Promise<T>, signal: AbortSignal, enabled = true) {
  const [data, mode] = await Promise.all([
    page, enabled ? readQuoteMode(AbortSignal.any([signal, AbortSignal.timeout(6000)])).catch(() => null) : null,
  ]);
  signal.throwIfAborted();
  return { data, mode };
}

export const readMarketSession = (signal: AbortSignal) => readResearch<MarketSession>('/session', { signal, cache: 'no-store' });
export const readFx = (quote: FxCurrency, signal: AbortSignal) =>
  readResearch<FxReference>(`/fx?${new URLSearchParams({ quote })}`, { signal, cache: 'no-store' });
export const readChart = (reportId: string, instrumentId: string, signal: AbortSignal) =>
  readResearch<ArchivedChart>(`/chart/${encodeURIComponent(instrumentId)}?${new URLSearchParams({ reportId })}`, { signal });
export const readPortfolio = (signal: AbortSignal) => readResearch<Portfolio>('/portfolio', { signal, cache: 'no-store' });
export const previewPositionImport = (csv: string, signal: AbortSignal) =>
  writeResearch<PositionImportPreview>('/portfolio/import/preview', { csv }, 'POST', signal);
export const savePositionImport = (csv: string, revision: number) =>
  writeResearch<Position[]>(`/portfolio/import?revision=${revision}`, { csv });
export const saveFeedOrder = (feed: string, edit: FeedOrderEdit) =>
  writeResearch<void>(`/settings/feeds/${encodeURIComponent(feed)}`, edit, 'PUT').then(clearRecentPrices);
export const saveIntegrations = (edit: IntegrationEdit) =>
  writeResearch<void>('/settings/integrations', edit, 'PUT').then(clearRecentPrices);
export async function loadInstrumentSettings(args: LoaderFunctionArgs) {
  const [settings, instruments, integrations] = await Promise.all([
    loadSettings(args), loadInstruments(args), readResearch<Integrations>('/settings/integrations', args.request),
  ]);
  return { settings, instruments, integrations };
}
export const workspacePath = '/workspace';
export const taskAnswerPath = (id: string) => `${workspacePath}?agentTask=${encodeURIComponent(id)}`;
export const agentTaskPath = (id: string) => `/agent/tasks/${encodeURIComponent(id)}`;
export async function readAgentTask(id: string, signal: AbortSignal) {
  const task = await readResearch<AgentTaskResult>(agentTaskPath(id), { signal, cache: 'no-store' });
  if (task.id !== id) throw new Response(null, { status: 502 });
  return task;
}
export function loadAgentMonitor(signal?: AbortSignal, search = '') {
  const query = new URLSearchParams(search);
  const view = query.get('topicFilter');
  const page = Number(query.get('topicPage'));
  const topic = query.get('topicHistory');
  const report = query.get('topicReport');
  const params = new URLSearchParams({ limit: '40', compact: 'true' });
  if (view && ['attention', 'follow_up', 'challenged', 'missed', 'events', 'retests', 'waiting'].includes(view)) params.set('topicFilter', view);
  if (topic && topic.length <= 256) params.set('topicHistory', topic);
  else if (report && report.length <= 256) params.set('topicReport', report);
  if (Number.isInteger(page) && page > 1 && page <= 100_000) params.set('topicPage', String(page));
  return readResearch<AgentTaskMonitor>('/agent/tasks?' + params, { signal, cache: 'no-store' });
}
export async function loadWorkspace({ params, request }: LoaderFunctionArgs) {
  const agentTaskId = new URL(request.url).searchParams.get('agentTask');
  if (agentTaskId) {
    const agentTask = await readAgentTask(agentTaskId, request.signal);
    return { result: null, agentTask, recent: [] };
  }
  if (params.answerId) {
    const result = await readResearch<WorkspaceResult>(`${workspacePath}/${encodeURIComponent(params.answerId)}`, request);
    return { result, agentTask: null, recent: [] };
  }
  const recent = await readResearch<AnswerPage>(`${workspacePath}?limit=4`, request);
  return { result: null, agentTask: null, recent: recent.items };
}

export async function loadAnswers({ request }: LoaderFunctionArgs) {
  const params = new URL(request.url).searchParams;
  const offset = Number(params.get('offset'));
  const query = {
    q: (params.get('q') ?? '').trim().slice(0, 240),
    favorites: params.get('favorites') === 'true' ? 'true' : 'false',
    offset: Number.isSafeInteger(offset) && offset >= 0 ? String(offset) : '0',
    limit: '20',
  };
  const answers = await readResearch<AnswerPage>(`${workspacePath}?${new URLSearchParams(query)}`, request);
  return { ...answers, offset: Number(query.offset), limit: Number(query.limit), q: query.q, favorites: query.favorites === 'true' };
}

export const saveFavorite = (id: string, favorite: boolean) =>
  writeResearch(`${workspacePath}/${encodeURIComponent(id)}/favorite`, { favorite }, 'PUT');

async function loadArchive<T>(path: '/history' | '/events', args: LoaderFunctionArgs) {
  const query = new URL(args.request.url).searchParams;
  const search = new URLSearchParams([...query].filter(([, value]) => value !== ''));
  const [response, instruments, theses, monitors] = await Promise.all([
    fetchResearch(`${path}?${search}`, args.request), loadInstruments(args),
    readResearch<Thesis[]>('/theses', args.request), readResearch<Monitor[]>('/monitors', args.request),
  ]);
  const items: T[] = await response.json();
  return { items, instruments, theses, monitors, previousCursor: response.headers.get('Previous-Cursor'),
    nextCursor: response.headers.get('Next-Cursor') };
}

export const loadHistory = (args: LoaderFunctionArgs) => loadArchive<ReportSummary>('/history', args);
export const readModelHistory = (signal: AbortSignal) => readResearch<ReportSummary[]>('/history?limit=5', { signal, cache: 'no-store' });
const readReport = (id: string, request: ResearchReadOptions) => readResearch<Report>(reportPath(id), request);
export const loadReport = ({ params, request }: LoaderFunctionArgs) => readReport(params.reportId ?? '', request);
export async function loadEvidence({ params, request }: LoaderFunctionArgs) {
  const reportId = new URL(request.url).searchParams.get('reportId');
  const query = reportId === null ? '' : `?reportId=${encodeURIComponent(reportId)}`;
  const item = await readResearch<Evidence>(`/evidence/${encodeURIComponent(params.id ?? '')}${query}`, request);
  return { item, reportId };
}

export interface ClaimSource { reference: ReportClaimRef; report: Report; claim: Claim }

function archivedItem<T>(item: T | undefined): T {
  if (!item) throw new Response(null, { status: 404 });
  return item;
}

function archiveIndex(value: string | null) {
  return value !== null && /^\d{1,2}$/.test(value) ? Number(value) : -1;
}

async function readClaimSource(reference: ReportClaimRef, request: Request): Promise<ClaimSource> {
  const report = await readReport(reference.reportId, request);
  const claim = archivedItem(report.reading[reference.section][reference.claimIndex]);
  return { reference, report, claim };
}

function loadClaimDraft(request: Request) {
  const query = new URL(request.url).searchParams;
  const reportId = query.get('reportId');
  const section = query.get('section');
  if (!reportId) return null;
  if (section !== 'summary' && section !== 'nextChecks') throw new Response(null, { status: 404 });
  return readClaimSource({ reportId, section, claimIndex: archiveIndex(query.get('claim')) }, request);
}

async function loadEventDraft(request: Request, eventId: string, reportId: string | null) {
  const event = reportId
    ? archivedItem((await readReport(reportId, request)).events.find((item) => item.id === eventId))
    : await readResearch<FinancialEvent>(`/events/${encodeURIComponent(eventId)}`, request);
  return { event, reportId: reportId ?? undefined };
}

async function loadCounterEvidenceDraft(request: Request, query: URLSearchParams, thesisId: string | null) {
  const reportId = query.get('reportId');
  const disposition = query.get('disposition');
  if (!reportId || !thesisId || (disposition !== 'confirmed' && disposition !== 'dismissed' && disposition !== 'deferred')) {
    throw new Response(null, { status: 404 });
  }
  const hypothesisIndex = archiveIndex(query.get('hypothesis'));
  const matchIndex = archiveIndex(query.get('match'));
  const report = await readReport(reportId, request);
  const review = report.theses.find((item) => item.thesisId === thesisId);
  const hypothesis = archivedItem(review?.hypothesisReviews.find((item) => item.hypothesisIndex === hypothesisIndex));
  const match = archivedItem(hypothesis.invalidationMatches[matchIndex]);
  const decision: CounterEvidenceDecision = { source: { reportId, hypothesisIndex, matchIndex }, disposition };
  return { decision, report, hypothesis, match, label: dispositionLabel[disposition] };
}
export const loadMacro = ({ request }: LoaderFunctionArgs) => readMacroPage(request.signal);

export async function readMacroPage(signal: AbortSignal) {
  const [source, settings] = await Promise.all([
    readResearch<MacroData>('/macro', { signal, cache: 'no-store' }), readSettings(signal).catch(() => null),
  ]);
  return { source, settings };
}
export type ReportScope = Period | 'auto' | null;

function periodQuery(period: ReportScope) {
  return period ? `?period=${encodeURIComponent(period)}` : '';
}

export const readOverview = (period: ReportScope, options?: ResearchReadOptions) =>
  readResearch<Report | null>(`/overview${periodQuery(period)}`, options);
export const readResearchStatus = (period: ReportScope, options: ResearchReadOptions) =>
  readResearch<ResearchStatus>(`/status${periodQuery(period)}`, options);

export async function loadRadar({ request }: LoaderFunctionArgs) {
  const reportId = new URL(request.url).searchParams.get('reportId');
  if (reportId === null) return { report: await readOverview(null, request), archived: false };
  if (!reportId.trim()) throw new Response(null, { status: 404 });
  return { report: await readReport(reportId, request), archived: true };
}

export function readScreener(reportId: string | null, options: ResearchReadOptions) {
  const search = reportId === null ? '' : `?${new URLSearchParams({ reportId })}`;
  return readResearch<Screener>(`/screener${search}`, options);
}

export function loadRisk({ request }: LoaderFunctionArgs) {
  const query = new URL(request.url).searchParams;
  const sessions = query.get('sessions') || '60';
  const days = query.get('days') || '30';
  return readResearch<RiskReview>(`/portfolio/risk?${new URLSearchParams({ sessions, days })}`,
    { signal: request.signal, cache: 'no-store' });
}

export function loadScreener({ request }: LoaderFunctionArgs) {
  const url = new URL(request.url);
  const reportId = url.searchParams.get('reportId');
  return withQuoteMode(readScreener(reportId, request), request.signal, reportId === null);
}

export const readRiskCalendar = (start: string, end: string, signal: AbortSignal) =>
  readResearch<EarningsCalendar>(`/earnings?${new URLSearchParams({ start, end })}`, { signal, cache: 'no-store' });

export async function loadEarnings(args: LoaderFunctionArgs) {
  const query = new URL(args.request.url).searchParams;
  const filters = new URLSearchParams([...query].filter(([key, value]) => value && ['start', 'end', 'instrument'].includes(key)));
  const [calendar, instruments] = await Promise.all([
    readResearch<EarningsCalendar>(`/earnings?${filters}`, args.request), loadInstruments(args),
  ]);
  return { calendar, instruments: instruments.filter((instrument) => instrument.assetClass !== 'crypto') };
}

export const refreshEarnings = () => writeResearch<EarningsCalendar>('/earnings/refresh');
export const readEarningsStudy = (query: URLSearchParams, signal: AbortSignal) =>
  readResearch<EarningsSurpriseStudy>(`/earnings/study?${query}`, { signal, cache: 'no-store' });

export async function loadOverview(args: LoaderFunctionArgs) {
  const period = (new URL(args.request.url).searchParams.get('period') ?? 'auto') as ReportScope;
  const [report, settings, status] = await Promise.all([
    readOverview(period, args.request), loadSettings(args),
    readResearchStatus(period, { signal: args.request.signal, cache: 'no-store' }).catch(() => null),
  ]);
  return { report, settings, runningPeriod: status?.runningPeriod ?? null };
}

export const readAutopilot = (signal: AbortSignal) =>
  readResearch<AutopilotDashboard>('/autopilot', { signal, cache: 'no-store' });
export const loadAutopilot = ({ request }: LoaderFunctionArgs) => readAutopilot(request.signal);
export const saveAutopilotPreferences = (preferences: AutopilotPreferences, signal?: AbortSignal) =>
  writeResearch<AutopilotPreferences>('/autopilot/preferences', preferences, 'PUT', signal);
export const loadAutopilotPushConfig = (signal?: AbortSignal) =>
  readResearch<AutopilotPushConfig>('/autopilot/push/config', { signal, cache: 'no-store' });
export const checkAutopilotPushSubscription = (subscription: PushSubscriptionJSON, signal?: AbortSignal) =>
  writeResearch<AutopilotPushRegistration>('/autopilot/push/subscription/status', subscription, 'POST', signal);
export const saveAutopilotPushSubscription = (subscription: PushSubscriptionJSON, signal?: AbortSignal) =>
  writeResearch<AutopilotPushConfig>('/autopilot/push/subscription', subscription, 'PUT', signal);
export const removeAutopilotPushSubscription = (subscription: PushSubscriptionJSON, signal?: AbortSignal) =>
  writeResearch<AutopilotPushConfig>('/autopilot/push/subscription', subscription, 'DELETE', signal);
export const sendAutopilotPushTest = (signal?: AbortSignal) =>
  writeResearch<AutopilotPushSendResult>('/autopilot/push/test', undefined, 'POST', signal);
export const cleanupAutopilotPushSubscriptions = (signal?: AbortSignal) =>
  writeResearch<AutopilotPushCleanupResult>('/autopilot/push/cleanup', undefined, 'POST', signal);

export const loadEvents = (args: LoaderFunctionArgs) => loadArchive<FinancialEvent>('/events', args);

export async function loadTheses(args: LoaderFunctionArgs) {
  const { request } = args;
  const query = new URL(request.url).searchParams;
  const id = query.get('id');
  const eventId = query.get('event');
  const [theses, instruments, latest, events, eventDraft, counterDraft] = await Promise.all([
    readResearch<Thesis[]>('/theses', request), loadInstruments(args), readOverview(null, request),
    readResearch<FinancialEvent[]>('/events', request),
    eventId ? loadEventDraft(request, eventId, query.get('reportId')) : null,
    query.has('disposition') ? loadCounterEvidenceDraft(request, query, id) : null,
  ]);
  const selected = theses.find((thesis) => thesis.id === id);
  if (id && (eventDraft || counterDraft) && !selected) throw new Response(null, { status: 404 });
  const revisions = selected ? await readResearch<Thesis[]>(`/theses/${encodeURIComponent(selected.id)}/history`, request) : [];
  return { theses, instruments, latest, selected, revisions, events, eventDraft, counterDraft };
}

export function previewSchedule(trigger: Exclude<Trigger, 'probability'>, minutes: number, signal: AbortSignal) {
  const query = new URLSearchParams({ trigger, intervalMinutes: String(minutes) });
  return readResearch<MonitorSchedule>(`/monitors/schedule?${query}`, { signal, cache: 'no-store' });
}

export async function readTasks(options: ResearchReadOptions, previous?: { runs: Run[]; reports: ReportSummary[]; report: Report | null }) {
  const [monitors, runs] = await Promise.all([
    readResearch<Monitor[]>('/monitors', options), readResearch<Run[]>('/runs', options),
  ]);
  // A completed run and its archived report share an ID. Reuse immutable results between polls.
  const completed = runs.find(run => run.status === 'completed');
  const unchanged = previous && previous.runs.find(run => run.status === 'completed')?.id === completed?.id;
  const reports = unchanged && (!completed || previous.reports.some(item => item.id === completed.id)) ? previous.reports :
    await readResearch<ReportSummary[]>('/history?limit=30', options).catch(() => previous?.reports ?? []);
  const id = completed?.id ?? reports[0]?.id;
  const report = !id ? null : previous?.report?.id === id ? previous.report :
    await readReport(id, options).catch(() => null);
  return { monitors, runs, reports, report: report?.id === id ? report : null };
}

export async function loadMonitors(args: LoaderFunctionArgs) {
  const { request } = args;
  const query = new URL(request.url).searchParams;
  const conditionId = query.get('conditionId');
  const [tasks, instruments, theses, settings, source, market, agentMonitor] = await Promise.all([
    readTasks(request), loadInstruments(args), readResearch<Thesis[]>('/theses', request), loadSettings(args), loadClaimDraft(request),
    conditionId && !query.has('reportId') ? readMarketDetail(conditionId, request.signal) : null,
    loadAgentMonitor(request.signal, query.toString()).catch(() => null),
  ]);
  return { tasks, instruments, theses, settings, source, market, agentMonitor };
}

export const runCpiStudy = (request: CpiStudyRequest) => writeResearch<CpiStudy>('/lab/cpi-study', request);
export const syncCpi = () => writeResearch<CpiSync>('/lab/cpi-sync');

export async function loadLab(args: LoaderFunctionArgs) {
  const cpi = new URL(args.request.url).searchParams.get('replay') === 'cpi';
  const [lab, instruments, latest, source, settings] = await Promise.all([
    readResearch<Lab>('/lab', args.request), loadInstruments(args), readOverview(null, args.request), loadClaimDraft(args.request),
    cpi ? loadSettings(args).catch(() => null) : null,
  ]);
  return { lab, instruments, latest, source, cpiProviders: settings?.cpiProviders ?? [] };
}

export async function loadPrediction({ params, request }: LoaderFunctionArgs) {
  const record = await readResearch<PredictionRecord>(predictionPath(params.predictionId ?? ''), request);
  const { sourceClaim, evidenceReportId } = record.prediction;
  const source = sourceClaim ? await readClaimSource(sourceClaim, request) : null;
  const report = source?.report ?? (evidenceReportId ? await readReport(evidenceReportId, request) : null);
  return { record, source, evidence: report?.evidence ?? [] };
}

export const loadPortfolio = ({ request }: LoaderFunctionArgs) => withQuoteMode(readPortfolioPage(request.signal), request.signal);

export async function readPortfolioPage(signal: AbortSignal) {
  const [portfolio, instruments, theses] = await Promise.all([
    readPortfolio(signal), readInstruments(signal), readResearch<Thesis[]>('/theses', { signal, cache: 'no-store' }),
  ]);
  return { portfolio, instruments, theses };
}

export function readNewsPage(params: URLSearchParams, options: ResearchReadOptions) {
  return readResearch<ArticlePage>(`/news?${params}`, options);
}

export const loadNewsArchive = ({ request }: LoaderFunctionArgs) => readNewsArchive(new URL(request.url).searchParams, request.signal);

export async function readNewsArchive(query: URLSearchParams, signal: AbortSignal) {
  const params = new URLSearchParams(query);
  const options = { signal, cache: 'no-store' } as const;
  const id = params.get('id');
  const version = params.get('version');
  params.delete('id');
  params.delete('version');
  for (const [name, value] of [...params]) if (!value) params.delete(name);
  const [page, article] = await Promise.all([
    readNewsPage(params, options),
    id ? readResearch<ArticleDetail>(`/news/${encodeURIComponent(id)}${version ? '?version=' + encodeURIComponent(version) : ''}`, options) : null,
  ]);
  if (id && (article?.id !== id || (version && article.version !== version))) throw new Response(null, { status: 502 });
  return { page, article };
}

export const retryArticle = (id: string) => writeResearch<void>(`/news/${encodeURIComponent(id)}/retry`, {});
const articleBatch = (items: ArticleReference[]) => ({ items: items.map(({ id, version }) => ({ id, version })) });
export const checkNewsAddresses = (items: ArticleReference[], signal: AbortSignal) =>
  writeResearch<AddressReview>('/news/check-addresses', articleBatch(items), 'POST', signal);
export const retryFailedArticles = (items: ArticleReference[]) =>
  writeResearch<RetrySummary>('/news/retry', articleBatch(items));
