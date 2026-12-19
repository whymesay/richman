import { breakdown, positionShift } from './capitalBreakdown';
import type { RadarEvent } from './contract';

export const themes = { compute: '算力与现金流', capital: '股票资金', funding: '银行融资', policy: '议息传导', risk: '标的风险' };
export type Theme = keyof typeof themes;

export function relatedTheme(topic: string, symbols: string[]): Theme | null {
  if (['issuerRelease', 'nvda', 'nuclearSupply', 'chipDivergence', 'capexCycle', 'MSFT', 'MU', 'NVDA', 'grid', 'gridDemand', 'gridAhead', 'regional'].includes(topic)) return 'compute';
  if (['policyNotice', 'fed', 'macroFirst', 'inflation', 'fedStatement', 'policySplit', 'curve', 'realRates'].includes(topic)) return 'policy';
  if (['rateTransmission', 'reserves', 'funding', 'sofrTail'].includes(topic)) return 'funding';
  if (['positions', 'flows', 'etf', 'capitalRotation'].includes(topic) && symbols.includes('SPY')) return 'capital';
  return null;
}

export function selectEvent(events: RadarEvent[], topic: string) {
  return events.filter(e => e.lead.topic === topic && !e.closedAt)
    .sort((a, b) => b.lead.observedAt.localeCompare(a.lead.observedAt) || b.openedAt.localeCompare(a.openedAt))[0];
}

export function modelCash(event: RadarEvent, operatingPct: number, spendPct: number) {
  const packet = event.lead.packet;
  const row = event.cycle?.find(r => r.symbol === 'MSFT');
  if (!row || !packet || packet.focus !== 'capexCycle' || packet.facts.length !== 29 ||
      ![operatingPct, spendPct].every(n => Number.isFinite(n) && n >= -50 && n <= 50)) return null;
  const [cash, spend, priorCash, priorSpend] = [2, 3, 6, 7].map(i => packet.facts[i]);
  if (![cash, spend, priorCash, priorSpend].every((f, i) => f.unit === 'USD' && f.source === cash.source &&
    f.filed === row.filed && f.date === (i < 2 ? row.end : row.prior) &&
    f.label === (i % 2 ? '购置固定资产支出' : '经营现金流') && Number.isSafeInteger(f.value) && f.value >= 0) ||
    !cash.value || cash.value - spend.value !== row.remainingCash ||
    priorCash.value - priorSpend.value !== row.priorRemainingCash) return null;
  const purchases = spend.value * (1 + spendPct / 100);
  const operations = cash.value * (1 + operatingPct / 100);
  const after = operations - purchases;
  return {
    operations, purchases, after,
    delta: after - row.remainingCash, priorDelta: after - row.priorRemainingCash,
    target: purchases + row.priorRemainingCash,
    requiredPct: ((purchases + row.priorRemainingCash) / cash.value - 1) * 100,
  };
}

export function equitySignals(events: RadarEvent[]) {
  const rows = [];
  for (const topic of ['positions', 'flows', 'etf']) {
    const event = selectEvent(events, topic);
    const p = event?.lead.packet;
    if (!p || p.focus !== topic || !event.lead.symbols.includes('SPY')) continue;
    const table = breakdown(p);
    if (!table || (topic === 'positions' && !table.title.startsWith('标普 500 E-mini ·'))) continue;
    for (const item of table.items) {
      if (topic === 'flows' && item.name !== '股票') continue;
      if (topic === 'etf' && item.name !== '公司股票') continue;
      const { left, right, refs } = item;
      const label = topic === 'positions' ? '标普 500 E-mini · ' + item.name :
        topic === 'flows' ? '境外净买入美国股票' : 'ETF 净取得公司股票';
      const trend = topic === 'positions' ? positionShift(left, right) : right > left ? '较基准增加' : right < left ? '较基准减少' : '与基准相同';
      rows.push({ topic, left, right, refs, label, trend, event, delta: right - left, basis: table.basis, columns: table.columns });
    }
  }
  return rows;
}
