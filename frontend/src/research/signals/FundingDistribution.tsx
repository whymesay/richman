import type { Funding } from './contract';

type Point = Funding['points'][number];

const bp = (value: number) => Number((value * 100).toFixed(2));
const upper = (point: Point) => bp(point.band!.p99 - point.sofr);

export function FundingDistribution({ study }: { study: Funding }) {
  const points = study.points.slice(-5);
  const last = points.at(-1);
  if (!last?.band) return <p>本期缓存未提供完整的 SOFR 分布与成交量，暂不比较利率两端。</p>;
  const baseline = study.points.slice(0, -5).filter(p => p.band).map(upper).sort((a, b) => a - b);
  const mid = baseline.length === 20 ? (baseline[9] + baseline[10]) / 2 : null;
  const extent = Math.max(1, ...points.flatMap(p => p.band ? [upper(p), bp(p.sofr - p.band.p1)] : []));
  const position = (delta: number) => 50 + 50 * bp(delta) / extent;
  const band = last.band;
  return <div className="signal-band">
    <div className="signal-split"><h3>SOFR 成交分布</h3><span>纽约联储 · {last.day}</span></div>
    <p>高端比 SOFR 高 <strong>{upper(last)} bp</strong>
      {mid === null ? '，此前 20 日样本不全' : '，此前 20 个配对日的中位差为 ' + mid + ' bp'}。
      中间一半成交量的利率跨度为 {bp(band.p75 - band.p25)} bp。</p>
    <div className="signal-band-row"><span>日期</span><span>低端</span><span>相对 SOFR</span><span>高端</span></div>
    {points.map(({ day, band: b, sofr }) => <div key={day} className="signal-band-row">
      <time dateTime={day}>{day.slice(5)}</time>
      {b ? <>
        <span>{b.p1.toFixed(2)}%</span>
        <div className="signal-band-track" role="img"
          aria-label={`下四分位 ${b.p25}%，SOFR ${sofr}%，上四分位 ${b.p75}%`}>
          <i style={{ left: position(b.p1 - sofr) + '%', right: 100 - position(b.p99 - sofr) + '%' }} />
          <b style={{ left: position(b.p25 - sofr) + '%', right: 100 - position(b.p75 - sofr) + '%' }} />
        </div>
        <span>{b.p99.toFixed(2)}%</span>
      </> : <span style={{ gridColumn: '2 / -1' }}>分布缺失</span>}
    </div>)}
    <p>细线两端为成交量加权的第 1 和 99 百分位，粗线覆盖第 25 至 75 百分位，竖线为当日 SOFR。</p>
    <p>当日样本成交量 {(band.volumeBillions * 10).toLocaleString('zh-CN')} 亿美元。成交量不能反映净流向，分布和 SOFR 来自同一组交易。</p>
  </div>;
}
