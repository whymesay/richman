import { UtcTime } from '../../shared/display';
import { DataTable } from '../ui';
import type { RadarEvent } from './contract';

const signed = new Intl.NumberFormat('zh-CN', { maximumFractionDigits: 2, signDisplay: 'exceptZero' }).format;

function NominalWindow({ progress }: { progress: NonNullable<RadarEvent['policyReversal']> }) {
  const { baseDate, basePct, endDate, endPct, points } = progress;
  if (progress.revised) return <p>原利率窗口有修订，暂停方向比较。预警保留首次观察的数据。</p>;
  const latest = points.at(-1);
  const known = points.filter(p => p.beforeDiscovery).length;
  return <section aria-label="长端名义收益率复核">
    <h3>十年期名义收益率 · 窗口后 {points.length} / 5 期</h3>
    <p>声明前 {baseDate} 为 {basePct.toFixed(2)}%，窗口结束日 {endDate} 为 {endPct.toFixed(2)}%。
      {latest && <>{latest.day} 为 {latest.nominalPct.toFixed(2)}%，{latest.gapBp === 0 ? '与声明前持平' :
        (latest.gapBp > 0 ? '高于' : '低于') + '声明前 ' + Math.abs(latest.gapBp).toLocaleString('zh-CN') + ' bp'}。</>}</p>
    {latest && <details><summary>查看逐日变化 · 其中 {known} 期截至预警发现日</summary>
      <DataTable caption="按观测日区分时间，差额相对声明前的名义收益率。" stickyFirst
        labels={['观测日', '名义', '实际', '差额', '时点']} numericColumns={[1, 2, 3]}>
        {points.map(p => <tr key={p.day}><th scope="row">{p.day}</th>
          <td className="table-number">{p.nominalPct.toFixed(2)}%</td>
          <td className="table-number">{p.realPct.toFixed(2)}%</td>
          <td className="table-number">{signed(p.gapBp)} bp</td>
          <td>{p.beforeDiscovery ? '截至发现日' : '发现后'}</td>
        </tr>)}
      </DataTable>
      <p>名义收益率从原窗口结束日后开始核对。实际收益率另从预警发现日后开始核对。两项检查可能共用同一天的数据。</p>
    </details>}
  </section>;
}

export function PolicyRates({ event }: { event: RadarEvent }) {
  const frame = event.lead.policyFunding;
  if (!frame || frame.quotes.length !== 7) return null;
  const first = frame.quotes[0], last = frame.quotes[6];
  const overnight = (last.sofr - first.sofr) * 100, reserve = (last.iorb - first.iorb) * 100;
  return <section className="signal-capital" aria-label="议息窗口隔夜利率分解">
    <h3>隔夜利率变化中，利差占多少？</h3>
    <p>从 {first.day} 到 {last.day}，担保隔夜融资利率（SOFR）变化 {signed(overnight)} bp，
      准备金余额利率（IORB）变化 {signed(reserve)} bp。两者利差变化 {signed(overnight - reserve)} bp。</p>
    <details><summary>核对七个配对日 · 声明发布于 <UtcTime value={frame.publishedAt} /></summary>
      <DataTable caption="按观测日配对 · 收益率与隔夜利率均为百分比，利差为基点" stickyFirst
        labels={['观测日', '两年期美债', 'SOFR', 'IORB', '利差']} numericColumns={[1, 2, 3, 4]}>
        {frame.quotes.map((q, i) => <tr key={q.day}>
          <th scope="row">{q.day}{i === 1 && ' · 声明日'}</th>
          {[q.twoYearPct, q.sofr, q.iorb].map((v, index) => <td key={index} className="table-number">{v.toFixed(2)}%</td>)}
          <td className="table-number">{signed((q.sofr - q.iorb) * 100)} bp</td>
        </tr>)}
      </DataTable>
      <p>隔夜利率按生效日配对。声明日的日频观测可能先于公告，不能识别盘中反应。</p>
      <div className="signal-meta">
        <a href="https://www.newyorkfed.org/markets/reference-rates/sofr" target="_blank" rel="noreferrer">纽约联储 SOFR ↗</a>
        <a href="https://www.federalreserve.gov/monetarypolicy/reserve-balances.htm" target="_blank" rel="noreferrer">美联储 IORB ↗</a>
      </div>
    </details>
    {event.policyReversal && <NominalWindow progress={event.policyReversal} />}
  </section>;
}
