import { UtcTime } from '../../shared/display';
import { DataTable } from '../ui';
import type { GridQuality } from './contract';

const value = (n: number | null) => n == null ? '缺' : n.toLocaleString('zh-CN');
const sign = new Intl.NumberFormat('zh-CN', { signDisplay: 'exceptZero', maximumFractionDigits: 2 });

export function GridReadings({ quality }: { quality: GridQuality }) {
  const { retained, rows, changed, recent } = quality;
  const repeats = rows.filter(r => r.repeated);
  const last = repeats.at(-1);
  return <section className="signal-capital" aria-label="逐小时读数核查">
    {last && <p><b>实测与前一小时相同 · {repeats.length} 处</b>　最近一处 <UtcTime value={last.at} />，
      均为 {value(last.actual)} MWh。同值可能是真实读数，原窗口保留。</p>}
    {retained && <p>同时剔除同值的后一小时和历史对照中的相应时段，剩余 {retained.hours} 小时实测
      {value(retained.actualMWh)} MWh，较 {retained.weeks} 周同期中位数
      <strong> {sign.format(retained.changePct)}%</strong>。这项试算不触发预警。</p>}
    <details>
      <summary>最近六小时明细 · 过去 24 小时记录到 {changed} 项数据更新</summary>
      <DataTable caption="PJM 用电量（MWh）" labels={['时段截止（UTC）', '实测', '日前预测']} numericColumns={[1, 2]}>
        {rows.map(r => <tr key={r.at}><th scope="row">{r.at.slice(5, 16).replace('T', ' ')}</th>
          <td className="table-number">{value(r.actual)}{r.repeated && ' · 同前时'}</td>
          <td className="table-number">{value(r.forecast)}</td></tr>)}
      </DataTable>
      <p>只比较相邻两次采集中重叠的最近七天。实测和日前预测分开计数，缺值不填零。最多列出最近十二项。</p>
      {recent.map(row => <p key={row.hour + row.series + row.observed}>
        <UtcTime value={row.observed} /> 采集 · {row.hour.slice(5, 16).replace('T', ' ')} UTC
        {row.series === 'D' ? ' 实测' : ' 日前预测'} · {value(row.previous)} → {value(row.latest)} MWh
      </p>)}
    </details>
  </section>;
}
