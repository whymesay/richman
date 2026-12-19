import { useState } from 'react';
import { DataTable } from '../ui';
import type { ResearchPreview } from './contract';
import { curveTest, discountedCash } from './discountMath';
import './coverage.css';

type Point = Pick<NonNullable<ResearchPreview['rateHistory']>[number], 'sessionDate' | 'twoYearPct' | 'tenYearPct'>;
const signed = new Intl.NumberFormat('zh-CN', { maximumFractionDigits: 4, signDisplay: 'exceptZero' });
const bp = (value: number) => signed.format(value) + ' bp';

export function DiscountScenario({ start, last, pending = false }: { start: Point; last: Point; pending?: boolean }) {
  const [short, setShort] = useState(0);
  const [long, setLong] = useState(0);
  const [rate, setRate] = useState(8);
  const observed = curveTest(start, last, 0, 0);
  const test = curveTest(start, last, short, long);
  if (!observed || !test) return null;
  return <details className="research-details">
    <summary>{pending ? '试算长端上行且利差扩大的条件' : '用十年期变动试算远期现金流现值'}</summary>
    {start.sessionDate === last.sessionDate
      ? <p>仅有起点 {start.sessionDate} · 两年期 {start.twoYearPct}%，十年期 {start.tenYearPct}%。尚未收录后续报价。</p>
      : <p>已收录 {start.sessionDate} 至 {last.sessionDate} · 两年期 {bp(observed.two)}，十年期 {bp(observed.ten)}，
      十年减两年利差变化 {bp(observed.spread)}。</p>}
    {pending && <>
      <div className="coverage-controls">
        <label className="research-field">此后两年期变动 · {bp(short)}
          <input type="range" min="-100" max="100" value={short} onChange={e => setShort(e.currentTarget.valueAsNumber)} /></label>
        <label className="research-field">此后十年期变动 · {bp(long)}
          <input type="range" min="-100" max="100" value={long} onChange={e => setLong(e.currentTarget.valueAsNumber)} /></label>
      </div>
      <p className="research-muted">滑块假设从最后一笔报价到窗口结束的变动，单位为基点。0 表示假设其后持平。</p>
      <p className="research-note" role="status">全窗口情景 · 两年期 {bp(test.two)}，十年期 {bp(test.ten)}，利差变化 {bp(test.spread)}。
        {test.ten > 0 && test.spread > 0 ? '满足两项条件。' : '未同时满足两项条件。'}
        按当前短端假设，十年期此后变动至少为 {bp(test.minLong)}（按整基点计算）。</p>
    </>}
    <div className="coverage-controls">
      <label className="research-field">假设起始年折现率 · {rate}%
        <input type="range" min="0" max="25" step=".25" value={rate} onChange={e => setRate(e.currentTarget.valueAsNumber)} />
      </label>
      <button className="button-quiet" type="button" onClick={() => { setShort(0); setLong(0); setRate(8); }}>重置折现假设</button>
    </div>
    <p>假设折现率按十年期变动等幅调整，从 {rate}% 变为 {(rate + test.ten / 100).toFixed(2)}%。
      对比同一笔到期收取的 100 美元，剩余年限不变。</p>
    <DataTable caption="单笔远期现金流折现敏感度" stickyFirst numericColumns={[1, 2, 3, 4]}
      labels={['剩余年限', '原现值 $', '情景现值 $', '现值变化', '维持原现值所需现金流变化']}>
      {[1, 5, 10, 20].map(years => {
        const value = discountedCash(rate, test.ten, years);
        return value && <tr key={years}>
          <th scope="row">{years} 年</th>
          <td className="table-number">{value.initial.toFixed(3)}</td>
          <td className="table-number">{value.stressed.toFixed(3)}</td>
          <td className="table-number">{signed.format(value.change)}%</td>
          <td className="table-number">{signed.format(value.offset)}%</td>
        </tr>;
      })}
    </DataTable>
    <p className="research-muted">现值 = 到期金额 ÷ (1 + 年折现率)ⁿ，n 为剩余年数。统一用十年期变动做敏感度试算，
      未推导各期限即期利率。忽略风险溢价变化与中途付款。结果仅用于比较期限影响，不能推算实际持仓盈亏。</p>
  </details>;
}
