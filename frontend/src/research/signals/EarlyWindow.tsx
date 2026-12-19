import { UtcTime } from '../../shared/display';
import type { EarlyDemand } from './contract';

const amount = new Intl.NumberFormat('zh-CN', { maximumFractionDigits: 2 });
const pct = (n: number) => (n > 0 ? '+' : '') + amount.format(n) + '%';

export function EarlyWindow({ data }: { data: EarlyDemand }) {
  const { first, latest, rows, referenceChanged } = data;
  const suspect = rows.slice(0, 3).some(h => h.repeated);
  const outside = rows.slice(3).some(h => h.repeated);
  const changed = referenceChanged || rows.slice(0, 3).some(h => h.firstMWh !== h.latestMWh);
  return <details className="agent-grid signal-market early-window">
    <summary>预警后首三小时 <span>较同期 {pct(first.changePct)}</span>
      <span>{suspect ? '相邻读数相同，待核实' : first.direction === 'flat' ? '未达偏离条件' : '达到偏离条件'}</span>
      {outside && <span>窗外有重复读数</span>}
      {changed && <span>缓存有变化</span>}
    </summary>
    <p>截至 <UtcTime value={data.through} />，实测 {amount.format(first.actualMWh)} MWh，
      对照前 {first.weeks} 周当地同星期、同时段中位数 {amount.format(first.usualMWh)} MWh。
      偏离门槛 {amount.format(first.thresholdPct)}%，{first.aligned} 个小时同向偏离至少 5%。</p>
    <table>
      <caption>首次采集于 <UtcTime value={data.fetchedAt} /> · MWh</caption>
      <thead><tr><th scope="col">UTC</th><th scope="col">首次</th><th scope="col">当前</th><th scope="col">范围</th></tr></thead>
      <tbody>{rows.map((h, i) => <tr key={h.hour}>
        <th scope="row">{h.hour.slice(5, 16).replace('T', ' ')}</th>
        <td>{amount.format(h.firstMWh)}{h.repeated && <small>同前时</small>}</td>
        <td>{h.latestMWh == null ? '缺' : amount.format(h.latestMWh)}</td>
        <td>{i < 3 ? '计入' : '窗外'}</td>
      </tr>)}</tbody>
    </table>
    {changed && <p>{referenceChanged && '历史对照值有变化或缺失。'}
      {latest ? '按当前缓存重算为 ' + pct(latest.changePct) + '，门槛 ' + amount.format(latest.thresholdPct) + '%。' :
        '当前缺少足够的可比数据。'}首次记录保留。</p>}
    {(suspect || outside) && <p>“同前时”表示首次采集时与上一小时相同，无法判断原因。窗外读数不计入三小时合计。</p>}
    <p>这三小时与预警前的时段没有重叠，属于后续六小时的前半段。两次核查共用数据，仅反映区域用电。</p>
  </details>;
}
