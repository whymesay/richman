import { UtcTime } from '../../shared/display';
import { positionChange } from '../claude/positionChange';
import { DataTable } from '../ui';
import type { RadarEvent } from './contract';

type Review = NonNullable<RadarEvent['positionReview']>;
const format = new Intl.NumberFormat('zh-CN', { signDisplay: 'exceptZero' }).format;

export function comparisonRows({ before, initial, subsequent }: Review) {
  return [[before, initial], [initial, subsequent]].flatMap(([a, b], i) =>
    (positionChange(a, b) ?? []).flatMap(group => group.sides ? [{
      id: i + group.name, name: group.name, span: a.date + ' 至 ' + b.date,
      long: format(group.sides.long), short: format(group.sides.short),
      net: format(group.change), description: group.sides.description,
    }] : []));
}

export function PositionReview({ row }: { row: Review }) {
  const changes = comparisonRows(row);
  if (changes.length !== 4) return null;
  return <section>
    <h3>持仓复核 · 两期多空变化</h3>
    <DataTable caption="预警与下一期的持仓变化" stickyFirst numericColumns={[2, 3, 4]}
      labels={['机构', '报告区间', '多头（张）', '空头（张）', '净仓（张）', '多空变动']}>
      {changes.map(r => <tr key={r.id}>
        <th scope="row">{r.name}</th><td>{r.span}</td>
        <td className="table-number">{r.long}</td><td className="table-number">{r.short}</td>
        <td className="table-number">{r.net}</td><td>{r.description}</td>
      </tr>)}
    </DataTable>
    <p className="signal-caption">CFTC {row.contractCode} · 仅期货。报告间隔可能不同，比较方向时需留意区间长度。
      净仓变化等于多头变化减空头变化，不能由此确定交易动机。明细保存于 <UtcTime value={row.capturedAt} />。</p>
  </section>;
}

const move = new Intl.NumberFormat('zh-CN', { signDisplay: 'exceptZero', maximumFractionDigits: 2 });

export function PositionBackdrop({ event }: { event: RadarEvent }) {
  const data = event.positionContext;
  if (!data) return null;
  return <section className="signal-market position-backdrop" aria-label="持仓观测期与公开时点">
    <h3>股指期货持仓同期 · 科技板块背景</h3>
    <p>最新持仓截至 {data.second.end} · <a className="signal-link" target="_blank" rel="noreferrer"
      href="https://www.cftc.gov/PressRoom/PressReleases/9336-26">CFTC 常规发布计划 ↗</a> <UtcTime value={data.scheduledAt} />
      <br />本机发现 <UtcTime value={event.openedAt} /> · 实际公开时间可能与计划有差异。</p>
    <table>
      <caption>两个观测日的收盘价对比 · 区间长度不同</caption>
      <thead><tr><th scope="col">持仓区间</th><th scope="col">交易日</th>
        <th scope="col"><a className="signal-link" href="https://finance.yahoo.com/quote/%5ESOX/history/" target="_blank" rel="noreferrer">费半 ↗</a></th>
        <th scope="col"><a className="signal-link" href="https://finance.yahoo.com/quote/%5ENDX/history/" target="_blank" rel="noreferrer">纳指 100 ↗</a></th></tr></thead>
      <tbody>{[data.first, data.second].map(m => <tr key={m.end}>
        <th scope="row">{m.start}<small>至 {m.end}</small></th><td>{m.sessions}</td>
        <td>{move.format(m.soxPct)}%</td><td>{move.format(m.ndxPct)}%</td>
      </tr>)}</tbody>
    </table>
    <p>指数变化都发生在本次报告发布前。两个指数均不能代表标普 500 现货，不能据此判断资金去向或预警收益。</p>
    <small>行情采集 <UtcTime value={data.fetchedAt} /> · 核验 <UtcTime value={data.capturedAt} /></small>
  </section>;
}
