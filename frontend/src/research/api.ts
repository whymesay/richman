import { redirect } from 'react-router';
import type { ActionFunctionArgs, LoaderFunctionArgs } from 'react-router';
import { readMarketDetail } from '../prediction-markets/api';
import { loadInstruments } from '../stocks/api';
import type {
  AnswerPage, ArchivedChart, Claim, CounterEvidenceDecision, CpiStudy, CpiStudyRequest, CpiSync, EarningsCalendar, EarningsSurpriseStudy,
  Evidence, FeedOrderEdit, FinancialEvent, FxCurrency, FxReference, Lab, MacroData, MarketSession, Monitor, Period, Portfolio, Position, PositionImportPreview, PredictionRecord, Report, ReportClaimRef, ReportSummary,
  AgentTaskMonitor, AgentTaskResult, IntegrationEdit, Integrations, ResearchStatus, RiskReview, Run, Screener, Settings, Thesis, WorkspaceResult,
  AutopilotDashboard, AutopilotPreferences, AutopilotPushCleanupResult, AutopilotPushConfig, AutopilotPushSendResult,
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

export async function writeResearch<T>(path: string, body?: unknown, method = 'POST', signal?: AbortSignal, localAction = false): Promise<T> {
  const response = await fetch(`${researchApi}${path}`, {
    method, signal, headers: { 'Content-Type': 'application/json', Accept: 'application/json',
      ...(localAction ? { 'X-Richman-Action': 'research' } : {}) },
    body: body === undefined ? undefined : JSON.stringify(body),
  });
  if (!response.ok) {
    const payload = await response.json().catch(() => null);
    throw new Error(typeof payload?.detail === 'string' ? payload.detail : 'invalid_research_input');
  }
  return response.status === 204 ? undefined as T : response.json();
}

export const loadSettings = ({ request }: LoaderFunctionArgs) => readResearch<Settings>('/settings', request);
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
  writeResearch<void>(`/settings/feeds/${encodeURIComponent(feed)}`, edit, 'PUT');
export const saveIntegrations = (edit: IntegrationEdit) =>
  writeResearch<void>('/settings/integrations', edit, 'PUT');
export async function loadInstrumentSettings(args: LoaderFunctionArgs) {
  const [settings, instruments, integrations] = await Promise.all([
    loadSettings(args), loadInstruments(args), readResearch<Integrations>('/settings/integrations', args.request),
  ]);
  return { settings, instruments, integrations };
}
export const workspacePath = '/workspace';
export const agentTaskPath = (id: string) => `/agent/tasks/${encodeURIComponent(id)}`;
export const agentTaskEventsPath = (id: string) => `${researchApi}${agentTaskPath(id)}/events`;
export const cancelAgentTask = (id: string) => writeResearch<AgentTaskResult>(`${agentTaskPath(id)}/cancel`);
export async function retryAgentTask(id: string, adminToken = ''): Promise<AgentTaskResult> {
  const response = await fetch(`${researchApi}${agentTaskPath(id)}/retry`, {
    method: 'POST', headers: { Accept: 'application/json', ...(adminToken ? { 'X-Richman-Admin': adminToken } : {}) },
  });
  if (!response.ok) {
    const payload = await response.json().catch(() => null);
    throw new Error(typeof payload?.detail === 'string' ? payload.detail : 'agent_retry_failed');
  }
  return response.json();
}
export const loadAgentMonitor = (signal?: AbortSignal) => readResearch<AgentTaskMonitor>('/agent/tasks?limit=40', { signal, cache: 'no-store' });
export async function loadWorkspace({ params, request }: LoaderFunctionArgs) {
  const agentTaskId = new URL(request.url).searchParams.get('agentTask');
  if (agentTaskId) {
    const agentTask = await readResearch<AgentTaskResult>(agentTaskPath(agentTaskId), request);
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

export async function submitWorkspace({ request }: ActionFunctionArgs) {
  const form = await request.formData();
  const question = form.get('question');
  if (form.get('mode') === 'agent') {
    try {
      const priorityValue = Number(form.get('priority'));
      const task = await writeResearch<AgentTaskResult>('/agent/tasks', {
        question, maxRounds: 4, maxToolCalls: 12,
        ...(Number.isInteger(priorityValue) && priorityValue >= 0 && priorityValue <= 100 ? { priority: priorityValue } : {}),
        ...(form.get('template') === 'cross_asset' ? { template: 'cross_asset' } : {}),
      }, 'POST', request.signal);
      return redirect(`${workspacePath}?agentTask=${encodeURIComponent(task.id)}`);
    } catch (error) {
      return { problem: error instanceof Error && error.message === 'agent_unavailable'
        ? '自主分析需要先配置本地研究模型。' : '自主分析任务执行失败，请重试。' };
    }
  }
  try {
    const answer = await writeResearch<WorkspaceResult>(workspacePath, { question }, 'POST', request.signal);
    return redirect(`${workspacePath}/${encodeURIComponent(answer.id)}`);
  } catch (error) {
    return { problem: error instanceof Error && error.message === 'invalid_workspace_date_range'
      ? '请核对问题中的日期。信息截止日最晚为美东日期的昨天，日期区间的开始日期须早于或等于结束日期。'
      : '问答生成或保存失败，请重试。' };
  }
}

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
const readReport = (id: string, request: Request) => readResearch<Report>(reportPath(id), request);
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
export async function loadMacro(args: LoaderFunctionArgs) {
  const [source, settings] = await Promise.all([
    readResearch<MacroData>('/macro', args.request), loadSettings(args).catch(() => null),
  ]);
  return { source, settings };
}
function periodQuery(period: Period | null) {
  return period ? `?period=${encodeURIComponent(period)}` : '';
}

export const readOverview = (period: Period | null, options?: ResearchReadOptions) =>
  readResearch<Report | null>(`/overview${periodQuery(period)}`, options);
export const readResearchStatus = (period: Period | null, options: ResearchReadOptions) =>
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
  return readScreener(new URL(request.url).searchParams.get('reportId'), request);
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
  const period = new URL(args.request.url).searchParams.get('period') as Period | null;
  const [report, settings, status] = await Promise.all([
    readOverview(period, args.request), loadSettings(args),
    readResearchStatus(period, { signal: args.request.signal, cache: 'no-store' }).catch(() => null),
  ]);
  return { report, settings, runningPeriod: status?.runningPeriod ?? null };
}

export const loadAutopilot = ({ request }: LoaderFunctionArgs) =>
  readResearch<AutopilotDashboard>('/autopilot', { signal: request.signal, cache: 'no-store' });
export const saveAutopilotPreferences = (preferences: AutopilotPreferences, signal?: AbortSignal) =>
  writeResearch<AutopilotPreferences>('/autopilot/preferences', preferences, 'PUT', signal);
export const loadAutopilotPushConfig = (signal?: AbortSignal) =>
  readResearch<AutopilotPushConfig>('/autopilot/push/config', { signal, cache: 'no-store' });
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

export async function readTasks(options: ResearchReadOptions) {
  const [monitors, runs] = await Promise.all([
    readResearch<Monitor[]>('/monitors', options), readResearch<Run[]>('/runs', options),
  ]);
  return { monitors, runs };
}

export async function loadMonitors(args: LoaderFunctionArgs) {
  const { request } = args;
  const query = new URL(request.url).searchParams;
  const conditionId = query.get('conditionId');
  const [tasks, instruments, theses, settings, source, market, agentMonitor] = await Promise.all([
    readTasks(request), loadInstruments(args), readResearch<Thesis[]>('/theses', request), loadSettings(args), loadClaimDraft(request),
    conditionId && !query.has('reportId') ? readMarketDetail(conditionId, request.signal) : null, loadAgentMonitor(request.signal),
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

export async function loadPortfolio(args: LoaderFunctionArgs) {
  const [portfolio, instruments, theses] = await Promise.all([
    readPortfolio(args.request.signal), loadInstruments(args), readResearch<Thesis[]>('/theses', args.request),
  ]);
  return { portfolio, instruments, theses };
}
