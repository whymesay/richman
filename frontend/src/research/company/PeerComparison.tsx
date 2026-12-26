import { Link } from 'react-router';
import { days, delta, fmt, Source, sources, useBook } from './common';
import { companyPath } from './contract';
import type { Filing } from './contract';
import { peers } from './peers';
import type { PeerPeriod } from './peers';

const revenueNames = { total: '总收入', operating: '营业收入', reported: '报表收入' };

// Keep both operands readable when rounding to two decimals would hide a visible gap.
function precision(gap: number | null) {
  return gap != null && Math.abs(gap) >= .00005 && Math.abs(gap) < .01 ? 4 : 2;
}

function Evidence({ id, row, rolling }: { id: string; row: Filing; rolling: boolean }) {
  if (rolling) return <Link className="text-link" to={companyPath(id, 'financials') + '&' +
    new URLSearchParams({ period: 'ttm', source: row.source, end: row.end })}><time>{row.end}</time> <span>· {sources[row.source]} ↗</span></Link>;
  return <><time>{row.end}</time> <span>· {sources[row.source]}</span> <Source url={row.url} /> <Source url={row.secCash?.previousUrl ?? row.baseUrl} label="基期" /></>;
}

export function PeerComparison({ period }: { period: PeerPeriod }) {
  const { page } = useBook();
  const pair = peers(page, period);
  if (!page.peer || !pair) return <p className="co-blank">{period === 'ttm' ?
    '两家公司需各有可核对的近 12 个月数据，且最新期末相差不超过 31 天。可查看各自财报，或切换至单季和全年。' :
    '暂缺期末相差不超过 31 天的同期报表。有明确起始日时，期间长度相差须不超过 7 天。'}</p>;
  const { a, b, rolling, purchase, revenue, yoy } = pair;
  const metrics: [string, number | null, number | null, '%' | ' pp' | '', boolean][] = [
    ['收入（百万美元）', a.revenue, b.revenue, '', revenue],
    ['收入同比', a.growth, b.growth, '%', revenue && yoy],
    ['营业利润率', a.operating, b.operating, '%', revenue],
    ['营业利润率同比变化', a.marginChange, b.marginChange, ' pp', revenue && yoy],
    ['经营现金流率', a.cfo, b.cfo, '%', revenue],
    ['购置支出 / 收入', a.purchases, b.purchases, '%', revenue && purchase],
    ['自由现金流率', a.freeMargin, b.freeMargin, '%', revenue && purchase],
    ['自由现金流（百万美元）', a.free, b.free, '', purchase],
  ];
  if (!rolling) metrics.splice(2, 0,
    ['毛利率', a.gross, b.gross, '%', revenue], ['净利率', a.net, b.net, '%', revenue]);
  const gap = revenue && purchase && a.freeMargin != null && b.freeMargin != null ? a.freeMargin - b.freeMargin : null;
  const labels = [a, b].map(v => v.productive ? '生产性资产' : '固定资产');
  const companies = [page.instrument, page.peer];
  return <>
    {gap != null && <p>每 100 美元收入产生的自由现金流，{page.instrument.symbol} 为 {fmt(a.freeMargin, '', precision(gap))} 美元，
      {page.peer.symbol} 为 {fmt(b.freeMargin, '', precision(gap))} 美元，相差 <b>{delta(gap, ' 美元')}</b>。</p>}
    {!rolling && [a, b].some(item => days(page.today, item.row.end) > (period === 'annual' ? 460 : 150)) &&
      <p className="co-warn">包含较早的报表，请核对报告期和后续披露。</p>}
    {(!revenue || !purchase || !yoy) && <p className="co-warn">
      {!revenue && '收入口径不同。'}{!purchase && '资产购置口径不同。'}{!yoy && '同期基数缺失或期末相差超过 31 天。'}
      相应指标只列各自数值，不计算差值。</p>}
    <div className="co-scroll co-comparison" tabIndex={0} role="region" aria-label="同行经营比较">
      <table><thead><tr><th scope="col">经营指标</th><th scope="col">{page.instrument.symbol}</th>
        <th scope="col">{page.peer.symbol}</th><th scope="col">{page.instrument.symbol} − {page.peer.symbol}</th></tr></thead>
        <tbody>
          <tr><th scope="row">报告期末</th>{[a, b].map((v, i) => <td key={i} data-symbol={companies[i].symbol}>
            <span><Evidence id={companies[i].id} row={v.row} rolling={rolling} /></span></td>)}<td>—</td></tr>
          <tr><th scope="row">收入口径</th>{[a, b].map((v, i) => <td key={i} data-symbol={companies[i].symbol}>
            {revenueNames[v.row.revenueBasis]}</td>)}<td>—</td></tr>
          <tr><th scope="row">购置口径</th>{[a, b].map((v, i) => <td key={i} data-symbol={companies[i].symbol}>
            {v.purchases != null ? labels[i] : '—'}{v.inferred && ' · 推算'}</td>)}<td>—</td></tr>
          {metrics.map(([label, left, right, unit, comparable]) => {
            const diff = comparable && left != null && right != null ? left - right : null;
            return <tr key={label}><th scope="row">{label}</th>
              <td data-symbol={companies[0].symbol}>{fmt(left, unit, precision(diff))}</td>
              <td data-symbol={companies[1].symbol}>{fmt(right, unit, precision(diff))}</td>
              <td>{delta(diff, unit ? ' 个百分点' : '')}</td></tr>;
          })}
        </tbody>
      </table>
    </div>
    <small>现金流率按对应现金流除以收入计算，pp 为百分点。{rolling ? '点报告期末核对两家公司各自的滚动明细。' : '推算值来自同一财年累计额相减。'}</small>
  </>;
}
