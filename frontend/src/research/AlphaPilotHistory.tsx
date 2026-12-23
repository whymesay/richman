import { useEffect, useState } from 'react';
import { Link, useSearchParams } from 'react-router';
import { DateInput } from '../shared/date-field';
import { indices, Members, Statements } from './AlphaPilotStatements';
import { readAlphaPilot, readAlphaPilotFinancials, readAlphaPilotMembers } from './api';
import type { DailyHistory, FinancialHistory, IndexSnapshot } from './contract';
import { downloadCsv } from './downloadCsv';
import { DataTable, Panel } from './ui';

const markets = {
  us: { name: '美股', example: 'NVDA', first: 2016 },
  crypto: { name: '加密永续合约', example: 'BTC', first: 2020 },
};
type Market = DailyHistory['market'];
const labels = ['日期', '开盘', '最高', '最低', '收盘', '成交量'];
const number = new Intl.NumberFormat('zh-CN', { maximumSignificantDigits: 12 });

function exportHistory(data: DailyHistory) {
  downloadCsv(`alphapilot-${data.market}-${data.symbol}-${data.year}-${data.basis}`,
    ['来源', '市场', '代码', '口径', ...labels], data.bars.map(bar => [
      data.source, data.market, data.symbol, data.basis, bar.sessionDate, bar.open, bar.high, bar.low, bar.close, bar.volume,
    ]));
}

function DailyResults({ data }: { data: DailyHistory }) {
  if (!data.bars.length) return <p role="status" className="research-muted">{data.symbol} 在 {data.year} 年没有可用的完整日线，请核对代码或更换年份。</p>;
  const basis = data.basis === 'perpetual' ? '美元永续合约 · UTC 日' : '未复权 · 美元';
  return <>
    <div className="research-actions">
      <strong>{data.symbol} · {basis}</strong>
      <span role="status" className="research-muted">{data.bars[0].sessionDate} 至 {data.bars.at(-1)?.sessionDate} · {data.bars.length} 条</span>
      <button type="button" className="text-link" onClick={() => exportHistory(data)}>导出 CSV</button>
    </div>
    <DataTable labels={labels} caption={data.symbol + ' 历史日线'} numericColumns={[1, 2, 3, 4, 5]} stickyFirst>
      {[...data.bars].reverse().map(bar => <tr key={bar.sessionDate}>
        <td>{bar.sessionDate}</td>
        {[bar.open, bar.high, bar.low, bar.close, bar.volume].map((value, i) =>
          <td key={labels[i + 1]} className="table-number">{value === null ? '—' : number.format(value)}</td>)}
      </tr>)}
    </DataTable>
  </>;
}

const views = { daily: '历史日线', financials: '财务报表', members: '指数成分' };
type View = keyof typeof views;
type Index = IndexSnapshot['index'];

function Results({ view, market, symbol, year, index, asOf }: {
  view: View; market: Market; symbol: string; year: string; index: Index; asOf: string;
}) {
  const [data, setData] = useState<DailyHistory | FinancialHistory | IndexSnapshot>();
  const [problem, setProblem] = useState('');
  useEffect(() => {
    const controller = new AbortController();
    const { signal } = controller;
    const request = view === 'financials' ? readAlphaPilotFinancials(symbol, year, asOf, signal)
      : view === 'members' ? readAlphaPilotMembers(index, asOf, signal) : readAlphaPilot(market, symbol, year, signal);
    request.then(result => {
      if (!signal.aborted) setData(result);
    }).catch(error => {
      if (!signal.aborted) setProblem(error instanceof Response && error.status === 422
        ? '请核对证券代码、年份和查询日期。' : '暂时无法读取 AlphaPilot 数据，请稍后重试。');
    });
    return () => controller.abort();
  }, [view, market, symbol, year, index, asOf]);
  if (problem) return <p role="alert" className="research-note">{problem}</p>;
  if (!data) return <p role="status" className="research-muted">正在读取{views[view]}，首次下载可能需要几分钟…</p>;
  if ('filings' in data) return <Statements data={data} />;
  if ('members' in data) return <Members data={data} />;
  return <DailyResults data={data} />;
}

export function AlphaPilotHistory() {
  const [query, setQuery] = useSearchParams();
  const viewParam = query.get('apView');
  const view: View = viewParam === 'financials' || viewParam === 'members' ? viewParam : 'daily';
  const market: Market = query.get('apMarket') === 'crypto' ? 'crypto' : 'us';
  const indexParam = query.get('apIndex');
  const index: Index = indexParam === 'nasdaq100' || indexParam === 'dowjones' ? indexParam : 'sp500';
  const symbol = query.get('apSymbol') ?? '';
  const today = new Date().toISOString().slice(0, 10);
  const current = Number(today.slice(0, 4));
  const year = query.get('apYear') ?? String(current);
  const asOf = query.get('apAsOf') ?? '';
  const [draft, setDraft] = useState<Market>(market);
  const [retry, setRetry] = useState(0);
  useEffect(() => setDraft(market), [market, view, symbol, year]);
  const first = view === 'financials' ? 2009 : markets[draft].first;
  const resultKey = JSON.stringify([view, market, symbol, year, index, asOf, retry]);

  function parameters(tab: string) {
    const next = new URLSearchParams(query);
    for (const key of ['apMarket', 'apSymbol', 'apYear', 'apIndex', 'apAsOf', 'apFiling', 'apStatement', 'apSearch']) next.delete(key);
    next.set('apView', tab);
    return next;
  }

  return <div className="alphapilot-history">
    <Panel title="AlphaPilot 数据查询" action={<a href="https://www.alphapilot.tech/data" target="_blank"
      rel="noreferrer" className="text-link">数据目录 ↗</a>}>
      <div className="segmented-control" role="group" aria-label="AlphaPilot 数据类型">
        {Object.entries(views).map(([key, label]) => <button type="button" className="segmented-option" key={key}
          aria-pressed={view === key} onClick={() => {
            if (key !== view) setQuery(parameters(key), { preventScrollReset: true });
          }}>{label}</button>)}
      </div>
      <form key={resultKey} data-view={view} onSubmit={event => {
        event.preventDefault();
        const form = new FormData(event.currentTarget);
        const next = parameters(view);
        if (view === 'daily') next.set('apMarket', draft);
        if (view === 'members') next.set('apIndex', String(form.get('index')));
        else {
          next.set('apSymbol', String(form.get('symbol')).trim().toUpperCase());
          next.set('apYear', String(form.get('year')));
        }
        if (form.get('asOf')) next.set('apAsOf', String(form.get('asOf')));
        if (query.toString() === next.toString()) setRetry(value => value + 1);
        else setQuery(next, { preventScrollReset: true });
      }}>
        {view === 'daily' && <label className="research-field">市场<select value={draft} onChange={event => setDraft(event.target.value as Market)}>
          {Object.entries(markets).map(([key, item]) => <option key={key} value={key}>{item.name}</option>)}
        </select></label>}
        {view === 'members' ? <label className="research-field">美股指数<select name="index" defaultValue={index}>
          {Object.entries(indices).map(([key, item]) => <option key={key} value={key}>{item}</option>)}
        </select></label> : <>
          <label className="research-field">{view === 'daily' ? '代码' : '美股代码或 CIK'}
            <input key={draft} name="symbol" required maxLength={32} pattern=".*\S.*"
              defaultValue={draft === market && symbol ? symbol : markets[draft].example} placeholder={markets[draft].example} /></label>
          <label className="research-field">{view === 'daily' ? '年份' : '披露年份'}
            <select name="year" key={first} defaultValue={+year >= first ? year : current}>
              {Array.from({ length: current - first + 1 }, (_, i) => <option key={i}>{current - i}</option>)}
            </select></label>
        </>}
        {view !== 'daily' && <label className="research-field">{view === 'members' ? '成分日期' : '截至日（UTC）'}
          <DateInput name="asOf" defaultValue={asOf || today} max={today} required /></label>}
        <button type="submit" className="research-primary">{view === 'daily' ? '查询日线' : view === 'financials' ? '查询财报' : '查询成分'}</button>
      </form>
      <p className="research-muted">{view === 'daily'
        ? '按年下载并在本机筛选，每个市场每年约 8–80 MB。股票显示未复权原价，永续合约不参与现货估值。美股拆股调整日线可在下方设置优先级。'
        : view === 'financials' ? '按披露年份查询截至当日已公开的美股报表科目。单季和累计值分列为不同记录，修订文件单独保留。2016 年前建议使用 10 位 CIK。'
        : '按所选日期查看当时的成分。纳入日计入，移出日不计入。同一公司有多类股票时，证券数量可能多于公司数量。'}</p>
      <p className="research-muted">将 AlphaPilot 加入下方美股日线来源后，新生成的研究报告会自动核对美股财报和指数成分。
        <Link className="text-link" to="/screener?asset=equity&sort=selection">查看选股分 →</Link></p>
      {(view === 'members' ? asOf && indexParam === index : symbol && (!query.has('apMarket') || query.get('apMarket') === market)) &&
        <Results key={resultKey} view={view} market={market} symbol={symbol} year={year} index={index} asOf={asOf} />}
    </Panel>
  </div>;
}
