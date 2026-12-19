import type { EarningsCalendar, EarningsCalendarRow, RiskGroup } from './contract';

const eastern = new Intl.DateTimeFormat('en-CA', {
  timeZone: 'America/New_York', year: 'numeric', month: '2-digit', day: '2-digit',
});

export function earningsWindow(asOf: string, days: number) {
  const parts = Object.fromEntries(eastern.formatToParts(new Date(asOf)).map(p => [p.type, p.value]));
  const start = [parts.year, parts.month, parts.day].join('-');
  const end = new Date(Date.parse(start + 'T00:00:00Z') + (days - 1) * 86_400_000).toISOString().slice(0, 10);
  return { start, end };
}

function classify(rows: EarningsCalendarRow[], end: string) {
  // A released figure on one feed supersedes a pending copy on another.
  const released = new Set(rows.filter(r => r.actualEps != null || r.actualRevenue != null || r.actualAvailableAt)
    .map(r => r.date));
  const pending = rows.filter(r => !released.has(r.date));
  const confirmed = [...new Set(pending.filter(r => r.confirmed).map(r => r.date))].sort();
  const inside = confirmed.filter(day => day <= end);
  // Look for ambiguous dates across the full archive slice even for a short horizon.
  if (inside.length && confirmed.length > 1) return { status: '日期冲突', dates: confirmed };
  if (inside.length) return { status: '日期已确认', dates: inside };
  const tentative = [...new Set(pending.filter(r => !r.confirmed && r.date <= end).map(r => r.date))].sort();
  if (tentative.length) return { status: '日期待定', dates: tentative };
  const known = [...released].filter(day => day <= end).sort();
  if (known.length) return { status: '已见实际值', dates: known };
  return { status: '窗口内无记录', dates: [] };
}

export function earningsExposure(group: RiskGroup, calendar: EarningsCalendar, asOf: string, days: number) {
  const { start, end } = earningsWindow(asOf, days);
  const limit = earningsWindow(asOf, 30).end;
  if (group.assetClass !== 'equity' || group.demo !== (calendar.status === 'demo')) return null;
  const rows = calendar.rows.filter(r => (r.source === 'demo') === group.demo && r.date >= start && r.date <= limit);
  const holdings = group.members.map(m => ({
    id: m.instrumentId, weight: m.weightPct,
    ...classify(rows.filter(r => r.instrumentId === m.instrumentId), end),
  })).sort((a, b) => (a.dates[0] ?? 'z').localeCompare(b.dates[0] ?? 'z') || a.id.localeCompare(b.id));
  const weightsValid = new Set(group.members.map(m => m.priceDate)).size === 1
    && holdings.every(h => h.weight != null && Number.isFinite(h.weight) && h.weight >= 0 && h.weight <= 100)
    && Math.abs(holdings.reduce((total, h) => total + (h.weight ?? 0), 0) - 100) < 1e-6;
  const confirmed = holdings.filter(h => h.status === '日期已确认');
  const byDay = new Map<string, number>();
  let weight = 0;
  for (const h of confirmed) {
    weight += h.weight ?? 0;
    byDay.set(h.dates[0], (byDay.get(h.dates[0]) ?? 0) + (h.weight ?? 0));
  }
  const peak = [...byDay].sort((a, b) => b[1] - a[1])[0];
  return {
    holdings, confirmed: confirmed.length, weightsValid,
    weight: weightsValid && confirmed.length ? weight : null,
    peak: weightsValid && peak ? { day: peak[0], weight: peak[1] } : null,
  };
}
