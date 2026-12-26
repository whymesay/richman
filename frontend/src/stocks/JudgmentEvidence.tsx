import { Link } from 'react-router';
import { safeSourceUrl } from '../shared/display';
import { formatChange, formatPrice } from '../shared/price';
import { delta, fmt } from '../research/company/common';
import { companyPath } from '../research/company/contract';
import type { CompositeCall, EquityDirection, Fundamentals } from './contract';
import { divergence, pct, relativeMove, sides } from './judgmentMetrics';

export function Vote({ direction }: { direction: EquityDirection | null }) {
  return <span className="cj-vote" data-vote={direction}>{direction ? sides[direction] : '缺数据'}</span>;
}

function Original({ url, label }: { url: string | null; label: string }) {
  const source = safeSourceUrl(url);
  return source ? <a className="text-link" href={source} rel="noopener noreferrer" target="_blank">{label} ↗</a> : <span>{label}</span>;
}

function FilingBasis({ report, call }: { report: Fundamentals; call: CompositeCall }) {
  const { terms } = report;
  return <details className="cj-filing">
    <summary>核对财报与市盈率计算 · {report.end}</summary>
    <p>最新资料截至 {report.available}，申报日 {report.filed}。仅从之后的完整交易日开始使用。</p>
    <ul>
      {terms.map((term, i) => <li key={i}>
        <span>{term.subtract ? '减' : i ? '加' : '取'} {term.end} · {term.period === 'annual' ? '全年' :
          term.period === 'quarter' ? '单季' : '年初至期末'}</span>
        <span>稀释 EPS {fmt(term.reportedEps, '', 4)}
          {term.splitDivisor == null ? ' · 拆股口径待核实' : term.splitDivisor !== 1 ? ' ÷ ' + fmt(term.splitDivisor, '', 5) + '（拆股）' : ''}</span>
        <Original url={term.url} label={term.reference} />
      </li>)}
    </ul>
    {!terms.length && <Original url={report.url} label={report.reference} />}
    {call.pe != null && <p>收盘 {formatPrice(call.close)} ÷ 近 12 个月稀释 EPS {fmt(report.eps, '', 5)}
      ≈ {fmt(call.pe, ' 倍')}。各期加权股数和舍入可能不同，滚动值为估算。</p>}
    <p>只比较此前 756 个交易日内的正市盈率，至少 252 个有效值。分位低于 1/3 偏多，高于 2/3 偏空。
      分位仅反映这家公司过去的估值位置。</p>
    {!!report.priorUrls.length && <div className="cj-links">上年同期依据
      {report.priorUrls.map((url, i) => <Original key={url} url={url} label={'申报 ' + (i + 1)} />)}
    </div>}
  </details>;
}

export function JudgmentEvidence({ call, report, id }: {
  call: CompositeCall; report: Fundamentals | null; id?: string;
}) {
  const check = divergence(report);
  return <>
    <dl className="cj-factors">
      <div>
        <dt>相对强弱 <Vote direction={call.strength} /></dt>
        <dd>{delta(relativeMove(call), ' pp')}</dd>
        <small>20 日个股 {formatChange(call.return20Pct)}<br />同期 SPY {formatChange(call.spy20Pct)}</small>
      </div>
      <div>
        <dt>技术趋势 <Vote direction={call.trend} /></dt>
        <dd>{formatPrice(call.close)} <small>收盘</small></dd>
        <small>20 日均线 {formatPrice(call.sma20)}<br />50 日均线 {formatPrice(call.sma50)}</small>
      </div>
      <div>
        <dt>经营变化 <Vote direction={call.operations} /></dt>
        <dd>{formatChange(report?.growthPct)} <small>收入同比</small></dd>
        <small>营业利润率 {delta(report?.marginChangePp ?? null, ' pp')}<br />
          营业利润 {delta(report?.operatingChange ?? null, ' 百万美元')}</small>
      </div>
      <div>
        <dt>估值位置 <Vote direction={call.valuation} /></dt>
        <dd>{fmt(call.pe, ' 倍')} <small>市盈率</small></dd>
        <small>{call.peRankPct != null ? '历史分位 ' + pct(call.peRankPct) : '可比天数 ' + call.peDays + ' / 252'}
          <br />历史中位数 {fmt(call.peMedian, ' 倍')}</small>
      </div>
    </dl>
    {check && <p className="cj-warning">{check}</p>}
    {report && <FilingBasis report={report} call={call} />}
    {id && <div className="cj-links">
      <Link className="text-link" to={companyPath(id, 'financials') + '&period=ttm'}>财报拆解</Link>
      <Link className="text-link" to={companyPath(id, 'valuation')}>反推所需盈利增速</Link>
      <Link className="text-link" to={companyPath(id, 'peers') + '&period=ttm'}>对照同行</Link>
    </div>}
  </>;
}

export function JudgmentMethod({ demo }: { demo: boolean }) {
  return <details className="cj-method">
    <summary>判断规则与数据限制</summary>
    <ol>
      <li>个股 20 日涨跌减去 SPY 同期涨跌，超过 +2 个百分点偏多，低于 −2 个百分点偏空。
        同时高于 20 日前收盘和 20、50 日均线，技术面偏多，同时低于三者偏空。</li>
      <li>近 12 个月收入、营业利润率、营业利润同比至少两项上升，经营偏多，至少两项下降偏空。
        市盈率低于自身历史下三分位偏多，高于上三分位偏空。盈利非正或缺可比报表时跳过。</li>
      <li>价格组与经营估值组各自合并两项信号。组内一项中性时取另一项，方向相反抵消。两组同向才标看多或看空。
        任何一组中性或两组相反都标中性。检验周期只改变观察区间。</li>
      <li>按交易日历固定间隔取样，先固定日期，再判断。次日开盘至第 N 个交易日收盘，涨为看多命中，跌为看空命中，
        平盘计未命中。各段不重叠。未计分红、交易成本或借券条件。</li>
    </ol>
    <p>{demo ? '本地样例使用合成日线和报表，仅供体验。' :
      '采用 Yahoo Finance 拆股调整日线与 SEC 10-K、10-Q。历史按申报日重建，后续数据更正可能影响复算。'} 历史命中率不能当作未来概率。</p>
  </details>;
}
