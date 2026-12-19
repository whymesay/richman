import { useState } from 'react';
import { DataTable } from '../ui';
import { downloadCsv } from '../downloadCsv';
import type { MonthlyLevel } from './contract';
import { cpiHistory, cpiScenario } from './cpiChange';

const signed = new Intl.NumberFormat('zh-CN', { maximumFractionDigits: 4, signDisplay: 'exceptZero' });
const index = new Intl.NumberFormat('zh-CN', { minimumFractionDigits: 3, maximumFractionDigits: 3 });
const delta = (n?: number | null) => n == null ? '—' : signed.format(n);
const stamp = (p: MonthlyLevel) => p.month.slice(0, 7);

export function CpiChanges({ rows }: { rows: MonthlyLevel[] }) {
  const [input, setInput] = useState('0');
  const periods = cpiHistory(rows);
  if (!periods.length) return null;
  const { end, prior, priorBase, base, values } = periods[0];
  const scenario = cpiScenario(rows, input === '' ? NaN : Number(input));

  function download() {
    downloadCsv('cpi-yoy-' + stamp(end), [
      '月份', '上月', '上月的去年同期', '当月的去年同期', '上月指数', '当月指数', '上月的去年同期指数', '当月的去年同期指数',
      '上月同比(%)', '当月同比(%)', '当月环比(%)', '上年同月环比(%)', '价格影响(百分点)', '基数影响(百分点)', '同比变化(百分点)',
    ], periods.map(({ end, prior, priorBase, base, values: v }) => [
      stamp(end), stamp(prior), stamp(priorBase), stamp(base), prior.cpi, end.cpi, priorBase.cpi, base.cpi,
      v.priorYoy, v.yoy, v.monthly, v.priorMonthly,
      v.currentPp ?? null, v.basePp ?? null, v.changePp ?? null,
    ]), [0, 1, 2, 3]);
  }

  return <details className="research-details cpi-changes">
    <summary>拆解 CPI 同比变化 · 季调指数</summary>
    {values.changePp != null ? <>
      <p className="research-note">{stamp(prior)} 同比 {delta(values.priorYoy)}% → {stamp(end)} 同比 {delta(values.yoy)}%，
        变化 {delta(values.changePp)} 个百分点。</p>
      <dl className="research-metrics">
        <div><dt>当月价格影响 · 百分点</dt><dd>{delta(values.currentPp)}</dd></div>
        <div><dt>去年基数影响 · 百分点</dt><dd>{delta(values.basePp)}</dd></div>
      </dl>
      <p className="research-muted">指数 {prior.cpi} → {end.cpi}，环比 {delta(values.monthly)}%。
        基数从 {stamp(priorBase)} 的 {priorBase.cpi} 换为 {stamp(base)} 的 {base.cpi}，当时环比 {delta(values.priorMonthly)}%。
        两项影响取先换分子和先换分母两种顺序的平均值，合计等于同比变化，显示值有舍入。</p>
    </> : <p className="research-note">缺少 {[priorBase, base, prior, end].filter(p => p.cpi == null).map(stamp).join('、')}
      的指数，无法核对相邻两期同比，暂停本期拆解。</p>}
    <h3>下月同比情景 · 仅本机</h3>
    <div className="research-actions">
      <label className="research-field">假设下月环比 %
        <input type="number" step="any" value={input} onChange={e => setInput(e.currentTarget.value)} />
      </label>
      <button className="button-quiet" type="button" onClick={() => setInput('0')}>假设价格不变</button>
    </div>
    {!input || Number(input) <= -100 ? <p role="alert">请填写大于 −100% 的环比假设。</p>
      : scenario ? <div aria-live="polite">
        <p className="research-note">{stamp(end)} 同比 {delta(scenario.yoy)}%。{scenario.month} 假设指数 {index.format(scenario.nextIndex)}，
          同比 {delta(scenario.nextYoy)}%，较本月变化 {delta(scenario.changePp)} 个百分点。</p>
        <p className="research-muted">下月的对照基数为 {scenario.baseMonth} 的 {scenario.baseIndex}。
          若下月环比约为 {delta(scenario.unchanged)}%，同比增速将与本月持平。
          采用同一版本，不考虑后续修订。情景不代表预测，不保存或发送给模型。</p>
      </div> : <p className="research-note">无法核对下月情景所需的指数或假设值。</p>}
    <details className="research-details">
      <summary>逐月核对与导出 · {periods.length} 个月</summary>
      <DataTable caption="季调 CPI 同比变化分解" stickyFirst numericColumns={[1, 2, 3, 4, 5]}
        labels={['月份', '上月同比 %', '当月同比 %', '价格影响', '基数影响', '同比变化']}>
        {periods.map(({ end, values: v }) => <tr key={end.month}>
          <th scope="row">{stamp(end)}</th>
          {[v.priorYoy, v.yoy, v.currentPp, v.basePp, v.changePp].map((n, i) =>
            <td className="table-number" key={i}>{delta(n)}</td>)}
        </tr>)}
      </DataTable>
      <p className="research-muted">末三列单位为百分点。缺少任一端点不拆解。导出只含历史指数与计算结果。</p>
      <button type="button" className="button-quiet" onClick={download}>导出季调 CPI 同比拆解 CSV</button>
    </details>
  </details>;
}
