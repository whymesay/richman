import { UtcTime } from '../../shared/display';
import { DataTable } from '../ui';
import type { LoadPair, PairedLoad } from './contract';

const signed = new Intl.NumberFormat('zh-CN', { maximumFractionDigits: 2, signDisplay: 'exceptZero' }).format;
const number = new Intl.NumberFormat('zh-CN', { maximumFractionDigits: 2 }).format;
const columns = ['Dominion', '其余 PJM', 'PJM 合计'];
const values = (p: LoadPair) => [p.domMWh, p.restMWh, p.domMWh + p.restMWh];

export function loadChanges({ weeks, current }: PairedLoad) {
  if (weeks.length < 3 || weeks.length > 4) return null;
  const rows = weeks.map(values);
  const base = values(current).map((_, i) => rows.reduce((sum, pair) => sum + pair[i], 0) / rows.length);
  const deltas = values(current).map((v, i) => v - base[i]);
  return { base, deltas };
}

export function LoadContributions({ data }: { data: PairedLoad }) {
  const result = loadChanges(data);
  if (!result) return null;
  const { base, deltas } = result;
  const max = Math.max(1, ...deltas.map(Math.abs));
  const [dom, rest] = deltas;
  const note = dom * rest < 0 ? '两地反向变化，部分抵消。'
    : Math.abs(dom) === Math.abs(rest) ? '两地变化幅度相同。'
    : (Math.abs(dom) > Math.abs(rest) ? 'Dominion' : '其余 PJM') + ' 的电量变化更大。';
  return <div className="load-pairs">
    <h4>{data.hours} 小时电量差 · MWh</h4>
    <p>与前四周中 {data.weeks.length} 个配对完整的同期均值相比，{note}只比较电量，无法区分数据中心和其他用户。</p>
    {deltas.map((v, i) => <div key={columns[i]} className="load-delta">
      <span>{columns[i]}</span>
      <span aria-hidden className="load-bar"><i data-negative={v < 0} style={{ width: Math.abs(v) / max * 50 + '%' }} /></span>
      <b>{signed(v)}</b>
    </div>)}
    <details>
      <summary>核对配对时点与电量</summary>
      <p>按纽约当地星期和时段配对，时间显示为 UTC。各区用同一组周的均值计算差额，便于加总。上面的分区百分比分别使用中位数，不能相加。</p>
      <DataTable caption="分区电量 · MWh" labels={['窗口截止', ...columns]} numericColumns={[1, 2, 3]}>
        {[data.current, ...data.weeks].map((r, i) => <tr key={r.through}>
          <th scope="row">{i === 0 && '本期 · '}<UtcTime value={r.through} /></th>
          {values(r).map((v, j) => <td key={j} className="table-number">{number(v)}</td>)}
        </tr>)}
        <tr><th scope="row">配对周均值</th>{base.map((v, j) => <td key={j} className="table-number">{number(v)}</td>)}</tr>
      </DataTable>
    </details>
  </div>;
}
