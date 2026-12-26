import { Download } from 'lucide-react';
import { downloadCsv } from '../../../research/downloadCsv';
import { BoardPages } from '../../BoardPages';
import { directionLabels } from '../../EquitySignal';
import type { EquityDirection } from '../../contract';
import { delta, filingUrl, pct, validatedChoice } from '../model';
import { useReviewFilters } from '../useReviewFilters';
import { methodKeys, replicationMethods } from './replication';
import type { ReplicationReport, Strategy } from './replication';
import raw from '../data/replication/waiting.json?raw';
import '../../market-board.css';

type Pending = Record<Strategy, EquityDirection> & {
  symbol: string; cik: string; group: string; price: number; filed: string; accession: string;
  holdingFiled: string; holdingRef: string; settlement: string; fixedScore: number; yearlyScore: number;
  idio63: number | null; max21: number | null; reaction: number | null; positionChange: number | null;
};
const rows: Pending[] = JSON.parse(raw);
const options = { all: '全部方向', ...directionLabels, changed: '与原规则不同' };
const size = 12;

function save(data: Pending[], date: string) {
  downloadCsv('iwm-waiting-' + date, ['代码', 'CIK', '组别', '判断日', '原规则', '固定候选', '年度模型', '收盘价',
    '固定偏空分', '年度偏空分', '披露日', '财报编号', '基金披露日', '基金申报编号', 'FINRA 结算批次',
    '63日残差波动', '21日最大日对数涨幅', '披露相对弱势', '回补天数对数变化'],
  data.map(t => [t.symbol, t.cik, t.group, date, ...methodKeys.map(k => directionLabels[t[k]]),
    t.price, t.fixedScore, t.yearlyScore, t.filed, t.accession, t.holdingFiled, t.holdingRef, t.settlement,
    t.idio63, t.max21, t.reaction, t.positionChange]));
}

export default function ReplicationWaiting({ forecast: f }: { forecast: ReplicationReport['forward'] }) {
  const { query, change, clear } = useReviewFilters('breadth');
  const method = validatedChoice(query.get('model'), replicationMethods, 'yearly');
  const side = validatedChoice(query.get('side'), options, 'all');
  const input = query.get('q') ?? '';
  const search = input.toUpperCase().trim();
  const exact = query.get('exact') === '1' && !!search;
  const selected = rows.filter(t => (exact ? t.symbol === search : t.symbol.includes(search)) &&
    (side === 'all' || (side === 'changed' ? t[method] !== t.original : t[method] === side)));
  const pages = Math.ceil(selected.length/size);
  const page = Math.max(1, Math.min(pages, Math.floor(Number(query.get('page'))) || 1));
  const counts = f.counts.original;
  return <section className="oos-card">
    <div className="oos-title"><h2>IWM 公开持仓 · 前瞻记录</h2><span>{f.signal} 收盘后封存</span></div>
    <div className="oos-takeaway">当期披露持仓中 {f.candidates} 家进入筛查，{f.n} 家合格。三种规则各看空 {counts.bearish ?? 0} 家、
      看多 {counts.bullish ?? 0} 家。预计 {f.entry} 开盘入场，{f.exit} 到期。全部尚未计分。</div>
    <p>每个组内偏空分越高，越靠近看空一端。年度模型和固定候选分值量纲不同，分值不能解读为下跌概率。
      改变筛选只影响列表与导出。</p>
    <div className="oos-controls">
      <input className="field-control" type="search" aria-label="查找待验证代码" placeholder="股票代码" value={input}
        onChange={e => change('q', e.target.value)} maxLength={16} />
      <select className="field-control" aria-label="前瞻规则" value={method} onChange={e => change('model', e.target.value)}>
        {methodKeys.map(k => <option key={k} value={k}>{replicationMethods[k]}</option>)}
      </select>
      <select className="field-control" aria-label="前瞻方向" value={side} onChange={e => change('side', e.target.value)}>
        {Object.entries(options).map(([k,v]) => <option key={k} value={k}>{v}</option>)}
      </select>
      <button className="text-link" type="button" onClick={clear}>清空筛选</button>
    </div>
    <div className="oos-title"><span role="status">当前 {selected.length} 家 · 未到期</span>
      <button type="button" className="secondary-button" disabled={!selected.length} onClick={() => save(selected, f.signal)}>
        <Download size={14} aria-hidden /> 导出 {selected.length} 条 CSV</button>
    </div>
    {selected.length ? <table className="oos-list" aria-label="IWM 前瞻判断">
      <thead><tr><th>代码 / 组别</th><th>原规则</th><th>固定候选</th><th>年度模型</th><th>收盘价</th><th>财报披露</th><th>基金披露</th></tr></thead>
      <tbody>{selected.slice((page-1)*size, page*size).map(t => {
        const filing = filingUrl(t.cik, t.accession.split(' ').at(-1) ?? '');
        const holding = filingUrl('0001100663', t.holdingRef);
        return <tr key={t.symbol}>
          <th scope="row">{t.symbol} · {t.group}</th>
          {methodKeys.map(k => <td key={k} data-label={replicationMethods[k]}>
            <b data-side={t[k]}>{directionLabels[t[k]]}</b>
            {k !== 'original' && <small>{delta(t[k === 'fixed' ? 'fixedScore' : 'yearlyScore'], '', 4)}</small>}</td>)}
          <td data-label="收盘价">{t.price.toFixed(2)}
            <small>特有波动 {pct(t.idio63 == null ? null : 100*t.idio63, 2)}</small></td>
          <td data-label="财报披露">{filing ? <a href={filing} target="_blank" rel="noreferrer">{t.filed} ↗</a> : t.filed}</td>
          <td data-label="基金披露">{holding ? <a href={holding} target="_blank" rel="noreferrer">{t.holdingFiled} ↗</a> : t.holdingFiled}</td>
        </tr>;
      })}</tbody>
    </table> : <p>没有符合筛选条件的前瞻判断。</p>}
    <BoardPages page={page} pages={pages} change={change} />
    <p>快照 SHA-256 <code>{f.snapshotSha}</code></p>
  </section>;
}
