import type { LocalShares } from './contract';

export interface LocalWeight {
  currency: string;
  tickers: string[];
  weight: number;
  exposure: number;
  firstDate: string;
  lastDate: string;
}

export function exposure(snapshot: LocalShares, symbols: string[]) {
  const wanted = new Set(symbols);
  const weights = new Map<string, LocalWeight>();
  for (const row of snapshot.shares) {
    if (!wanted.has(row.symbol)) continue;
    const currency = row.currency;
    const group = weights.get(currency) ?? {
      currency, tickers: [] as string[], weight: 0, exposure: 0, firstDate: row.priceDate, lastDate: row.priceDate,
    };
    group.weight += row.weight;
    group.exposure += row.leverageAdjusted;
    if (!group.tickers.includes(row.symbol)) group.tickers.push(row.symbol);
    if (row.priceDate < group.firstDate) group.firstDate = row.priceDate;
    if (row.priceDate > group.lastDate) group.lastDate = row.priceDate;
    weights.set(currency, group);
  }
  return {
    matched: snapshot.matched.filter(symbol => wanted.has(symbol)),
    unavailable: snapshot.unavailable,
    weights: [...weights.values()],
  };
}

type LeadRisk = {
  id: string;
  closedAt: string | null;
  validUntil: string;
  lead: { symbols: string[]; title: string; direction: string };
  assessment: { challenging: number } | null;
};

// Each quoted position belongs to exactly one currency. Repeated research
// mentions never add another position. No user data enters the research queue.
export function reviewExposure(snapshot: LocalShares, events: LeadRisk[], now: string) {
  const cutoff = Date.parse(now);
  const evidence = new Map<string, Map<string, LeadRisk>>();
  for (const event of events) {
    if (event.closedAt || !(Date.parse(event.validUntil) > cutoff)) continue;
    for (const name of event.lead.symbols) {
      if (!snapshot.matched.includes(name)) continue;
      const rows = evidence.get(name) ?? new Map<string, LeadRisk>();
      rows.set(event.id, event);
      evidence.set(name, rows);
    }
  }
  const ranked = [...evidence].map(([symbol, rows]) => {
    const related = [...rows.values()];
    const challenged = related.filter(e => (e.assessment?.challenging ?? 0) > 0);
    const conflict = related.some(e => e.lead.direction === 'risk') && related.some(e => e.lead.direction === 'opportunity');
    const flags = Number(challenged.length > 0) * 2 + Number(conflict);
    const { weights } = exposure(snapshot, [symbol]);
    return { symbol, related, challenged, conflict, weights, flags };
  }).sort((a, b) => b.flags - a.flags || b.related.length - a.related.length || a.symbol.localeCompare(b.symbol));
  const totals = exposure(snapshot, ranked.map(r => r.symbol)).weights;
  const questioned = exposure(snapshot, ranked.filter(r => r.flags).map(r => r.symbol)).weights;
  return { ranked, totals, questioned };
}
