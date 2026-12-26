import { Link } from 'react-router';
import { Download, ExternalLink } from 'lucide-react';
import { downloadCsv } from '../../research/downloadCsv';
import { safeSourceUrl } from '../../shared/display';
import { directionLabels, SignalBadge } from '../EquitySignal';
import { factorNames } from '../DownsideCheck';
import { issues, sides } from '../judgmentMetrics';
import { BoardPages } from '../BoardPages';
import type { EquityDirection } from '../contract';
import rawCompanies from './data/companies.json?raw';
import rawBears from './data/bearish.json?raw';
import rawCosts from './data/costs.json?raw';
import forward from './data/forward.json';
import type { Case, Company, Study } from './model';
import { bearOptions, bearPair, groupFor, groupOptions, delta, filingUrl, isBear, number, pct, rate, validatedChoice } from './model';
import { useReviewFilters } from './useReviewFilters';
import '../market-board.css';

const companies: Company[] = JSON.parse(rawCompanies);
const registry = new Map(companies.map(c => [c.symbol, c]));
type Cost = [dividend: number, fees: number, net: number];
const costs: Cost[] = JSON.parse(rawCosts);
const bears = (JSON.parse(rawBears) as Case[]).map((row, i): [...Case, ...Cost] => [...row, ...costs[i]]);
type Pattern = { hits: number; count: number; days: Set<string>; net: number };
const patterns = new Map<string, Pattern>();
const originalHistory = new Map<string, { hits: number; count: number }>();
for (const row of bears) {
  const pair = bearPair(row[4], row[5]);
  const hit = Number(row[7] < 0);
  if (pair) {
    const item = patterns.get(pair) ?? { hits: 0, count: 0, days: new Set<string>(), net: 0 };
    item.hits += hit;
    item.count++;
    item.days.add(row[1]);
    item.net += row[13];
    patterns.set(pair, item);
  }
  if (row[4] === 'bearish') {
    const item = originalHistory.get(row[0]) ?? { hits: 0, count: 0 };
    originalHistory.set(row[0], { hits: item.hits + hit, count: item.count + 1 });
  }
}
const bearishCount = companies.filter(c => c.now?.original === 'bearish').length;
const opposed = companies.filter(({ now }) => now && now.original !== 'neutral'
  && now.candidate !== 'neutral' && now.original !== now.candidate).length;
const calls = { all: '全部可判断', bearish: '实验看空', bullish: '实验看多', neutral: '实验中性',
  originalBear: '原规则看空', originalBull: '原规则看多', opposite: '多空相反', changed: '判断分歧',
  missing: '待数据', outside: '已移出指数' };
const outcomes = { all: '全部结果', hit: '后续下跌', miss: '未下跌', relative: '上涨但跑输 SPY',
  gain: '模拟做空盈利', loss: '模拟做空亏损', costs: '看对但扣费后未盈利' };
const reasons: Record<string, string> = {
  ...issues, shortLookback: '253 日价格或成交量不完整', outside: '截止日已移出指数', shortTape: '无足够可用日线',
  missingPrice: '日线不可用', noFilings: '无合格申报', missingFacts: '缺少财报', reusedTicker: '股票代码已被复用',
};
const size = 15;
const pageNumber = (query: string | null, pages: number) =>
  Math.max(1, Math.min(pages, Math.floor(Number(query)) || 1));
const formula = (side: EquityDirection) => directionLabels[side];

function Filing({ company, accession, filed }: { company: Company; accession: string; filed: string }) {
  const url = safeSourceUrl(filingUrl(company.cik, accession));
  return url ? <a href={url} target="_blank" rel="noreferrer" aria-label={company.symbol + ' 申报 ' + filed}>
    {filed} <ExternalLink size={12} aria-hidden /></a> : <>{filed}</>;
}

function optionList(choices: Record<string, string>) {
  return Object.entries(choices).map(([key, title]) => <option key={key} value={key}>{title}</option>);
}

function matches(company: Company, search: string) {
  return !search || (company.symbol + ' ' + company.name).toUpperCase().includes(search.trim().toUpperCase());
}

function filterCompany(c: Company, kind: string) {
  if (kind === 'outside') return c.status === 'outside';
  if (!c.now) return kind === 'missing' && c.status !== 'outside';
  if (kind === 'changed') return c.now.original !== c.now.candidate;
  if (kind === 'opposite') return c.now.original !== 'neutral' && c.now.candidate !== 'neutral' && c.now.original !== c.now.candidate;
  if (kind === 'originalBear') return c.now.original === 'bearish';
  if (kind === 'originalBull') return c.now.original === 'bullish';
  return kind === 'all' || c.now.candidate === kind;
}

function TrialRow({ item }: { item: Company }) {
  const a = item.now;
  const pair = a && bearPair(a.original, a.candidate);
  const similar = pair ? patterns.get(pair) : null;
  const perStock = '?tab=bears&q=' + encodeURIComponent(item.symbol) + '&exact=1';
  const old = originalHistory.get(item.symbol);
  return <tr>
    <th scope="row"><b>{item.symbol}</b> {item.held && <small>预留</small>}<span>{item.name}</span></th>
    {a ? <>
      <td data-label="实验判断"><SignalBadge direction={a.candidate} /><small>下跌分 {a.score.toFixed(2)}</small></td>
      <td data-label="原规则">{formula(a.original)}<small>{a.candidate === a.original ? '一致' : '有分歧'}</small></td>
      <td data-label="原始依据">
        <div className="oos-votes">{a.votes.map((v, i) => <span key={i} data-side={v}>{['趋势', '相对', '经营', '估值'][i]}{sides[v]}</span>)}</div>
        {similar && <div className="oos-similar">
          <Link to={'?tab=bears&which=' + pair}>全池同类判断中下跌 {similar.hits} / {number(similar.count)} ↗</Link>
          <small>做空平均每笔 {delta(similar.net / similar.count, '%')} · {similar.days.size} 个判断日</small>
        </div>}
        <details>
          <summary>财报、估值与分数来源</summary>
          <p>营收同比 {delta(a.growth, '%')} · 营业利润率同比 {delta(a.margin)} · 市盈率 {a.pe.toFixed(2)} 倍 · 历史分位 {pct(a.rank)}</p>
          <p>{a.drivers.map(([name, v]) => (factorNames[name] ?? name) + (v > 0 ? ' ↑' : ' ↓')).join(' · ')}</p>
          <p>箭头表示对下跌分数的影响。<Filing company={item} filed={a.filed} accession={a.accession} /></p>
        </details>
      </td>
    </> : <td colSpan={3} className="oos-unavailable">{reasons[item.status] ?? '数据不足'}</td>}
    <td data-label="本股看空历史">
      <small>原规则 {old ? <Link to={perStock + '&which=original'}>{old.hits} / {old.count} ↗</Link> : '—'}</small>
      <small>实验 {item.shorts ? <Link to={perStock}>{item.hits} / {item.shorts} ↗</Link> : '—'}</small>
      <small>{item.n} 段可比</small>
    </td>
  </tr>;
}

export default function Samples({ study, tab }: { study: Study; tab: 'bears' | 'pool' }) {
  const { query, change, clear } = useReviewFilters(tab);
  const search = query.get('q') ?? '';
  const scope = validatedChoice(query.get('group'), groupOptions, 'full');
  const group = tab === 'pool' && scope === 'former' ? 'full' : scope;
  const year = study.years.find(y => String(y.year) === query.get('year'))?.year;
  const choice = validatedChoice(query.get('which'), bearOptions, 'candidate');
  const outcome = validatedChoice(query.get('result'), outcomes, 'all');
  const kind = validatedChoice(query.get('kind'), calls, 'all');
  const exact = query.get('exact') === '1' && !!search;
  const isPool = tab === 'pool';
  function selected(c: Company) {
    return groupFor(c, group) && (exact ? c.symbol === search : matches(c, search));
  }
  const stocks = isPool ? companies.filter(c => selected(c) && filterCompany(c, kind))
    .sort((a, b) => (b.now?.score ?? 0) - (a.now?.score ?? 0) || a.symbol.localeCompare(b.symbol)) : [];
  const all = isPool ? [] : bears.filter(row => (!year || row[1].startsWith(String(year))) && isBear(row, choice)
    && selected(registry.get(row[0])!));
  const falls = all.filter(row => row[7] < 0).length;
  const wins = all.filter(row => row[13] > 0).length;
  const list = all.filter(row => {
    switch (outcome) {
      case 'hit': return row[7] < 0;
      case 'miss': return row[7] >= 0;
      case 'relative': return row[7] > 0 && row[7] < row[8];
      case 'gain': return row[13] > 0;
      case 'loss': return row[13] < 0;
      case 'costs': return row[7] < 0 && row[13] <= 0;
      default: return true;
    }
  });
  const total = isPool ? stocks.length : list.length;
  const pages = Math.ceil(total / size);
  const page = pageNumber(query.get('page'), pages);
  const start = (page - 1) * size;
  const exportRows = () => {
    if (isPool) downloadCsv('validation-stocks-' + study.through,
      ['截止日', '代码', '公司', '预留公司', '原规则', '实验判断', '下跌分', '合格窗口', '实验看空次数', '看空命中', 'SEC 申报'],
      stocks.map(c => [study.through, c.symbol, c.name, c.held ? '是' : '否', c.now ? formula(c.now.original) : '',
        c.now ? formula(c.now.candidate) : reasons[c.status], c.now?.score ?? null, c.n, c.shorts, c.hits,
        c.now ? filingUrl(c.cik, c.now.accession) : null]));
    else downloadCsv('validation-shorts-' + study.through,
      ['代码', '判断', '次日开盘日', '到期', '原规则', '实验判断', '下跌分', '股价涨跌%', 'SPY涨跌%', '披露日', 'SEC 申报',
        '股息成本%', '开平与借券费%', '模拟做空净回报%'],
      list.map(([s, d, entry, end, old, trial, score, move, spy, filed, ref, div, fee, net]) =>
        [s, d, entry, end, formula(old), formula(trial), score, move, spy, filed, filingUrl(registry.get(s)!.cik, ref),
          div, fee, net]));
  };
  return <section className="oos-card">
    <div className="oos-title"><h2>{isPool ? '扩展股票池' : '看空逐笔复盘'}</h2>
      <span>{isPool ? study.through + ' 收盘快照 · 按下跌分数排序' : '判断后下一交易日开盘至第 20 日收盘'}</span></div>
    <p>{isPool ? '分数越高，模型越偏向下跌。预留公司不参与训练。同类判断指原规则和实验模型两项方向都相同的历史组合，跨公司统计，不能视为个股胜率。'
      : '至少一方看空。做空净回报按股价涨跌反向计算，扣除股息、开平费和借券费，假设能借到股票。CSV 含逐笔成本。'}</p>
    {isPool && forward.modelSha === study.modelSha && forward.signal === study.through &&
      <p className="oos-subtitle">收盘快照已固定 {forward.n} 家，计划按 {forward.entry} 开盘至 {forward.end} 收盘验证。
        归档时尚未到期，不计入上方历史检验。</p>}
    {isPool && <div className="oos-totals">
      {(['bearish', 'bullish', 'neutral'] as const).map(k => <button key={k} type="button" aria-pressed={kind === k}
        onClick={() => change('kind', k === kind ? 'all' : k)}>实验{directionLabels[k]} <b>{study.current[k] ?? 0}</b></button>)}
      <button type="button" aria-pressed={kind === 'originalBear'}
        onClick={() => change('kind', kind === 'originalBear' ? 'all' : 'originalBear')}>原规则看空 <b>{bearishCount}</b></button>
      <button type="button" aria-pressed={kind === 'opposite'}
        onClick={() => change('kind', kind === 'opposite' ? 'all' : 'opposite')}>多空相反 <b>{opposed}</b></button>
      <span>全池收盘快照 · 不随筛选变化</span>
    </div>}
    <div className="oos-controls">
      <input className="field-control" placeholder="股票代码或公司名" type="search" maxLength={90}
        aria-label="按股票或公司搜索" value={search} onChange={e => change('q', e.target.value)} />
      <select className="field-control" aria-label="样本范围" value={group} onChange={e => change('group', e.target.value)}>
        {optionList(isPool ? { full: '全部候选', unseen: '预留公司' } : groupOptions)}
      </select>
      {isPool ? <select className="field-control" aria-label="实验判断筛选" value={kind} onChange={e => change('kind', e.target.value)}>
        {optionList(calls)}</select> : <>
        <select className="field-control" aria-label="哪一方看空" value={choice} onChange={e => change('which', e.target.value)}>{optionList(bearOptions)}</select>
        <select className="field-control" aria-label="判断年份" value={year ?? ''} onChange={e => change('year', e.target.value)}>
          <option value="">全部年份</option>{study.years.map(y => <option key={y.year}>{y.year}</option>)}
        </select>
        <select className="field-control" aria-label="后续结果" value={outcome} onChange={e => change('result', e.target.value)}>{optionList(outcomes)}</select>
      </>}
      <button className="text-link" type="button" onClick={clear}>清空筛选</button>
    </div>
    <div className="oos-title">
      <span aria-live="polite">{isPool ? '筛选到 ' + number(stocks.length) + ' 家公司' :
        '下跌 ' + number(falls) + ' / ' + number(all.length) + '（' + rate(falls, all.length) + '）· 做空盈利 ' + number(wins)
        + ' 次 · 结果筛选后 ' + number(total) + ' 段'}</span>
      <button type="button" className="secondary-button" onClick={exportRows} disabled={!total}>
        <Download size={14} aria-hidden /> 导出 {number(total)} 条 CSV
      </button>
    </div>
    {!total ? <p role="status">没有符合条件的记录，试试清空筛选。</p> : isPool ?
      <table className="oos-list oos-stocks">
        <thead><tr><th>公司</th><th>实验判断</th><th>原规则</th><th>四项依据与分数来源</th><th>本股看空历史<small>命中 / 次数</small></th></tr></thead>
        <tbody>{stocks.slice(start, start + size).map(c => <TrialRow key={c.symbol} item={c} />)}</tbody>
      </table> :
      <table className="oos-list oos-bears">
        <thead><tr><th>股票 / 判断日</th><th>原规则</th><th>实验模型</th><th>起止交易日</th><th>股价涨跌</th><th>做空净回报</th><th>同期 SPY</th><th>申报日期</th></tr></thead>
        <tbody>{list.slice(start, start + size).map(([symbol, day, entry, end, old, trial, score, move, spy, filed, ref, div, fee, net]) =>
          <tr key={symbol + day}>
            <th scope="row"><b>{symbol}</b><span>{day}</span></th>
            <td data-label="原规则">{formula(old)}</td>
            <td data-label="实验模型">{formula(trial)}<small>下跌分 {score.toFixed(2)}</small></td>
            <td data-label="起止日">{entry}<small>至 {end}</small></td>
            <td data-label="股价涨跌"><b data-side={move < 0 ? 'bearish' : move > 0 ? 'bullish' : 'neutral'}>{delta(move, '%')}</b></td>
            <td data-label="做空净回报"><b data-side={net < 0 ? 'bearish' : net > 0 ? 'bullish' : 'neutral'}>{delta(net, '%')}</b>
              <small>成本 {pct(div + fee, 2)}</small></td>
            <td data-label="同期 SPY">{delta(spy, '%')}</td>
            <td data-label="申报日期"><Filing company={registry.get(symbol)!} accession={ref} filed={filed} /></td>
          </tr>)}</tbody>
      </table>}
    <BoardPages page={page} pages={pages} change={change} />
  </section>;
}
