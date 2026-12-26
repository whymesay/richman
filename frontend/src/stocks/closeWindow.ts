import type { CompanyQuality } from '../research/company/contract';
import type { DailyBar, Overview } from './contract';
import { marketDate } from './latestQuote';

export function confirmedSignal({ instrument, bars, outlook, marketMeta }: Overview) {
  const last = bars.at(-1);
  const signal = outlook?.signal;
  return instrument.assetClass === 'equity' && marketMeta.status === 'fresh' && outlook?.status === 'ready' &&
    signal && last && signal.sessionDate === last.sessionDate && signal.close === last.close ? signal : null;
}

function relativeCloses(overview: Overview, path: DailyBar[], pct: number) {
  const reference = overview.outlook?.relative;
  if (!reference || reference.benchmarkId !== 'ARCX:SPY' || !reference.snapshotId ||
      !reference.source || overview.instrument.currency !== 'USD' || overview.instrument.id === reference.benchmarkId ||
      (reference.source === 'demo') !== (overview.marketMeta.source === 'demo')) return null;
  const prices = reference.closeByDate;
  if (!prices || path.some(({ sessionDate: day }) => !Number.isFinite(prices[day]) || prices[day] <= 0)) return null;
  const start = prices[path[0].sessionDate], end = prices[path.at(-1)!.sessionDate];
  const change = (end - start) * 100 / start;
  return { start, end, pct: change, excess: pct - change, source: reference.source };
}

// `sessions` is the exchange-calendar-validated suffix, not a calendar-day count.
// Use only this overview's adjusted closes and this exact SPY snapshot.
export function closeWindow(overview: Overview, index: number) {
  const { bars, outlook } = overview;
  if (!outlook || !confirmedSignal(overview) || !Number.isInteger(index) ||
      index < Math.max(0, bars.length - outlook.sessions) || index >= bars.length - 1) return null;
  const path = bars.slice(index);
  let peak = path[0].close, drawdown = 0;
  for (const [i, bar] of path.entries()) {
    if (!Number.isFinite(bar.close) || bar.close <= 0 || (i && bar.sessionDate <= path[i - 1].sessionDate)) return null;
    peak = Math.max(peak, bar.close);
    drawdown = Math.min(drawdown, (bar.close - peak) / peak * 100);
  }
  const change = (i: number) => path[i] ? (path[i].close - path[0].close) * 100 / path[0].close : null;
  const pct = change(path.length - 1)!;
  const benchmark = relativeCloses(overview, path, pct);
  return { sessions: path.length - 1, pct, drawdown, after5: change(5), after20: change(20), benchmark };
}

export function filingWindow(overview: Overview, quality: CompanyQuality, rolling: boolean) {
  const { current, prior, rollingEvidence } = quality;
  const { instrument, bars, outlook, marketMeta } = overview;
  const signal = confirmedSignal(overview);
  const day = rolling ? quality.rolling?.comparisonAfter : quality.comparisonAfter;
  if (!day || !current || !prior || !['ready', 'partial'].includes(quality.status) ||
      instrument.id !== quality.instrumentId || current.source !== prior.source ||
      quality.demo !== (marketMeta.source === 'demo') || quality.demo !== (current.source === 'demo') ||
      (rolling && !rollingEvidence) || !outlook || !signal || signal.sessionDate <= day) return null;
  const terms = rolling && rollingEvidence ? [...rollingEvidence.current.terms, ...rollingEvidence.prior.terms] : [];
  const inputs = [current, prior, ...terms];
  const unknown = inputs.some(row => !row.filedKnown);
  const observed = inputs.reduce((date, row) => {
    if (!row.observed) return date;
    const stamp = Date.parse(row.observed);
    const at = Number.isFinite(stamp) ? marketDate(stamp) : '';
    return at > date ? at : date;
  }, '');
  const info = { day, unknown, collectedLater: observed > day ? observed : null };
  // A day-only filing may be after hours. Require the close just before
  // the candidate too, so truncated history cannot invent a first session.
  const index = bars.findIndex(bar => bar.sessionDate > day);
  if (index <= Math.max(0, bars.length - outlook.sessions)) return { ...info, status: 'missing' } as const;
  const first = bars[index], last = bars.at(-1)!;
  if (index === bars.length - 1) return { ...info, first, status: 'waiting' } as const;
  const window = closeWindow(overview, index);
  if (!window) return { ...info, status: 'missing' } as const;
  return { ...info, ...window, status: 'ready', first, last, overlaps: signal.referenceDate < first.sessionDate } as const;
}
