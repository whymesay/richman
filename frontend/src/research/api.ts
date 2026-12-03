import { redirect } from 'react-router';
import type { ActionFunctionArgs, LoaderFunctionArgs } from 'react-router';
import { loadInstruments } from '../stocks/api';
import type {
  Evidence, FinancialEvent, Lab, MacroData, Monitor, Period, Portfolio, Report, ReportSummary, ResearchStatus,
  Run, Settings, Thesis, WorkspaceResult,
} from './contract';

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

export async function writeResearch<T>(path: string, body?: unknown, method = 'POST'): Promise<T> {
  const response = await fetch(`${researchApi}${path}`, {
    method, headers: { 'Content-Type': 'application/json', Accept: 'application/json' },
    body: body === undefined ? undefined : JSON.stringify(body),
  });
  if (!response.ok) {
    const payload = await response.json().catch(() => null);
    throw new Error(typeof payload?.detail === 'string' ? payload.detail : 'invalid_research_input');
  }
  return response.status === 204 ? undefined as T : response.json();
}

export const loadSettings = ({ request }: LoaderFunctionArgs) => readResearch<Settings>('/settings', request);
export async function loadInstrumentSettings(args: LoaderFunctionArgs) {
  const [settings, instruments] = await Promise.all([loadSettings(args), loadInstruments(args)]);
  return { settings, instruments };
}
export const workspacePath = '/workspace';
export const loadWorkspace = ({ params, request }: LoaderFunctionArgs) => params.answerId
  ? readResearch<WorkspaceResult>(`${workspacePath}/${encodeURIComponent(params.answerId)}`, request)
  : null;

export async function submitWorkspace({ request }: ActionFunctionArgs) {
  const question = (await request.formData()).get('question');
  try {
    const answer = await writeResearch<WorkspaceResult>(workspacePath, { question });
    return redirect(`${workspacePath}/${encodeURIComponent(answer.id)}`);
  } catch {
    return { problem: '问答生成或保存失败，请重试。' };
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
export const loadReport = ({ params, request }: LoaderFunctionArgs) => readResearch<Report>(`/history/${encodeURIComponent(params.reportId ?? '')}`, request);
export const loadEvidence = ({ params, request }: LoaderFunctionArgs) => {
  const reportId = new URL(request.url).searchParams.get('reportId');
  const query = reportId === null ? '' : `?reportId=${encodeURIComponent(reportId)}`;
  return readResearch<Evidence>(`/evidence/${encodeURIComponent(params.id ?? '')}${query}`, request);
};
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
  return { report: await readOverview(null, request) };
}

export async function loadOverview(args: LoaderFunctionArgs) {
  const period = new URL(args.request.url).searchParams.get('period') as Period | null;
  const [report, settings] = await Promise.all([readOverview(period, args.request), loadSettings(args)]);
  return { report, settings };
}

export const loadEvents = (args: LoaderFunctionArgs) => loadArchive<FinancialEvent>('/events', args);

export async function loadTheses(args: LoaderFunctionArgs) {
  const id = new URL(args.request.url).searchParams.get('id');
  const [theses, instruments, latest, events] = await Promise.all([
    readResearch<Thesis[]>('/theses', args.request), loadInstruments(args), readOverview(null, args.request),
    readResearch<FinancialEvent[]>('/events', args.request),
  ]);
  const selected = id ? theses.find((thesis) => thesis.id === id) : undefined;
  const revisions = selected ? await readResearch<Thesis[]>(`/theses/${selected.id}/history`, args.request) : [];
  return { theses, instruments, latest, selected, revisions, events };
}

export async function readTasks(options: ResearchReadOptions) {
  const [monitors, runs] = await Promise.all([
    readResearch<Monitor[]>('/monitors', options), readResearch<Run[]>('/runs', options),
  ]);
  return { monitors, runs };
}

export async function loadMonitors(args: LoaderFunctionArgs) {
  const [tasks, instruments, theses, settings] = await Promise.all([
    readTasks(args.request), loadInstruments(args), readResearch<Thesis[]>('/theses', args.request), loadSettings(args),
  ]);
  return { tasks, instruments, theses, settings };
}

export async function loadLab(args: LoaderFunctionArgs) {
  const [lab, instruments, latest] = await Promise.all([
    readResearch<Lab>('/lab', args.request), loadInstruments(args), readOverview(null, args.request),
  ]);
  return { lab, instruments, latest };
}

export async function loadPortfolio(args: LoaderFunctionArgs) {
  const [portfolio, instruments, theses] = await Promise.all([
    readResearch<Portfolio>('/portfolio', args.request), loadInstruments(args), readResearch<Thesis[]>('/theses', args.request),
  ]);
  return { portfolio, instruments, theses };
}
