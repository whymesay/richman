import { redirect, type LoaderFunctionArgs } from 'react-router';
import { radarPath } from '../signals/api';
import { readResearch, researchApi } from '../api';
import type { ArchiveLimits, ArchivedReading, LimitView, BoardSource, ClaudeRecord, ClaudeResult, Focus, QuarterSeries, ResearchBoard, ResearchPreview, ResearchReview, SourceCard, SyncReceipt, UsageDetail } from './contract';

export const path = '/workspace/claude';
export const boardPath = path + '/board';
export const readBoard = (signal: AbortSignal) =>
  readResearch<ResearchBoard>('/claude/board', { signal, cache: 'no-store' });
export const loadBoard = ({ request }: LoaderFunctionArgs) => readBoard(request.signal);
export async function syncBoardSource({ provider, refreshId }: BoardSource, signal: AbortSignal) {
  const response = await fetch(researchApi + '/claude/board/refresh', {
    method: 'POST', signal, cache: 'no-store',
    headers: { 'Content-Type': 'application/json', 'X-Richman-Action': 'research' },
    body: JSON.stringify({ provider, refreshId }),
  });
  if (!response.ok) throw new Response(null, { status: response.status });
  return await response.json() as SyncReceipt;
}
export const reviewPath = path + '/review';
export async function loadReview({ request }: LoaderFunctionArgs) {
  const recordId = new URL(request.url).searchParams.get('recordId');
  const query = recordId === null ? '' : '?' + new URLSearchParams({ recordId });
  const reports = await readResearch<ResearchReview[]>('/claude/review' + query, { signal: request.signal, cache: 'no-store' });
  if (recordId !== null && (reports.length !== 1 || reports[0].id !== recordId)) throw new Response(null, { status: 409 });
  return reports;
}
export const issuerReports = ['XNAS:AAPL', 'XNAS:MSFT', 'XNAS:MU', 'XNAS:NVDA'];
export const statementPath = (symbol: string) => path + '?' + new URLSearchParams({ focus: 'quality', instrument: symbol });
export function radarMonitor(focus: string | null) {
  if (focus === 'grid' || focus === 'gridDemand') return radarPath + '?view=grid';
  if (focus === 'weekReview') return radarPath + '?view=agent';
  if (focus === 'positionTurn') return radarPath + '?view=themes&topic=capital';
  if (focus === 'capitalRotation' || focus === 'ticDivergence') return radarPath + '?view=themes&topic=capital';
  if (focus === 'nuclearSupply' || focus === 'chipDivergence' || focus === 'capexCycle') return radarPath + '?view=themes&topic=compute';
  if (focus === 'funding') return radarPath + '?view=feeds';
  return null;
}
export const historyPath = (id: string) => `${path}/${encodeURIComponent(id)}`;
export const isCompany = (focus: Focus) => focus === 'quality' || focus === 'cash' || focus === 'balance';
export const loadUsage = (month: string, signal: AbortSignal) =>
  readResearch<UsageDetail>('/claude/usage?' + new URLSearchParams({ month }), { signal, cache: 'no-store' });
export const loadSources = (signal: AbortSignal) => readResearch<SourceCard[]>('/claude/sources', { signal, cache: 'no-store' });

export async function loadClaude({ request, params }: LoaderFunctionArgs) {
  const options = { signal: request.signal, cache: 'no-store' as const };
  if (params.recordId) {
    const archive = await readResearch<ArchivedReading>(`/claude/history/${encodeURIComponent(params.recordId)}`, options);
    return { archive } as const;
  }
  const query = new URL(request.url).searchParams;
  const monitor = radarMonitor(query.get('focus'));
  if (monitor) throw redirect(monitor);
  const selection = new URLSearchParams({ focus: query.get('focus') || 'curve' });
  if (query.get('instrument')) selection.set('instrument', query.get('instrument')!);
  const scoped = query.get('archive') === 'topic';
  const before = query.get('before');
  const filter = new URLSearchParams(scoped ? selection : undefined);
  if (before) filter.set('before', before);
  const [view, history] = await Promise.all([
    readResearch<ResearchPreview>(`/claude/preview?${selection}`, options),
    readResearch<ClaudeRecord[]>('/claude/history' + (filter.size ? '?' + filter : ''), options),
  ]);
  let previous = query.get('compare');
  if (!previous || !/^[a-zA-Z0-9_-]{1,64}$/.test(previous)) previous = null;
  const selected = !!previous;
  if (!previous && view.packet.facts.length) {
    const same = history.filter(item => item.focus === view.packet.focus && item.subject === view.packet.subject);
    const anchor = view.cached ? same.findIndex(item => item.id === view.cached?.id) : -1;
    const row = !before && (!view.cached || anchor >= 0) && same[anchor + 1];
    if (row) previous = row.id;
    else if (before || history.length === 30) {
      const lookup = new URLSearchParams(selection);
      lookup.set('limit', '1');
      if (view.cached) lookup.set('before', view.cached.id);
      const [older] = await readResearch<ClaudeRecord[]>(`/claude/history?${lookup}`, options);
      previous = older?.id;
    }
  }
  const prior = previous && view.packet.facts.length
    ? await readResearch<ArchivedReading>(`/claude/history/${encodeURIComponent(previous)}`, options)
    : null;
  if (prior && (prior.packet.subject !== view.packet.subject || prior.packet.focus !== view.packet.focus)) {
    throw new Response(null, { status: 409 });
  }
  return { view, history, prior, selected } as const;
}

export async function runResearch(action: 'analyze' | 'refresh' | 'decision', view: ResearchPreview, signal: AbortSignal, statementDate?: string) {
  const { focus, subject } = view.packet;
  const response = await fetch(`${researchApi}/claude/${action}`, {
    method: 'POST', signal, cache: 'no-store',
    headers: { 'Content-Type': 'application/json', 'X-Richman-Action': 'research' },
    body: JSON.stringify(action === 'decision' ? { statementDate } : {
      focus, instrument: isCompany(focus) ? subject : null,
      packetId: action === 'analyze' ? view.packetId : undefined,
      refreshId: action === 'refresh' ? view.refreshId : undefined,
    }),
  });
  if (!response.ok) {
    const data = await response.json().catch(() => null);
    throw new Error(data?.detail ?? 'claude_unavailable');
  }
  return await response.json() as ClaudeResult | ResearchPreview;
}

export const loadQuarters = (instrument: string, signal: AbortSignal) =>
  readResearch<QuarterSeries>('/claude/quarters?' + new URLSearchParams({ instrument }), { signal, cache: 'no-store' });

export async function fillQuarter(series: QuarterSeries, period: string, signal: AbortSignal) {
  const response = await fetch(researchApi + '/claude/quarters', {
    method: 'POST', signal, cache: 'no-store',
    headers: { 'Content-Type': 'application/json', 'X-Richman-Action': 'research' },
    body: JSON.stringify({ instrument: series.instrument, period, anchor: series.anchor }),
  });
  if (!response.ok) throw new Response(null, { status: response.status });
  return await response.json() as QuarterSeries;
}

export const getLimits = (signal: AbortSignal) =>
  readResearch<LimitView>('/claude/limits', { signal, cache: 'no-store' });

export async function setLimits(revision: string, limits: ArchiveLimits, signal: AbortSignal) {
  const response = await fetch(researchApi + '/claude/limits', {
    method: 'PUT', signal, cache: 'no-store',
    headers: { 'Content-Type': 'application/json', 'X-Richman-Action': 'research' },
    body: JSON.stringify({ revision, limits }),
  });
  if (!response.ok) {
    const data = await response.json().catch(() => null);
    throw new Error(data?.detail ?? 'limits_failed');
  }
  return await response.json() as LimitView;
}
