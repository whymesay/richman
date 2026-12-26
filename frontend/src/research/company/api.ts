import type { LoaderFunctionArgs } from 'react-router';
import { readResearch, writeResearch } from '../api';
import type { ForwardReview, JudgmentBook, JudgmentHorizon, JudgmentPage, JudgmentRow } from '../../stocks/contract';
import type { Automation, Choice, Company, CompanyQuality, Draft, Entry, Filing, QualityHistory, QualityScreen, Study } from './contract';

const root = '/companies';
const base = (page: Company) => root + '/' + encodeURIComponent(page.instrument.id);

function coherentJudgment(row: JudgmentRow, expected: string, demo: boolean) {
  const { current, financials, experiment: trial } = row;
  if (row.residualVol63Pct != null && (!Number.isFinite(row.residualVol63Pct) || row.residualVol63Pct < 0 ||
    current?.sessionDate !== expected || row.benchmarkThrough !== expected)) return false;
  if (trial && (demo || !current?.direction || trial.sessionDate !== expected || trial.trainedThrough >= expected ||
    trial.horizon !== 20 || trial.rule !== 'downside-v2' || !/^[0-9a-f]{64}$/.test(trial.modelId) ||
    !(trial.score >= 0 && trial.score <= 1 && trial.bullBelow > 0 && trial.bullBelow <= .45 &&
      trial.bearAbove >= .50 && trial.bearAbove < 1) ||
    trial.direction !== (trial.score >= trial.bearAbove ? 'bearish' : trial.score <= trial.bullBelow ? 'bullish' : 'neutral') ||
    !Array.isArray(trial.drivers) || trial.drivers.some(d => !Number.isFinite(d.effect)))) return false;
  if (!current) return !financials;
  if (current.financialDate !== (financials?.available ?? null) ||
    (financials && (financials.available >= current.sessionDate || financials.filed > financials.available))) return false;
  return current.direction == null ? !!current.issue : (!current.issue && current.sessionDate === expected &&
    row.benchmarkThrough === expected && current.trend && current.strength && current.operations && current.valuation &&
    current.pe != null && current.pe > 0 && financials && (financials.eps ?? 0) > 0);
}

export async function readJudgments(demo: boolean, horizon: JudgmentHorizon, signal: AbortSignal) {
  const path = root + '/judgments' + (horizon === 20 ? '' : '?horizon=' + horizon);
  const book = await readResearch<JudgmentBook>(path, { signal, cache: 'no-store' });
  if (book.demo !== demo || book.rule !== 'consensus-v1' || book.horizon !== horizon ||
      new Set(book.rows.map(r => r.instrumentId)).size !== book.rows.length ||
      book.rows.some(r => !coherentJudgment(r, book.expected, demo))) throw new Response(null, { status: 502 });
  return book;
}

export async function readJudgment(id: string, demo: boolean, horizon: JudgmentHorizon, brief: boolean, signal: AbortSignal) {
  const url = root + '/' + encodeURIComponent(id) + '/judgment?' + new URLSearchParams({
    horizon: String(horizon), brief: String(brief),
  });
  const page = await readResearch<JudgmentPage>(url, { signal, cache: 'no-store' });
  const review = page.validation;
  const live = page.row.current;
  const center = page.scenarios.find(item => !item.priceChangePct && !item.epsChangePct);
  if (page.demo !== demo || page.rule !== 'consensus-v1' || page.row.instrumentId !== id || page.horizon !== horizon ||
      (brief && (page.forward || review || page.scenarios.length)) ||
      (!brief && live?.direction && (center?.direction !== live.direction || center.price !== live.close ||
        center.eps !== page.row.financials?.eps || center.pe !== live.pe || center.peRankPct !== live.peRankPct ||
        center.valuation !== live.valuation || center.trend !== live.trend || center.strength !== live.strength)) ||
      !coherentJudgment(page.row, page.expected, demo) || (!brief && !!page.row.current !== !!review) ||
      (page.forward && (demo || page.forward.entries.some(({ saved }) => saved.instrumentId !== id || saved.rule !== page.rule))) ||
      (review && (review.horizon !== horizon || review.samples.some(({ call, entryDate, endDate }) =>
        call.issue || !call.direction || !call.financialDate || page.filings[call.financialDate]?.available !== call.financialDate ||
        page.filings[call.financialDate].filed > call.financialDate ||
        call.financialDate >= call.sessionDate || call.sessionDate >= entryDate || entryDate > endDate ||
        !page.row.current || endDate > page.row.current.sessionDate)))) throw new Response(null, { status: 502 });
  return page;
}

export const updateJudgmentPrices = (id: string, signal: AbortSignal) =>
  writeResearch<Record<string, boolean>>(root + '/' + encodeURIComponent(id) + '/judgment/prices', undefined, 'POST', signal, true);

export const recordJudgment = (page: JudgmentPage, signal: AbortSignal) =>
  writeResearch<ForwardReview>(root + '/' + encodeURIComponent(page.row.instrumentId) + '/judgment/forward',
    { version: page.row.version, horizon: page.horizon }, 'POST', signal, true);

export async function readQualityScreen(demo: boolean, signal: AbortSignal) {
  const screen = await readResearch<QualityScreen>(root + '/quality', { signal, cache: 'no-store' });
  if (screen.demo !== demo || screen.rows.some(row => row.demo !== demo) ||
      new Set(screen.rows.map(row => row.instrumentId)).size !== screen.rows.length) {
    throw new Response(null, { status: 502 });
  }
  return screen;
}

export async function readCompanyQuality(instrument: string, signal: AbortSignal) {
  const quality = await readResearch<CompanyQuality>(root + '/' + encodeURIComponent(instrument) + '/quality',
    { signal, cache: 'no-store' });
  if (quality.instrumentId !== instrument) throw new Response(null, { status: 502 });
  return quality;
}

export async function readQualityHistory(instrument: string, demo: boolean, source: Filing['source'] | null, signal: AbortSignal) {
  const url = root + '/' + encodeURIComponent(instrument) + '/quality/history';
  const history = await readResearch<QualityHistory>(url + (source ? '?' + new URLSearchParams({ source }) : ''),
    { signal, cache: 'no-store' });
  if (history.instrumentId !== instrument || history.demo !== demo || (source && source !== history.source) ||
      history.rows.some(row => row.instrumentId !== instrument || row.demo !== demo || !row.current ||
        row.current.source !== history.source || (row.current.source === 'demo') !== demo) ||
      new Set(history.rows.map(r => r.current?.end)).size !== history.rows.length) {
    throw new Response(null, { status: 502 });
  }
  return history;
}

export function loadCompany({ request }: LoaderFunctionArgs) {
  return readCompany(new URL(request.url).searchParams, request.signal);
}

export async function readCompany(params: URLSearchParams, signal: AbortSignal) {
  const query = new URLSearchParams();
  for (const name of ['instrument', 'peer']) {
    const value = params.get(name);
    if (value || (name === 'peer' && value === '')) query.set(name, value);
  }
  const page = await readResearch<Company>(root + '?' + query, { signal, cache: 'no-store' });
  const instrument = query.get('instrument');
  if (instrument && page.instrument.id !== instrument) throw new Response(null, { status: 502 });
  return page;
}
export const reminders = (signal: AbortSignal) => readResearch<Choice[]>(root + '/schedule', { signal, cache: 'no-store' });
export const history = (page: Company, id: string, signal: AbortSignal) =>
  readResearch<Entry[]>(base(page) + '/records/' + encodeURIComponent(id), { signal, cache: 'no-store' });
export const saveRecord = (page: Company, data: Draft, id: string | undefined, signal: AbortSignal) =>
  writeResearch<Entry>(base(page) + '/records', { revision: page.revision, id, data, context: page.context }, 'POST', signal);
export const archive = (page: Company, id: string, signal: AbortSignal) =>
  writeResearch<Entry>(base(page) + '/records/' + encodeURIComponent(id) + '/archive?revision=' + page.revision, undefined, 'POST', signal);
export const syncCompany = (instrument: string, signal: AbortSignal) =>
  writeResearch<{ added: number }>(root + '/' + encodeURIComponent(instrument) + '/sync', undefined, 'POST', signal, true);
export const sync = (page: Company, signal: AbortSignal) => syncCompany(page.instrument.id, signal);
export const remember = (page: Company, question: string, ai: boolean, signal: AbortSignal) =>
  writeResearch<Entry>(base(page) + '/memory', { revision: page.revision, context: page.context, question,
    method: ai ? 'local_model' : 'rules', model: ai ? page.model : null }, 'POST', signal, ai);
export const automate = (change: Automation, signal: AbortSignal) =>
  writeResearch<void>(root + '/automation', change, 'PUT', signal, true);
export const follow = (page: Company, signal: AbortSignal) =>
  writeResearch<void>(base(page) + '/follow', { pinned: !page.agent.pinned }, 'PUT', signal, true);
export const priorStudy = (page: Company, id: string, signal: AbortSignal) =>
  readResearch<Study>(base(page) + '/study/' + encodeURIComponent(id), { signal, cache: 'no-store' });
