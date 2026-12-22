import { readIntraday } from './api';
import type { IntradayPoint, IntradaySeries } from './contract';
import { marketDate } from './latestQuote';

export type Phase = IntradayPoint['phase'];
export const phases: Record<Phase, string> = { premarket: '盘前', regular: '常规', afterhours: '盘后', utc: 'UTC 日' };
export const stockPhases: Exclude<Phase, 'utc'>[] = ['premarket', 'regular', 'afterhours'];
export const phaseIndex = (phase: Phase) => phase === 'utc' ? -1 : stockPhases.indexOf(phase);

function validSeries(data: IntradaySeries, id: string) {
  if (data.instrumentId !== id || !data.source || data.source === 'demo' || !data.points.length || data.points.length > 1440) return false;
  const crypto = id.startsWith('CRYPTO:');
  if (data.intervalMinutes !== (crypto ? 5 : 1) || (data.previousClose != null &&
      (!Number.isFinite(data.previousClose) || data.previousClose <= 0))) return false;
  const now = Date.now();
  const interval = data.intervalMinutes * 60_000;
  const dayOf = (stamp: string) => {
    // Bars are end-stamped. 00:00 UTC can be the last point of the preceding trading day.
    const start = new Date(Date.parse(stamp) - interval);
    return crypto ? start.toISOString().slice(0, 10) : marketDate(start);
  };
  if (dayOf(data.points[0].asOf) !== data.sessionDate || dayOf(data.points.at(-1)!.asOf) !== data.sessionDate) return false;
  return data.points.every(({ price, asOf, phase }, index) => {
    const t = Date.parse(asOf);
    const previous = data.points[index - 1];
    return (crypto ? phase === 'utc' : phaseIndex(phase) >= 0) && Number.isFinite(price) && price > 0 &&
      t <= now && t % interval === 0 && (!previous || (t > Date.parse(previous.asOf) &&
        phaseIndex(phase) >= phaseIndex(previous.phase)));
  });
}

// The server cache can outlive UTC midnight. US after-hours still belongs
// to the New York trading day, but crypto starts a fresh chart at 00:00.
export function currentSession(series?: IntradaySeries | null) {
  if (series?.instrumentId.startsWith('CRYPTO:') &&
      series.sessionDate !== new Date().toISOString().slice(0, 10)) return null;
  return series ?? null;
}

export async function readSession(id: string, signal: AbortSignal) {
  const next = await readIntraday(id, signal);
  if (next && !validSeries(next, id)) throw new Error('invalid_session_series');
  return currentSession(next);
}

export function earlierSession(next: IntradaySeries | null, last: IntradaySeries) {
  return !next || next.sessionDate < last.sessionDate ||
    Date.parse(next.points.at(-1)!.asOf) < Date.parse(last.points.at(-1)!.asOf);
}
