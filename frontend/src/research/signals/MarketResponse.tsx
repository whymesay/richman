import { UtcTime } from '../../shared/display';
import type { MarketReview, IndexMove } from './contract';

function signed(value: number) {
  return (value > 0 ? '+' : '') + value.toFixed(2);
}

function Row({ title, value, target, through }: {
  title: string; value: IndexMove | null; target?: string; through: string;
}) {
  return <tr>
    <th scope="row">{title}
      <small>{value ? value.start.slice(5) + ' → ' + value.end.slice(5) : target}</small>
    </th>
    {value ? <>
      <td>{signed(value.soxPct)}%</td>
      <td>{signed(value.ndxPct)}%</td>
      <td><b>{signed(value.relativePp)}</b></td>
    </> : <td colSpan={3}>{target && target > through ? '等待目标日收盘' : '缺少同日配对数据'}</td>}
  </tr>;
}

export function MarketResponse({ review, opened }: { review: MarketReview; opened: string }) {
  const base = review.dates.find(d => d.day === review.baseDate);
  return <section className="signal-market">
    <div className="signal-split">
      <h3>预警前后 · 半导体相对表现</h3>
      <span>差值单位为百分点</span>
    </div>
    <p>首次预警 <UtcTime value={opened} />。以此后首个收盘日 {review.baseDate} 为基准。
      {!base && review.baseDate <= review.lastEligible && '基准收盘价待补齐。'}</p>
    <table>
      <thead><tr><th scope="col">交易日</th><th scope="col">半导体</th><th scope="col">纳指 100</th><th scope="col">差值</th></tr></thead>
      <tbody>
        <Row title="预警前 5 日" value={review.before} through={review.lastEligible} />
        <Row title="基准后 1 日" value={review.first} target={review.firstDate} through={review.lastEligible} />
        <Row title="基准后 5 日" value={review.fifth} target={review.fifthDate} through={review.lastEligible} />
      </tbody>
    </table>
    <p>费城半导体指数涨跌幅减去纳斯达克 100 涨跌幅。两指数成分有重叠。只比较价格变化，不代表个股、组合或策略收益。</p>
    {review.revised && <p className="signal-note">行情有修订，表内保留各日期首次取到的配对值。</p>}
    <details>
      <summary>核对收盘价与数据来源</summary>
      <p>按美股交易日历，收盘 90 分钟后才接收当日值。预警前窗口截至基准日前一个交易日，不含基准日本身。缺失交易日不顺延。</p>
      <div className="signal-meta">
        <a className="signal-source" target="_blank" rel="noreferrer" href="https://finance.yahoo.com/quote/%5ESOX/history/">Yahoo Finance · SOX ↗</a>
        <a className="signal-source" target="_blank" rel="noreferrer" href="https://finance.yahoo.com/quote/%5ENDX/history/">NDX ↗</a>
      </div>
      {review.dates.length > 0 && <table>
        <thead><tr><th scope="col">交易日</th><th scope="col">SOX</th><th scope="col">NDX</th></tr></thead>
        <tbody>{review.dates.map(p => <tr key={p.day}><th scope="row">{p.day}</th>
          <td>{p.sox.toFixed(2)}</td><td>{p.ndx.toFixed(2)}</td></tr>)}</tbody>
      </table>}
      {review.capturedAt && <p>最近补录或发现修订 <UtcTime value={review.capturedAt} /></p>}
    </details>
  </section>;
}
