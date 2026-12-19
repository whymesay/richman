import { LoadContributions } from './LoadContributions';
import { UtcTime } from '../../shared/display';
import type { RegionalSignal } from './contract';
import { signed } from './CycleTable';

const labels = { stale: '数据滞后 · 仅回看', flat: '未见持续分化', low: '分区偏低', high: '分区偏高' };

export function RegionPanel({ row }: { row?: RegionalSignal | null }) {
  if (!row) return <p className="signal-caption">等待 Dominion 与 PJM 同时段实测及至少三周同期对照。暂不判断分区差异。</p>;
  const hours = Math.max(0, (Date.parse(row.checkedAt) - Date.parse(row.through)) / 3_600_000);
  const values = [row.six, row.first, row.second];
  const max = Math.max(10, ...values.map(v => Math.abs(v.spreadPp)));
  return <section className="regional-panel" aria-label="分区用电对照">
    <div className="signal-split"><h2>Dominion 与其余 PJM</h2><b>{labels[row.state]}</b></div>
    <p>共同观测截至 <UtcTime value={row.through} />，距今约 {hours.toFixed(1)} 小时。以下按各地历史同期中位数比较，独立于日前预测。</p>
    <div className="regional-rows">
      {values.map((v, i) => <div key={i}>
        <strong>{['六小时合计', '前三小时', '后三小时'][i]}</strong>
        <div>Dominion <b>{signed(v.domPct, 2)}%</b></div>
        <div>其余地区 <b>{signed(v.restPct, 2)}%</b></div>
        <div className="regional-gap">
          <span aria-hidden><i style={{ width: Math.abs(v.spreadPp) / max * 50 + '%' }} data-low={v.spreadPp < 0} /></span>
          <b>{signed(v.spreadPp, 2)} 个百分点</b>
        </div>
      </div>)}
    </div>
    {row.paired && <LoadContributions data={row.paired} />}
    <details>
      <summary>分区筛选标准与时点</summary>
      <p>PJM 总区截至 <UtcTime value={row.latestGrid} />，Dominion 分区截至 <UtcTime value={row.latestRegion} />。
        对齐后六小时用电分别为分区 {row.domMWh.toLocaleString()} MWh 和其余地区 {row.restMWh.toLocaleString()} MWh。
        六小时、前三小时、后三小时各有 {values.map(v => v.weeks).join('、')} 周同期对照。</p>
      <p>分区六小时变化至少 8%，且相对其余地区同向拉开至少 8 个百分点，其他地区变化不足 5%。
        前后三小时的分区变化和同向差距还须分别达到 5% 和 5 个百分点。共同观测距今达到 24 小时后只供回看。</p>
      <p>气温差、工业排程和局部故障都可能造成分化。满足门槛仅发站内观察，六小时后与次日同刻再核对，不能据此认定数据中心用电变化。</p>
    </details>
  </section>;
}
