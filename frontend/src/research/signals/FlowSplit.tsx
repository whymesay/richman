import { UtcTime } from '../../shared/display';
import { DataTable } from '../ui';
import type { RadarEvent } from './contract';

const number = new Intl.NumberFormat('zh-CN', { signDisplay: 'exceptZero', maximumFractionDigits: 2 });
const amount = (value: number) => number.format(value / 100);
const labels = ['长期证券合计', '中长期国债', '机构债', '公司及其他债券', '股票'];

export function FlowSplit({ split }: { split: NonNullable<RadarEvent['flowSplit']> }) {
  const [current, ...prior] = split.months;
  const baseline = prior.reduce((s, row) => s + row.total[0], 0) / 3;
  const other = current.total[0] - current.official[0];
  const aligned = current.total.slice(1).filter(value => value * current.total[0] > 0).length;
  const driver = current.total.reduce((best, value, i) =>
    i && Math.sign(current.total[0]) * value > Math.sign(current.total[0]) * current.total[best] ? i : best, 1);
  return <section aria-label="境外净交易拆分" className="signal-capital">
    <h3>{current.month.slice(0, 7)} · {split.reversal ? '境外净交易反转，主要来自其余投资者' : '境外净交易拆分'}</h3>
    <p>此前三个月平均每月 {amount(baseline)} 亿美元，本月 {amount(current.total[0])} 亿美元。
      官方机构 {amount(current.official[0])} 亿，其余境外投资者 {amount(other)} 亿。
      四类资产中有 {aligned} 类与合计同向，{labels[driver]}贡献最大（{amount(current.total[driver])} 亿）。</p>
    <details>
      <summary>逐月核对官方机构与其余投资者 · 亿美元</summary>
      <DataTable caption="美国财政部 TIC · 境外长期证券净交易（亿美元）" labels={['统计月', '合计', '官方机构', '其余']} numericColumns={[1, 2, 3]}>
        {[...split.months].reverse().map(row => <tr key={row.month}><th scope="row">{row.month.slice(0, 7)}</th>
          {[row.total[0], row.official[0], row.total[0] - row.official[0]].map((n, i) =>
            <td key={i} className="table-number">{amount(n)}</td>)}</tr>)}
      </DataTable>
      <DataTable caption="当月分项净交易（亿美元）" labels={['当月分项', '合计', '官方机构', '其余']} numericColumns={[1, 2, 3]}>
        {current.total.map((n, i) => i === 0 ? null : <tr key={i}><th scope="row">{labels[i]}</th>
          {[n, current.official[i], n - current.official[i]].map((v, j) =>
            <td key={j} className="table-number">{amount(v)}</td>)}</tr>)}
      </DataTable>
      <p>净买入为正，净卖出为负。其余用合计减官方机构计算，无法据此识别具体买卖方。
        只比较净交易，排除估值变化。基线不含当月，分项可能有舍入差。</p>
      <small>预警前入库于 <UtcTime value={split.retrievedAt} />。统计月份和发布时间不同。</small>
    </details>
  </section>;
}
