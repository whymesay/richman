import { sourceLabel } from '../../shared/sourceLabel';
import { downloadCsv } from '../downloadCsv';
import { categories, exclusionReasons } from './contract';
import type { WealthLine, WealthOverview, WealthValuation } from './contract';

const origin = (value: WealthValuation) => value.demo ? '本地样例' : '个人账本';

export function exportAssets(value: WealthValuation, rows: WealthLine[], recordedAt: string | null = null) {
  const { currency, rates } = value;
  const name = recordedAt ? `snapshot-${recordedAt.slice(0, 10)}` : 'assets';
  downloadCsv(`${name}-${currency}`, [
    '名称', '类别', '原币金额', '原币', '折合净值', '显示币种', '计价状态', '数据来源',
    '价格或记录时间 UTC', '折算依据', '快照时间 UTC', '账本',
  ], rows.map(row => {
    const signed = row.excluded || row.value === null ? null : row.category === 'liability' ? -row.value : row.value;
    const references = row.excluded || !row.amount || row.currency === currency ? '' : rates
      .filter(rate => rate.quote === currency || rate.quote === row.currency)
      .map(rate => `USD/${rate.quote} ${rate.rate} · ${rate.day} · ${sourceLabel[rate.source] ?? rate.source}`).join(' / ');
    return [
      row.name, categories[row.category], row.amount, row.currency, signed, currency,
      row.excluded ? exclusionReasons[row.excluded] : '已计入',
      row.source === 'manual' ? '手动录入' : row.source && (sourceLabel[row.source] ?? row.source),
      row.updatedAt, references, recordedAt, origin(value),
    ];
  }), [0]);
}

export function exportHistory({ current, history }: WealthOverview) {
  downloadCsv(`net-worth-${current.currency}`, ['记录时间 UTC', '显示币种', '总资产', '总负债', '净资产', '账本'],
    history.map(row => [row.recordedAt, current.currency, row.assets, row.liabilities, row.netWorth, origin(current)]));
}
