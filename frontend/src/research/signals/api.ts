import type { LoaderFunctionArgs } from 'react-router';
import { readResearch, researchApi } from '../api';
import type { Dashboard, Inbox, LocalShares, Policy, RadarEvent } from './contract';

export const readScanVersion = (signal: AbortSignal) =>
  readResearch<Pick<Dashboard, 'scanVersion'>>('/radar/scan-version', { signal, cache: 'no-store' });

export const radarPath = '/workspace/radar';
export const radarLink = (eventId: string) => radarPath + '?' + new URLSearchParams({ eventId });
export const studyLink = (eventId: string) => radarPath + '?' + new URLSearchParams({ view: 'agent', study: eventId });
export const themeLink = (topic: string) => radarPath + '?' + new URLSearchParams({ view: 'themes', topic });
export const filters = {
  active: '跟踪中', opportunity: '机会线索', risk: '风险提示', reports: '已有研判', checked: '已有复核',
  priority: '重点', unread: '未读', history: '已结束', all: '全部',
};
export function queueFilter(query: URLSearchParams) {
  const filter = query.get('filter');
  return filter && Object.hasOwn(filters, filter) ? filter : query.has('eventId') ? 'all' : 'active';
}
export const loadSignals = ({ request }: LoaderFunctionArgs) => {
  const raw = new URL(request.url).searchParams;
  const overview = raw.get('view') === 'paths' ||
    !['view', 'filter', 'before', 'eventId'].some(key => raw.has(key));
  const review = overview || raw.get('view') === 'review' || raw.get('view') === 'agent';
  const params = raw.get('view') === 'themes' || review ? new URLSearchParams() : raw;
  const query = new URLSearchParams({ filter: queueFilter(params) });
  if (review) query.set('review', 'true');
  const study = raw.get('study');
  if (raw.get('view') === 'agent' && study && /^[a-f0-9]{32}$/.test(study)) {
    query.set('filter', 'all');
    query.set('eventId', study);
  }
  for (const key of ['before', 'eventId']) {
    const value = params.get(key);
    if (value && /^[a-f0-9]{32}$/.test(value)) query.set(key, value);
  }
  return readResearch<Dashboard>('/radar?' + query, { signal: request.signal, cache: 'no-store' });
};
export const readInbox = (signal: AbortSignal) => readResearch<Inbox>('/radar/inbox', { signal, cache: 'no-store' });

async function update<T>(endpoint: 'policy' | 'seen', data: unknown, signal: AbortSignal) {
  const response = await fetch(researchApi + '/radar/' + endpoint, {
    method: 'POST', cache: 'no-store', signal,
    headers: { 'Content-Type': 'application/json', 'X-Richman-Action': 'research' },
    body: JSON.stringify(data),
  });
  if (!response.ok) throw new Response(null, { status: response.status });
  return await response.json() as T;
}

export async function readLocalImpact(symbols: string, signal: AbortSignal) {
  const query = new URLSearchParams({ symbols });
  const response = await fetch(researchApi + '/portfolio/alert-impact?' + query, {
    signal, cache: 'no-store', mode: 'same-origin', headers: { Accept: 'application/json', 'X-Richman-Action': 'research' },
  });
  if (!response.ok) throw new Response(null, { status: response.status });
  return await response.json() as LocalShares;
}

export const setPolicy = (policy: Policy, signal: AbortSignal) => update<Policy>('policy', policy, signal);
export const markSeen = (events: RadarEvent[], signal: AbortSignal) =>
  update<Inbox>('seen', { items: events.map(({ id, updatedAt }) => ({ id, updatedAt })) }, signal);
