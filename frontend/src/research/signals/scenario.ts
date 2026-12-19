import type { LocalShares, RadarEvent } from './contract';

export function connections(events: RadarEvent[]) {
  const bySymbol = new Map<string, RadarEvent[]>();
  for (const e of events) {
    if (e.closedAt) continue;
    for (const name of new Set(e.lead.symbols)) {
      if (!/^[A-Z0-9.-]{1,16}$/.test(name)) continue;
      const related = bySymbol.get(name) ?? [];
      if (!related.some(item => item.id === e.id)) related.push(e);
      bySymbol.set(name, related);
    }
  }
  return [...bySymbol].map(([name, related]) => {
    const labels = new Set(related.map(e => e.lead.direction));
    return {
      name, related, conflict: labels.has('opportunity') && labels.has('risk'),
      themes: new Set(related.map(e => e.lead.category)).size,
    };
  }).sort((a, b) => Number(b.conflict) - Number(a.conflict) || b.themes - a.themes ||
    b.related.length - a.related.length || a.name.localeCompare(b.name));
}

export type Position = Pick<LocalShares['shares'][number], 'symbol' | 'weight' | 'leverageAdjusted'>;
export type Changes = Map<string, number>;

export function shockScenario(rows: Position[], changes: Changes) {
  let weight = 0, exposure = 0, gains = 0, losses = 0;
  const contributions = new Map<string, number>();
  for (const row of rows) {
    if (!changes.has(row.symbol)) continue;
    const shift = changes.get(row.symbol)!;
    if (![row.weight, row.leverageAdjusted, shift].every(Number.isFinite) || Math.abs(shift) > 25 ||
        row.weight < 0 || row.leverageAdjusted < 0) return null;
    const impact = row.leverageAdjusted * shift;
    if (impact < 0) losses += impact;
    else gains += impact;
    weight += row.weight;
    exposure += row.leverageAdjusted;
    contributions.set(row.symbol, (contributions.get(row.symbol) ?? 0) + impact);
  }
  if (weight > 1 + 1e-9 || ![weight, exposure, gains, losses].every(Number.isFinite)) return null;
  const ranked = [...contributions].sort((a, b) => a[1] - b[1]);
  return { weight, exposure, gains, losses, total: gains + losses, ranked };
}
