import type { CashColumn } from './contract';

export const cashRows = [
  ['income', '净利润'], ['depreciation', '折旧和无形资产摊销'], ['compensation', '股份支付'],
  ['equity', '股权投资损益调整'], ['receivables', '应收款项'], ['inventories', '存货'],
  ['payables', '应付账款及应计费用'], ['current', '其他流动负债'], ['noncurrent', '其他非流动负债'],
  ['other', '其他'], ['operatingCash', '经营现金流'],
] as const;

export function cashLines(current: CashColumn, prior?: CashColumn) {
  const columns = prior ? [prior, current] : [current];
  return [
    '经营现金流量表 · 美元 · ' + columns.map(x => x.end).join(' / '),
    ...cashRows.map(([key, label]) => label + '　' + columns.map(x => x[key]).join(' / ')),
    '经营现金流减净利润　' + columns.map(x => x.operatingCash - x.income).join(' / '),
    '仅扣除本季其他非流动负债调整后的差额　' + (current.operatingCash - current.income - current.noncurrent) +
    ' 美元。静态测算，不能据此推断下季回款或负债性质。',
  ];
}
