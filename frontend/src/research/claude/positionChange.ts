import type { FuturesSeries, PositionPoint } from './contract';
import { ratioChange } from './ratioChange';

export const participants = ['managers', 'leveraged'] as const;
export const participantNames = { managers: '资管机构', leveraged: '杠杆资金' };

function valid(point: PositionPoint) {
  return Number.isSafeInteger(point.openInterest) && point.openInterest > 0 &&
    participants.every(k => Number.isSafeInteger(point[k]) && Math.abs(point[k]) <= point.openInterest) &&
    Math.abs(point.managers + point.leveraged) <= point.openInterest;
}

function verifiedSides({ sides, managers, leveraged, openInterest }: PositionPoint) {
  if (!sides) return null;
  const { managersLong, managersShort, leveragedLong, leveragedShort } = sides;
  if (![managersLong, managersShort, leveragedLong, leveragedShort].every(n => Number.isSafeInteger(n) && n >= 0) ||
      managersLong + leveragedLong > openInterest || managersShort + leveragedShort > openInterest ||
      managersLong - managersShort !== managers || leveragedLong - leveragedShort !== leveraged) return null;
  return sides;
}

function describe(long: number, short: number) {
  if (!long && !short) return '多空均持平';
  if (!short) return long > 0 ? '仅多头增加' : '仅多头减少';
  if (!long) return short > 0 ? '仅空头增加' : '仅空头减少';
  if (long > 0) return short > 0 ? '多空同时增仓' : '多增空减';
  return short < 0 ? '多空同时减仓' : '多减空增';
}

// Symmetric product decomposition of net × (1 / open interest). Averaging
// the two orders of substitution assigns half of their interaction to each.
export function positionChange(start: PositionPoint, end: PositionPoint) {
  if (!valid(start) || !valid(end)) return null;
  const initial = verifiedSides(start), final = verifiedSides(end);
  return participants.map(k => {
    let sides = null;
    if (initial && final) {
      const long = final[`${k}Long`] - initial[`${k}Long`];
      const short = final[`${k}Short`] - initial[`${k}Short`];
      sides = { long, short, description: describe(long, short) };
    }
    const before = start[k], after = end[k];
    const from = start.openInterest, to = end.openInterest;
    const { numeratorPp: countPp, denominatorPp: interestPp, changePp } = ratioChange(before, after, from, to);
    return {
      name: participantNames[k], sides, before, after, change: after - before,
      startPct: 100 * before / from, endPct: 100 * after / to, countPp, interestPp, changePp,
      opposite: (after - before) * changePp < 0,
    };
  });
}

export function positionIntervals(series: FuturesSeries) {
  const days = series.observations;
  const breaks = new Set(series.breaks ?? []);
  return days.slice(1).map((end, i) => {
    const start = days[i];
    const gap = (Date.parse(end.date) - Date.parse(start.date)) / 86400000;
    const changes = gap > 0 && gap <= 10 && !breaks.has(end.date) ? positionChange(start, end) : null;
    return { start, end, changes };
  });
}
