import type { PathRisk, Row } from './model';

export const choices = {
  candidate: '候选看空', original: '原规则看空', kept: '两者都看空', added: '换入看空',
  opposite: '原规则看空、候选看多', unconfirmed: '原规则看空、候选中性',
  removed: '撤下看空', any: '任一看空或缺价',
};
export const futureChoices = {
  all: '全部待验证', candidate: '候选看空', bullish: '候选看多', neutral: '候选中性', original: '原规则看空',
  kept: '两者都看空', added: '换入看空', removed: '撤下看空', changed: '两者方向不同',
};
export const results = {
  all: '全部结果', missed: '未下跌', rally: '未跌且大盘涨', lag: '跑输 SPY 却未跌',
  costly: '跌了仍未盈利', hit: '后续下跌', loss: '做空净亏损', gain: '做空净盈利',
  tail: '做空亏损至少 10%', largeGain: '做空盈利至少 10%', flipped: '收盘看跌、入场后未跌',
  jump: '单日涨幅 ≥ 10%', noJump: '单日涨幅均 < 10%', spike: '盘中逆向上涨 ≥ 10%', noSpike: '盘中逆向上涨 < 10%',
  filing: '期间有定期申报', noFiling: '期间未见定期申报', missing: '到期缺价',
};
export const order = { worst: '做空亏损优先', best: '做空盈利优先', date: '最新优先', symbol: '代码顺序' };
export const forwardOrder = { bearish: '偏空分高到低', bullish: '偏空分低到高', symbol: '代码顺序' };
export const scopes = { all: '全部判断日', complete: '两组都完整的日期', gap: '有缺口的日期' };
export const cohorts = { full: 'A、B 两组', A: 'A 组', B: 'B 组' };
type Direction = keyof typeof choices | keyof typeof futureChoices;
type Order = keyof typeof order | keyof typeof forwardOrder;

export function hasDirection(row: Row, key: Direction) {
  const a = row[2] === 'bearish', b = row[3] === 'bearish';
  switch (key) {
    case 'original': return a;
    case 'candidate': return b;
    case 'kept': return a && b;
    case 'opposite': return a && row[3] === 'bullish';
    case 'unconfirmed': return a && row[3] === 'neutral';
    case 'added': return !a && b;
    case 'removed': return a && !b;
    case 'changed': return row[2] !== row[3];
    case 'bullish': case 'neutral': return row[3] === key;
    default: return true;
  }
}

export function outcome(row: Row, key: keyof typeof results, path?: PathRisk) {
  const move = row[25], spy = row[26], net = row[31];
  if (key === 'all') return true;
  if (key === 'missing') return move == null && row[24] != null;
  if (move == null || net == null) return false;
  switch (key) {
    case 'hit': return move < 0;
    case 'missed': return move >= 0;
    case 'rally': return move >= 0 && spy != null && spy > 0;
    case 'lag': return move >= 0 && spy != null && move < spy;
    case 'costly': return move < 0 && net <= 0;
    case 'loss': return net < 0;
    case 'gain': return net > 0;
    case 'tail': return net <= -10;
    case 'largeGain': return net >= 10;
    case 'flipped': return row[34] != null && row[34] < 0 && move >= 0;
    case 'jump': case 'noJump': return !!path && (path[1] >= 10) === (key === 'jump');
    case 'spike': case 'noSpike': return !!path && (path[0] >= 10) === (key === 'spike');
    case 'filing': case 'noFiling': return !!path && !!path[3] === (key === 'filing');
  }
}

export function compareRows(a: Row, b: Row, by: Order) {
  const symbol = a[0].localeCompare(b[0], 'en'), day = b[1].localeCompare(a[1], 'en');
  switch (by) {
    case 'date': return day || symbol;
    case 'symbol': return symbol || day;
    case 'bearish': return b[4] - a[4] || symbol;
    case 'bullish': return a[4] - b[4] || symbol;
    case 'worst': case 'best': {
      const sign = by === 'worst' ? 1 : -1;
      const x = a[31], y = b[31];
      if (x == null || y == null) return Number(x == null) - Number(y == null) || day || symbol;
      return sign * (x - y) || day || symbol;
    }
  }
}

export function readings(key: string, value: number | null) {
  if (value === null) return '未取得';
  if (key === 'cover') return value.toFixed(2) + ' 天';
  if (key === 'drift') return value.toFixed(3);
  if (key === 'margin') return value.toFixed(2) + ' pp';
  return (value * 100).toFixed(2) + '%';
}
