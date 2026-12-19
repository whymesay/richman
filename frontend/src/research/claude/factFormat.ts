import type { PublicFact } from './contract';

export const triggers = { increase: '上升', decrease: '下降', change: '发生变化' };

const number = new Intl.NumberFormat('zh-CN', { maximumFractionDigits: 8 });

export function amount(fact: PublicFact) {
  if (fact.unit === 'USD' && Math.abs(fact.value) >= 1e8) return number.format(fact.value / 1e8) + ' 亿美元';
  return number.format(fact.value) + (fact.unit === '%' ? '' : ' ') + fact.unit;
}

export function period(f: PublicFact) {
  return f.start ? f.start + ' 至 ' + f.date : f.date;
}
