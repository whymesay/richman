import { Link } from 'react-router';
import { directionLabels as labels } from '../../EquitySignal';
import { ReturnChart } from '../EquityCurve';
import { delta, filingUrl, pct } from '../model';
import { route } from './model';
import { pair, samples, unusuallyLargeMargin } from './pending';
import type { Archive, Prospect } from './pending';

function normalize(values: number[]) {
  return values.map(value => 100 * (value / values[0] - 1));
}

export function usd(x: number) {
  return x.toLocaleString('en-US', { minimumFractionDigits: 2, maximumFractionDigits: Math.abs(x) < 10 ? 4 : 2 });
}

function Documents({ stock: r }: { stock: Prospect }) {
  const links = [r.ref, ...r.refs.filter(ref => ref !== r.ref)];
  const holding = r.holdingRef && filingUrl('0001100663', r.holdingRef);
  return <div className="br-tags">
    {links.map((ref, i) => {
      const url = filingUrl(r.cik, ref);
      return url && <a key={ref} href={url} target="_blank" rel="noreferrer" title={ref}>
        {i === 0 ? r.filed + ' 公司申报' : '可比申报 ' + i} ↗
      </a>;
    })}
    {holding && <a href={holding} target="_blank" rel="noreferrer">{r.holdingFiled} 持仓申报 ↗</a>}
  </div>;
}

export default function CurrentEvidence({ stock: r, study }: { stock: Prospect; study: Archive }) {
  const price = pair(r.trend, r.strength);
  const company = pair(r.operations, r.valuation);
  const history = r.sample === 'small' ? '&panel=cases&which=any&exact=1' : '&panel=replication&view=cases&side=any&exact=1';
  const trial = r.sample === 'small' ? '&panel=forward&exact=1' : '&panel=replication&view=waiting&exact=1';
  const symbol = '&q=' + encodeURIComponent(r.symbol);
  const profit = r.profit - r.priorProfit;
  return <div className="br-proof br-current-detail">
    <div className="oos-title">
      <h3>{r.symbol} · {r.name}</h3>
      <span>{samples[r.sample]} · {r.group} 组 · CIK {r.cik}</span>
    </div>
    <div className="br-decision">
      <div><span>价格组</span><b data-side={price}>{labels[price]}</b>
        <small>趋势{labels[r.trend]} · 相对强弱{labels[r.strength]}</small></div>
      <div><span>经营估值组</span><b data-side={company}>{labels[company]}</b>
        <small>经营{labels[r.operations]} · 估值{labels[r.valuation]}</small></div>
      <div><span>原规则</span><b data-side={r.original}>{labels[r.original]}</b>
        <small>{r.original !== 'neutral' ? '两组方向相同' : price !== company ? '两组未取得一致方向' : '两组都为中性'}</small></div>
    </div>
    <div className="br-cols">
      <div>
        <h3>截至 {study.signal} 的 50 个收盘</h3>
        <ReturnChart prices dates={study.dates} labels={[r.symbol, 'SPY']} colors={['var(--accent-ink)', 'var(--muted)']}
          series={[normalize(r.series), normalize(study.spySeries)]} />
        <p>首日收盘归零，只比较拆股调整价格。最近 20 日个股 {delta(r.move20, '%')}，
          SPY {delta(study.spyMove, '%')}，相差 {delta(r.relative)}。</p>
        <p>收盘 {usd(r.price)} 美元，20 日均线 {usd(r.sma20)}，50 日均线 {usd(r.sma50)}。</p>
        <p><b>下一交易日技术趋势</b>　若没有拆股等价格单位变动，收盘高于约 {usd(r.upper)} 美元转为或保持看多，
          低于约 {usd(r.lower)} 美元为看空，其余为中性。综合方向还需重新核对 SPY、财报和估值。</p>
      </div>
      <div>
        <h3>截至 {r.end} 的滚动一年 · 百万美元</h3>
        <div className="oos-scroll">
          <div role="table" aria-label={r.symbol + ' 滚动经营对照'} className="br-ttm">
            <div role="row">{['项目', '本期', '上年同期', '变化'].map(label => <span key={label} role="columnheader">{label}</span>)}</div>
            {[
              ['营收', usd(r.revenue), usd(r.priorRevenue), delta(r.growth, '%')],
              ['营业利润', usd(r.profit), usd(r.priorProfit), delta(profit, '')],
              ['营业利润率', pct(100*r.profit/r.revenue, 2), pct(100*r.priorProfit/r.priorRevenue, 2), delta(r.margin)],
            ].map(([label, ...amounts]) => <div role="row" key={label}>
              <span role="rowheader">{label}</span>
              {amounts.map((v, i) => <span key={i} role="cell">{v}</span>)}
            </div>)}
          </div>
        </div>
        {unusuallyLargeMargin(r) && <p className="br-warning">有一期营业利润的绝对值超过营收。请核对收入规模和报表口径，利润率变动可能被放大。</p>}
        <p>三项中至少两项同向变化才给经营方向。市盈率 {r.multiple.toFixed(2)} 倍，
          在自身过往可比数据中位于 {pct(r.rank, 1)} 分位。过去最多 756 个交易日，下三分之一看多，上三分之一看空。</p>
        <Documents stock={r} />
        <h3>做空需要额外核对</h3>
        <p>FINRA {r.settlement} 结算的回补天数 {r.cover == null ? '缺失' : '约 ' + r.cover.toFixed(2) + ' 天'}。
          回补天数不反映当日借券可得性。按次日入场价计，双边各 10 基点、年借券费 3% 时，
          股价需下跌超过 {pct(study.costPct, 3)} 才能覆盖模拟成本，代付股息和额外冲击另计。</p>
        <p>剔除 SPY 线性影响后，过去 63 个交易日的特有波动为 {pct(r.vol, 2)}，按日计算。
          <Link to={route + '&panel=risk'}>核对大幅盈亏风险 →</Link></p>
      </div>
    </div>
    <div className="br-tags">
      <Link to={route + trial + symbol}>查看 {r.symbol} 的封存分数 →</Link>
      <Link to={route + history + symbol}>查找 {r.symbol} 过往的看空记录 →</Link>
    </div>
  </div>;
}
