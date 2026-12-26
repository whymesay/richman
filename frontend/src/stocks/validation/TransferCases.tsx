import { Download, ExternalLink } from 'lucide-react';
import { downloadCsv } from '../../research/downloadCsv';
import { safeSourceUrl } from '../../shared/display';
import { directionLabels } from '../EquitySignal';
import { BoardPages } from '../BoardPages';
import type { EquityDirection as Side } from '../contract';
import { coverageLabels, delta, filingUrl, number, pct, rate, validatedChoice } from './model';
import raw from './data/transferCases.json?raw';
import { useReviewFilters } from './useReviewFilters';
import '../market-board.css';

type Issuer = { symbol: string; cik: string; name: string; status: string; former: boolean; n: number };
type Row = [symbol: string, signal: string, entry: string, exit: string, original: Side, fixed: Side, ranked: Side,
  score: number, move: number, spy: number, net: number, dividend: number, fee: number, accession: string, filed: string];
const data: { companies: Issuer[]; rows: Row[] } = JSON.parse(raw);
const companies = new Map(data.companies.map(item => [item.symbol, item]));
const strategies = { ranked: '同次数排序看空', fixed: '固定阈值看空', original: '原规则看空' };
const columns = { original: 4, fixed: 5, ranked: 6 } as const;
const outcomes = { all: '全部结果', hit: '后续下跌', miss: '未下跌', loss: '模拟做空亏损', gain: '模拟做空盈利' };
const size = 12;

function issuerCsv() {
  downloadCsv('midcap-coverage', ['代码', '公司', 'CIK', '已移出', '数据源状态', '20 日合格窗口'],
    data.companies.map(c => [c.symbol, c.name, c.cik, c.former ? '是' : '否',
      c.status === 'available' ? '有行情与财报' : coverageLabels[c.status] || c.status, c.n]));
}

function casesCsv(rows: Row[]) {
  downloadCsv('midcap-shorts', ['代码', '判断日', '入场日', '到期日', '原规则', '固定阈值', '同次数排序', '下跌分',
    '股价涨跌%', 'SPY涨跌%', '做空净回报%', '股息成本%', '开平与借券费%', '披露日', 'SEC 申报'],
  rows.map(([symbol, day, start, end, old, fixed, ranked, score, move, spy, net, dividend, fee, ref, filed]) =>
    [symbol, day, start, end, directionLabels[old], directionLabels[fixed], directionLabels[ranked], score,
      move, spy, net, dividend, fee, filed, filingUrl(companies.get(symbol)!.cik, ref)]));
}

export default function TransferCases({ years }: { years: number[] }) {
  const { query, change, clear } = useReviewFilters('external');
  const strategy = validatedChoice(query.get('method'), strategies, 'ranked');
  const year = years.find(y => String(y) === query.get('year'));
  const outcome = validatedChoice(query.get('result'), outcomes, 'all');
  const q = query.get('q') ?? '';
  const search = q.trim().toUpperCase();
  const chosen = data.rows.filter(row => row[columns[strategy]] === 'bearish'
    && (!year || row[1].startsWith(String(year)))
    && (!search || (row[0] + ' ' + companies.get(row[0])!.name).toUpperCase().includes(search)));
  const hits = chosen.filter(row => row[8] < 0).length;
  const rows = chosen.filter(row => {
    switch (outcome) {
      case 'hit': return row[8] < 0;
      case 'miss': return row[8] >= 0;
      case 'loss': return row[10] < 0;
      case 'gain': return row[10] > 0;
      default: return true;
    }
  });
  const pages = Math.ceil(rows.length / size);
  const page = Math.max(1, Math.min(pages, Math.floor(Number(query.get('page'))) || 1));
  return <section className="oos-card">
    <div className="oos-title"><h2>中盘股看空明细</h2>
      <button type="button" className="text-link" onClick={issuerCsv}>导出 {data.companies.length} 家覆盖清单</button>
    </div>
    <div className="oos-controls">
      <input className="field-control" type="search" aria-label="查找中盘股" placeholder="股票代码或公司名" maxLength={90}
        value={q} onChange={e => change('q', e.target.value)} />
      <select className="field-control" aria-label="中盘股看空方法" value={strategy} onChange={e => change('method', e.target.value)}>
        {Object.entries(strategies).map(([k, label]) => <option value={k} key={k}>{label}</option>)}
      </select>
      <select className="field-control" aria-label="中盘股年份" value={year ?? ''} onChange={e => change('year', e.target.value)}>
        <option value="">全部年份</option>{years.map(y => <option key={y}>{y}</option>)}
      </select>
      <select className="field-control" aria-label="中盘股后续结果" value={outcome} onChange={e => change('result', e.target.value)}>
        {Object.entries(outcomes).map(([k, label]) => <option value={k} key={k}>{label}</option>)}
      </select>
      <button type="button" className="text-link" onClick={clear}>清空筛选</button>
    </div>
    <div className="oos-title">
      <span role="status">下跌 {number(hits)} / {number(chosen.length)}（{rate(hits, chosen.length)}）· 结果筛选后 {number(rows.length)} 段</span>
      <button type="button" className="secondary-button" onClick={() => casesCsv(rows)} disabled={!rows.length}>
        <Download size={14} aria-hidden /> 导出 {number(rows.length)} 条 CSV</button>
    </div>
    {!rows.length ? <p>没有符合条件的中盘股判断。</p> : <table className="oos-list oos-transfer-cases">
      <thead><tr><th>股票 / 判断日</th><th>原规则</th><th>固定阈值</th><th>同次数排序</th>
        <th>股价涨跌</th><th>做空净回报</th><th>到期日</th><th>申报日期</th></tr></thead>
      <tbody>{rows.slice((page - 1) * size, page * size).map(r => {
        const [sym, day, , end, old, fixed, ranked, score, move, , net, div, fee, ref, filed] = r;
        const url = safeSourceUrl(filingUrl(companies.get(sym)!.cik, ref));
        return <tr key={sym + day}>
          <th scope="row"><b>{sym}</b><span>{day}</span></th>
          <td data-label="原规则">{directionLabels[old]}</td>
          <td data-label="固定阈值">{directionLabels[fixed]}<small>下跌分 {score.toFixed(2)}</small></td>
          <td data-label="同次数排序">{directionLabels[ranked]}</td>
          <td data-label="股价涨跌"><b data-side={move < 0 ? 'bearish' : move > 0 ? 'bullish' : 'neutral'}>{delta(move, '%')}</b></td>
          <td data-label="做空净回报">{delta(net, '%')}<small>成本 {pct(div + fee, 2)}</small></td>
          <td data-label="到期日">{end}</td>
          <td data-label="申报日期">{url ? <a href={url} target="_blank" rel="noreferrer" aria-label={sym + ' 申报 ' + filed}>
            {filed} <ExternalLink size={12} aria-hidden /></a> : filed}</td>
        </tr>;
      })}</tbody>
    </table>}
    <BoardPages page={page} pages={pages} change={change} />
  </section>;
}
