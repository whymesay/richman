import { Fragment, useState } from 'react';
import type { ReactNode } from 'react';
import { Link } from 'react-router';
import { CalendarClock, ChevronDown, Download, Search } from 'lucide-react';
import { downloadCsv } from '../../../research/downloadCsv';
import { BoardPages } from '../../BoardPages';
import { directionLabels as labels, SignalBadge } from '../../EquitySignal';
import { delta, filingUrl, pct } from '../model';
import { useReviewFilters } from '../useReviewFilters';
import { route } from './model';
import { contrasts, ordering, relation, samples, screen, sides, unusuallyLargeMargin } from './pending';
import type { Archive, Prospect } from './pending';
import HistoricalAgreement from './HistoricalAgreement';
import CurrentEvidence, { usd } from './CurrentEvidence';
import raw from '../data/pending.json?raw';
import '../../market-board.css';

const study: Archive = JSON.parse(raw);
const size = 12;
const base = route + '&panel=watch';
const short = study.rows.filter(r => r.original === 'bearish');
const both = short.filter(r => r.fixed === 'bearish').length;
const opposite = study.rows.filter(r => relation(r) === 'opposite').length;
const totals = Object.keys(sides) as (keyof typeof sides)[];

function save(rows: Prospect[]) {
  downloadCsv('pending-' + study.signal, [
    '代码', '公司', 'CIK', '样本', '组别', '判断日', '预计入场', '预计到期', '状态', '原规则', '固定候选', '年度模型',
    '收盘美元', '20日涨跌%', '20日较SPY百分点', 'SMA20', 'SMA50', '下一交易日趋势下界', '下一交易日趋势上界',
    '趋势', '相对强弱', '经营', '估值', '市盈率', '自身分位%', '财报截至', '申报日', '滚动营收百万美元',
    '上年营收百万美元', '营收同比%', '滚动营业利润百万美元', '上年营业利润百万美元', '营业利润率变化百分点',
    '特有波动%', '回补天数', '持仓结算日', '公司原文', '基金原文',
  ], rows.map(r => [
    r.symbol, r.name, r.cik, samples[r.sample], r.group, study.signal, study.entry, study.exit, '待验证',
    labels[r.original], labels[r.fixed], r.yearly && labels[r.yearly], r.price, r.move20, r.relative,
    r.sma20, r.sma50, r.lower, r.upper, labels[r.trend], labels[r.strength], labels[r.operations], labels[r.valuation],
    r.multiple, r.rank, r.end, r.filed, r.revenue, r.priorRevenue, r.growth, r.profit, r.priorProfit, r.margin,
    r.vol, r.cover, r.settlement, filingUrl(r.cik, r.ref), r.holdingRef && filingUrl('0001100663', r.holdingRef),
  ]));
}

function PendingTable({ rows }: { rows: Prospect[] }) {
  const [open, expand] = useState('');
  return <table className="oos-list br-table br-current" aria-label="两批前瞻研究清单">
    <thead><tr><th>公司 / 样本</th><th>原规则<small>收盘美元</small></th>
      <th>价格趋势<small>20 日涨跌</small></th><th>相对强弱<small>20 日较 SPY</small></th>
      <th>经营<small>滚动营收同比</small></th><th>市盈率<small>自身分位</small></th>
      <th>特有波动<small>63 日估算</small></th><th>固定候选<small>年度模型</small></th>
    </tr></thead>
    <tbody>{rows.map(r => {
      const visible = r.symbol === open;
      return <Fragment key={r.cik}>
        <tr>
          <th scope="row">
            <button className="text-link br-icon" type="button" aria-expanded={visible} aria-label={r.symbol + ' 研究依据'}
              onClick={() => expand(visible ? '' : r.symbol)}>
              {r.symbol}<ChevronDown size={14} aria-hidden />
            </button>
            <small>{r.sample === 'small' ? '小盘' : 'IWM'} · {r.group}</small>
            <span title={r.name}>{r.name}</span>
          </th>
          <td data-label="原规则 · 收盘"><SignalBadge direction={r.original} /><small>{usd(r.price)}</small></td>
          <td data-label="趋势 · 20 日"><b data-side={r.trend}>{labels[r.trend]}</b><small>{delta(r.move20, '%')}</small></td>
          <td data-label="强弱 · 较 SPY"><b data-side={r.strength}>{labels[r.strength]}</b><small>{delta(r.relative)}</small></td>
          <td data-label="经营 · 营收同比"><b data-side={r.operations}>{labels[r.operations]}</b>
            <small>{delta(r.growth, '%', 1)}</small>{unusuallyLargeMargin(r) && <small className="br-flag">核对利润率</small>}</td>
          <td data-label="市盈率 · 分位"><b data-side={r.valuation}>{r.multiple.toFixed(1)}×</b>
            <small>{pct(r.rank, 1)} · {labels[r.valuation]}</small></td>
          <td data-label="特有日波动"><b>{pct(r.vol, 2)}</b>
            <small>{r.cover == null ? '持仓缺失' : '回补 ' + r.cover.toFixed(1) + ' 天'}</small></td>
          <td data-label="固定 · 年度"><b data-side={r.fixed}>{labels[r.fixed]}</b>
            <small>{r.yearly ? '年度' + labels[r.yearly] : '年度未覆盖'}</small></td>
        </tr>
        {visible && <tr className="br-expanded"><td colSpan={8}><CurrentEvidence stock={r} study={study} /></td></tr>}
      </Fragment>;
    })}</tbody>
  </table>;
}

export default function CurrentReview({ navigation }: { navigation: ReactNode }) {
  const { query, change, clear } = useReviewFilters('breadth');
  const { selected, bias, sample, order, contrast, q, counts } = screen(study.rows, query);
  const pages = Math.ceil(selected.length / size);
  const page = Math.max(1, Math.min(pages, Math.floor(Number(query.get('page'))) || 1));
  function menu(label: string, key: string, options: Record<string, string>, active: string) {
    return <select className="field-control" aria-label={label} value={active}
      onChange={e => change(key, ['all', 'ticker'].includes(e.target.value) ? '' : e.target.value)}>
      {Object.entries(options).map(([k, v]) => <option key={k} value={k}>{v}</option>)}
    </select>;
  }
  return <>
    <div className="oos-summary">
      <div>
        <div className="oos-kicker"><CalendarClock size={16} aria-hidden /> 前瞻研究 · {study.signal} 美股收盘后封存</div>
        <h2>原规则看空 {short.length} 家，看多 {study.rows.filter(r => r.original === 'bullish').length} 家</h2>
        <p>其余 {study.rows.filter(r => r.original === 'neutral').length} 家中性。预计 {study.entry} 开盘至 {study.exit} 收盘。这里只列当时可见的证据，未计入历史命中和回报。</p>
      </div>
      <div className="oos-stamp"><b>{study.rows.length}</b> 家待验证<small>小盘主检验 196 家 · IWM 披露持仓 132 家</small></div>
    </div>
    {navigation}
    <section className="oos-card">
      <div className="oos-title">
        <h2>按原规则查看方向</h2>
        <span>归档快照 · 不随自选股或实时行情变化</span>
      </div>
      <div className="oos-takeaway">
        两批合计，原规则和固定候选各看空 <Link to={base + '&bias=bearish'}>{short.length} 家</Link>，
        其中 <Link to={base + '&bias=bearish&contrast=agreed'}>{both} 家共同看空</Link>。
        全部股票中有 <Link to={base + '&contrast=opposite'}>{opposite} 家多空相反</Link>。
        共识不保证命中，固定候选与年度模型都未通过<Link to={route}>历史检验</Link>。
      </div>
      <HistoricalAgreement />
      <div className="oos-totals" role="group" aria-label="原规则方向">
        {totals.map(side => <button type="button" key={side} aria-pressed={side === bias}
          onClick={() => change('bias', side === 'all' ? '' : side)}>
          <b data-side={side}>{sides[side]}</b> {counts[side]}
        </button>)}
      </div>
      <div className="oos-controls">
        <label className="br-query"><Search size={15} aria-hidden />
          <input className="field-control" type="search" aria-label="搜索前瞻研究清单" placeholder="代码、公司或 CIK"
            value={q} onChange={e => change('q', e.target.value)} maxLength={100} /></label>
        {menu('前瞻样本', 'sample', samples, sample)}
        {menu('清单对照', 'contrast', contrasts, contrast)}
        {menu('清单排序', 'order', ordering, order)}
        <button type="button" className="text-link" onClick={clear}>清空筛选</button>
      </div>
      <div className="oos-title">
        <span role="status">筛选后 {selected.length} 家 · 点代码查行情、经营、估值和 SEC 原文</span>
        <button type="button" className="secondary-button" disabled={!selected.length} onClick={() => save(selected)}>
          <Download size={15} aria-hidden /> 导出 {selected.length} 家 CSV
        </button>
      </div>
      {selected.length ? <PendingTable key={query.toString()} rows={selected.slice((page-1)*size, page*size)} /> :
        <p>没有同时符合这些条件的股票。可切换原规则方向或清空筛选。</p>}
      <BoardPages page={page} pages={pages} change={change} />
      <details className="br-more">
        <summary>方向、筛选与风险读数怎样计算</summary>
        <p>每组中，中性和有方向的一票合并时保留方向，相反的两票相抵。价格组与经营估值组同向，原规则才给看多或看空。
          技术趋势要求收盘价同在 20 日前收盘和两条均线之上或之下。相对强弱要求 20 日涨跌与 SPY 相差超过 2 个百分点。</p>
        <p>方向一致含双方中性，多空相反和一方中性均对照原规则与固定候选。技术与经营分歧指价格组和经营估值组方向相反。
          营业利润率异常指本期或上年同期营业利润的绝对值大于营收，仅提示复核。三个规则都保留原始方向。年度模型只在 IWM 样本中测试。</p>
        <p>特有波动按 63 个交易日对 SPY 回归的日残差标准差计算。回补天数采用滞后披露的未平仓空头股数除以日均成交量。
          排序只改变显示顺序。<Link to={route + '&panel=risk'}>查看历史风险 →</Link></p>
        <p>小盘快照 SHA-256　<code>{study.snapshots.small}</code></p>
        <p>IWM 快照 SHA-256　<code>{study.snapshots.iwm}</code></p>
      </details>
    </section>
  </>;
}
