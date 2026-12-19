import type { PublicFact } from './contract';

type Balances = { assets: number; obligations: number; receivables: number; inventory: number };

export function stressCoverage(row: Balances, delayPct: number, inventoryPct: number) {
  // Source amounts are in whole millions. Divide first so even the largest
  // eligible statement can be adjusted by integer percentages exactly.
  const delayed = row.receivables / 100 * delayPct;
  const held = row.inventory / 100 * inventoryPct;
  const available = row.assets - delayed - held;
  return { delayed, held, coverage: available / row.obligations, buffer: available - row.obligations };
}

export function capitalRows(facts: PublicFact[]) {
  if (facts.length % 14) return [];
  const rows = [];
  for (let offset = 0; offset < facts.length; offset += 7) {
    const { date, label, source, url } = facts[offset];
    const latest = offset % 14 === 0;
    const symbol = label.split(' · ')[0];
    const titles = ['流动资产合计', '流动负债合计', symbol === 'MU' ? '应收款项' : '应收账款净额',
      '存货', '营运资金', '流动比率', '剔除应收与存货后覆盖倍数'];
    const block = facts.slice(offset, offset + 7);
    if (block.some((f, i) => f.label !== symbol + ' · ' + titles[i] || f.date !== date ||
      f.unit !== (i < 5 ? 'USD' : '倍') || f.source !== source || f.url !== url || !Number.isFinite(f.value))) return [];
    const [assets, obligations, receivables, inventory, working, ratio, floor] = block.map(f => f.value);
    if (![assets, obligations, receivables, inventory].every(n => Number.isSafeInteger(n) && n >= 0 && n % 1e6 === 0)
      || !assets || !obligations || receivables + inventory > assets || assets - obligations !== working
      || Math.abs(assets / obligations - ratio) > .0000501
      || Math.abs((assets - receivables - inventory) / obligations - floor) > .0000501) return [];
    const previous = rows[rows.length - 1];
    if (latest ? rows.some(r => r.symbol === symbol) :
      previous.symbol !== symbol || previous.url !== url || previous.date <= date) return [];
    rows.push({ symbol, date, url, offset, latest, assets, obligations, receivables, inventory, working, ratio, floor });
  }
  return rows;
}
