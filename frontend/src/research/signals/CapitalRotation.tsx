import type { RadarEvent } from './contract';
import { safeSourceUrl, UtcTime } from '../../shared/display';
import type { Packet } from '../claude/contract';
import { DataTable } from '../ui';

const number = new Intl.NumberFormat('zh-CN', { maximumFractionDigits: 1 }).format;
const signed = new Intl.NumberFormat('zh-CN', { signDisplay: 'exceptZero', maximumFractionDigits: 1 }).format;
const period = (date: string) => date.slice(0, 4) + ' Q' + Number(date.slice(5, 7)) / 3;
const names = ['ETF · 公司股票', 'ETF · 国债', '境外 · 美国股票', '境外 · 中长期国债'];

function shift(a: number, b: number, etf: boolean) {
  if (etf) return b === a ? '持平' : b > a ? '净取得增加' : '净取得减少';
  if (a < 0 && b > 0) return '转为净买入';
  if (a > 0 && b < 0) return '转为净卖出';
  if (b === a) return '持平';
  if (b === 0) return '归零';
  if (b > 0) return b > a ? '净买入增加' : '净买入减少';
  return b > a ? '净卖出减少' : '净卖出增加';
}

type Basis = RadarEvent['rotationBasis'];

function RateContext({ basis, easing }: { basis: NonNullable<Basis>; easing: boolean }) {
  const first = basis.rows[0], last = basis.rows.at(-1);
  if (!last) return null;
  const change = (end: number, start: number) => signed(Math.round((end - start) * 1000) / 10) + ' bp';
  return <section aria-label="预警前的利率背景">
    <h4>预警前已知的十年期利率</h4>
    <p>从披露日 {first.sessionDate} 至 {last.sessionDate}，名义利率变化 {change(last.nominalPct, first.nominalPct)}，
      其中实际利率变化 {change(last.realPct, first.realPct)}，通胀补偿变化 {change(last.compensationPct, first.compensationPct)}。</p>
    <p>预警后单独核查未来五期。以 {last.realPct.toFixed(2)}% 为基准，关注实际利率是否{easing ? '下降至少 3 bp' : '变化幅度小于 3 bp'}。
      这是本地核查条件，无法据此认定资金去向。</p>
    <details><summary>查看每日配对数据 · {basis.rows.length} 期</summary>
      <p>最后一份数据入库于 <UtcTime value={basis.retrievedAt} />。通胀补偿为名义与实际利率之差，含风险和流动性溢价。</p>
      <DataTable caption="美国财政部 · 十年期利率" labels={['日期', '名义', '实际', '通胀补偿']} numericColumns={[1, 2, 3]}>
        {basis.rows.map(r => <tr key={r.sessionDate}><th scope="row">{r.sessionDate}</th>
          {[r.nominalPct, r.realPct, r.compensationPct].map((v, i) => <td key={i} className="table-number">{v.toFixed(2)}%</td>)}
        </tr>)}
      </DataTable>
    </details>
  </section>;
}

export function CapitalRotation({ packet, basis }: { packet: Packet; basis: Basis }) {
  const { facts } = packet;
  if (packet.focus !== 'capitalRotation' || facts.length !== 20) return null;
  const etf = safeSourceUrl(facts[0].url), tic = safeSourceUrl(facts[2].url);
  return <section className="signal-capital" aria-label="股债交易的同季度对照">
    <h3>股票与国债 · 连续两个完整季度</h3>
    <DataTable caption="ETF 和境外投资者的股债交易" stickyFirst numericColumns={[1, 2, 3]}
      labels={['口径', period(facts[10].date), period(facts[0].date), '环比差额', '变化']}>
      {names.map((label, i) => {
        const a = facts[i + 10].value, b = facts[i].value;
        return <tr key={label}>
          <th scope="row">{label}<small style={{ display: 'block' }}>{i < 2 ? '十亿美元 · 季调年率' : '百万美元 · 季度合计'}</small></th>
          <td className="table-number">{number(a)}</td><td className="table-number">{number(b)}</td>
          <td className="table-number">{signed(b - a)}</td><td>{shift(a, b, i < 2)}</td>
        </tr>;
      })}
    </DataTable>
    <p>只比较同一行的变化。国债的期限范围不同，参与者可能重叠，无法追踪同一笔资金的去向。</p>
    <details><summary>核对境外交易的六个月度数值</summary>
      <DataTable caption="TIC · 月度净买入（百万美元）" stickyFirst numericColumns={[1, 2]}
        labels={['自然月', '美国股票', '美国中长期国债']}>
        {[14, 16, 18, 4, 6, 8].map(i => <tr key={i}><th scope="row">{facts[i].date.slice(0, 7)}</th>
          <td className="table-number">{signed(facts[i].value)}</td>
          <td className="table-number">{signed(facts[i+1].value)}</td>
        </tr>)}
      </DataTable>
    </details>
    {basis && <RateContext basis={basis} easing={facts[0].value < facts[10].value} />}
    <div className="signal-meta">
      {etf && <a href={etf} target="_blank" rel="noreferrer">美联储 Z.1 · {facts[0].filed} ↗</a>}
      {tic && <a href={tic} target="_blank" rel="noreferrer">美国财政部 TIC · 表一 ↗</a>}
    </div>
  </section>;
}
