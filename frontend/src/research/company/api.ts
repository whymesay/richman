import type { LoaderFunctionArgs } from 'react-router';
import { readResearch, writeResearch } from '../api';
import type { Automation, Choice, Company, Draft, Entry, Study } from './contract';

const root = '/companies';
const base = (page: Company) => root + '/' + encodeURIComponent(page.instrument.id);
export function loadCompany({ request }: LoaderFunctionArgs) {
  const query = new URLSearchParams();
  const params = new URL(request.url).searchParams;
  for (const name of ['instrument', 'peer']) {
    const value = params.get(name);
    if (value || (name === 'peer' && value === '')) query.set(name, value);
  }
  return readResearch<Company>(root + '?' + query, { signal: request.signal, cache: 'no-store' });
}
export const reminders = (signal: AbortSignal) => readResearch<Choice[]>(root + '/schedule', { signal, cache: 'no-store' });
export const history = (page: Company, id: string, signal: AbortSignal) =>
  readResearch<Entry[]>(base(page) + '/records/' + encodeURIComponent(id), { signal, cache: 'no-store' });
export const saveRecord = (page: Company, data: Draft, id: string | undefined, signal: AbortSignal) =>
  writeResearch<Entry>(base(page) + '/records', { revision: page.revision, id, data, context: page.context }, 'POST', signal);
export const archive = (page: Company, id: string, signal: AbortSignal) =>
  writeResearch<Entry>(base(page) + '/records/' + encodeURIComponent(id) + '/archive?revision=' + page.revision, undefined, 'POST', signal);
export const sync = (page: Company, signal: AbortSignal) =>
  writeResearch<{ added: number }>(base(page) + '/sync', undefined, 'POST', signal, true);
export const remember = (page: Company, question: string, ai: boolean, signal: AbortSignal) =>
  writeResearch<Entry>(base(page) + '/memory', { revision: page.revision, context: page.context, question,
    method: ai ? 'local_model' : 'rules', model: ai ? page.model : null }, 'POST', signal, ai);
export const automate = (change: Automation, signal: AbortSignal) =>
  writeResearch<void>(root + '/automation', change, 'PUT', signal, true);
export const follow = (page: Company, signal: AbortSignal) =>
  writeResearch<void>(base(page) + '/follow', { pinned: !page.agent.pinned }, 'PUT', signal, true);
export const priorStudy = (page: Company, id: string, signal: AbortSignal) =>
  readResearch<Study>(base(page) + '/study/' + encodeURIComponent(id), { signal, cache: 'no-store' });
