import { UtcTime } from '../../shared/display';
import { DataTable } from '../ui';
import type { LoadShape } from './contract';
import './loadProfile.css';

const position = {
  above: '末段与前段的用电比高于此前四周',
  within: '末段与前段的用电比仍在此前四周范围内',
  below: '末段与前段的用电比低于此前四周',
};
const pct = new Intl.NumberFormat('zh-CN', { maximumFractionDigits: 3, signDisplay: 'exceptZero' });
const value = new Intl.NumberFormat('zh-CN', { maximumFractionDigits: 1 });

export function LoadProfile({ study }: { study: LoadShape }) {
  const [current] = study.windows;
  const delta = current.lastMWh - study.referenceMWh;
  return <section className="load-profile" aria-label="前后时段用电对照">
    <b>{position[study.position]}</b>
    <div className="load-profile-pair">
      <div>前 18 小时<strong>{pct.format(study.earlierPct)}%</strong><small>较同期中位数</small></div>
      <div>末 6 小时<strong>{pct.format(study.lastPct)}%</strong><small>较同期中位数</small></div>
      <div>末段相对试算值<strong>{pct.format(study.shapePct)}%</strong>
        <small>{delta < 0 ? '少 ' : delta > 0 ? '多 ' : '相差 '}{value.format(Math.abs(delta))} MWh</small></div>
    </div>
    <p>按当天前段电量和历史时段比例，末段参考值为 {value.format(study.referenceMWh)} MWh，
      实测 {value.format(current.lastMWh)} MWh。未按气温或节假日调整，不能识别算力变化。</p>
    <details>
      <summary>复算时段比例 · 4 个对照周</summary>
      <p>把截至 <UtcTime value={current.through} /> 的 24 小时拆成前后两段。
        按纽约当地时间匹配每周同一时段，用本次前段电量乘以四周电量比的中位数。此项试算和日前预测分开核对。</p>
      <DataTable caption="原预警时段与此前四周的用电量" labels={['截止日 · UTC', '前段 MWh', '末段 MWh', '末段 ÷ 前段']} numericColumns={[1, 2, 3]} stickyFirst>
        {study.windows.map(r => <tr key={r.through}>
          <th scope="row">{r.through.slice(0, 10)}</th>
          <td className="table-number">{value.format(r.earlierMWh)}</td>
          <td className="table-number">{value.format(r.lastMWh)}</td>
          <td className="table-number">{(100 * r.lastMWh / r.earlierMWh).toFixed(3)}%</td>
        </tr>)}
      </DataTable>
    </details>
  </section>;
}
