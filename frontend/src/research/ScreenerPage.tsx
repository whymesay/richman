import { Link, useLoaderData, useRevalidator, useSearchParams } from 'react-router';
import { FixtureBadge, UtcTime } from '../shared/display';
import { SearchField } from '../shared/search-field';
import { StatePanel } from '../shared/states';
import { TableFrame } from '../shared/surfaces';
import { stockPath } from '../stocks/contract';
import { instrumentMatch } from '../stocks/instrumentSearch';
import type { loadScreener } from './api';
import { comparisonIds, comparisonLimit, comparisonPath, comparisonProblem } from './comparison';
import type { ScreenerRow, Unit } from './contract';
import { reportPath } from './researchActions';
import { EvidenceLinks, PageHeading, Panel, formatNumber, labelSymbol, signed, sourceLabel } from './ui';
import './screener.css';

const columns = [
  { key: 'return1Pct', label: '1 期涨跌' },
  { key: 'return5Pct', label: '5 期涨跌' },
  { key: 'return20Pct', label: '20 期涨跌' },
  { key: 'relative20Pp', label: '20 期相对收益' },
  { key: 'relativeVolume20', label: '20 期量比' },
  { key: 'rsi14', label: 'RSI 14' },
] as const;
type SortMetric = typeof columns[number]['key'];
const defaultSort: SortMetric = 'relative20Pp';
const tableTitle = '归档日线指标';
const filters = [
  { key: 'asset', label: '资产类别', options: { '': '全部资产', equity: '美股', crypto: '加密货币' },
    read: (row: ScreenerRow) => row.assetClass },
  { key: 'status', label: '数据时效', options: { '': '全部时效', fresh: '可用', stale: '已过期', unavailable: '暂不可用' },
    read: (row: ScreenerRow) => row.status },
  { key: 'trend', label: 'SMA50 趋势', options: { '': '全部趋势', above: '高于均线', below: '低于或等于均线' },
    read: (row: ScreenerRow) => row.aboveSma50 === null ? null : row.aboveSma50 ? 'above' : 'below' },
  { key: 'relative', label: '20 期相对收益',
    options: { '': '全部表现', ahead: '跑赢基准', behind: '跑输基准', flat: '与基准持平', missing: '无可比数据' },
    read: (row: ScreenerRow) => row.relative20Pp === null ? 'missing' : row.relative20Pp > 0 ? 'ahead' : row.relative20Pp < 0 ? 'behind' : 'flat' },
] as const;

function compareRows(left: ScreenerRow, right: ScreenerRow, metric: SortMetric, ascending: boolean) {
  const a = left[metric];
  const b = right[metric];
  if (a === null && b !== null) return 1;
  if (a !== null && b === null) return -1;
  if (a !== null && b !== null && a !== b) return ascending ? a - b : b - a;
  return left.symbol.localeCompare(right.symbol) || left.instrumentId.localeCompare(right.instrumentId);
}

function Movement({ value, unit }: { value: number | null; unit?: Unit }) {
  const direction = value === null || value === 0 ? undefined : value > 0 ? 'up' : 'down';
  return <span className="research-delta" data-direction={direction}>{signed(value, unit)}</span>;
}

function CloseTrend({ row }: { row: ScreenerRow }) {
  if (row.return20Pct === null) return null;
  const closes = row.closeHistory.slice(-21).map(({ close }) => close);
  const bottom = Math.min(...closes);
  const span = Math.max(...closes) - bottom;
  const points = closes.map((price, i) => `${1 + i * 3.4},${span ? 18 - 16 * (price - bottom) / span : 10}`);
  return <svg className="screener-trend" viewBox="0 0 70 20" aria-hidden="true"
    data-direction={row.return20Pct === 0 ? undefined : row.return20Pct > 0 ? 'up' : 'down'}>
    <polyline points={points.join(' ')} stroke="currentColor" strokeWidth="1.4" strokeLinejoin="round" fill="none" />
  </svg>;
}

function ScreenerSummary({ rows, total }: { rows: ScreenerRow[]; total: number }) {
  const moves = rows.flatMap(({ return1Pct }) => return1Pct === null ? [] : [return1Pct]);
  const up = moves.filter((value) => value > 0).length;
  const down = moves.filter((value) => value < 0).length;
  return <div className="research-meta screener-summary" aria-live="polite" aria-atomic="true">
    <strong>{rows.length} / {total} 个标的</strong>
    {moves.length > 0 && <span className="screener-breadth">
      1 期涨跌
      <span className="research-delta" data-direction="up">涨 {up}</span>
      <span>平 {moves.length - up - down}</span>
      <span className="research-delta" data-direction="down">跌 {down}</span>
      {moves.length < rows.length && <span>缺失 {rows.length - moves.length}</span>}
    </span>}
  </div>;
}

export function ScreenerPage() {
  const { rows, reportId, reportCreatedAt, freshnessCheckedAt } = useLoaderData<typeof loadScreener>();
  const revalidator = useRevalidator();
  const [query, setQuery] = useSearchParams();
  const archived = query.has('reportId');
  const catalog = new Map(rows.map((row) => [row.instrumentId, row]));
  const selected = comparisonIds(query).filter((id) => catalog.has(id)).slice(0, comparisonLimit);
  const chosen = selected.map((id) => catalog.get(id)!);
  const problem = comparisonProblem(chosen);
  const text = query.get('q') ?? '';
  const fields = filters.map((filter) => {
    const value = query.get(filter.key) ?? '';
    return { ...filter, value: Object.hasOwn(filter.options, value) ? value : '' };
  });
  const metric = columns.find(({ key }) => key === query.get('sort'))?.key ?? defaultSort;
  const ascending = query.get('direction') === 'asc';
  const filtered = rows.filter((row) => fields.every(({ value, read }) => !value || read(row) === value)
    && instrumentMatch(row, text)).sort((left, right) => compareRows(left, right, metric, ascending));
  const hasFilters = Boolean(text || fields.some(({ value }) => value));
  const demoOnly = filtered.length > 0 && filtered.every((row) => row.source === 'demo');

  function changeQuery(updates: Record<string, string>, replace = false) {
    const next = new URLSearchParams(query);
    for (const [key, value] of Object.entries(updates)) {
      if (value) next.set(key, value);
      else next.delete(key);
    }
    if (next.toString() !== query.toString()) {
      setQuery(next, { preventScrollReset: true, replace, flushSync: 'compare' in updates });
    }
  }

  function toggle(id: string) {
    const next = selected.includes(id) ? selected.filter((value) => id !== value) : [...selected, id];
    changeQuery({ compare: next.join(',') }, true);
  }

  return <>
    <PageHeading title="标的筛选" description={`${archived ? '已固定报告' : '使用最近归档的完整日线'}，勾选 2–4 个标的对比走势。`}>
      {archived ? <button className="research-primary" type="button" onClick={() => changeQuery({ reportId: '' })}>
        查看最新筛选
      </button> : <button className="research-primary" type="button" aria-busy={revalidator.state !== 'idle'}
        disabled={revalidator.state !== 'idle'} onClick={() => void revalidator.revalidate()}>
        {revalidator.state === 'idle' ? '刷新筛选' : '正在刷新…'}
      </button>}
      {reportId ? <Link className="research-ghost-link" to={reportPath(reportId)}>查看原报告</Link> :
        <Link className="research-ghost-link" to="/">前往市场总览</Link>}
    </PageHeading>
    <div className="research-stack">
      <Panel title={tableTitle} action={reportCreatedAt && <div className="research-meta">
        {demoOnly && <FixtureBadge />}<span>报告 <UtcTime value={reportCreatedAt} /></span>
      </div>}>
        <div className="screener-filters" role="group" aria-label="筛选条件">
          <div className="research-field screener-search"><label htmlFor="screener-search">搜索标的</label>
            <SearchField id="screener-search" placeholder="代码、名称或交易对" value={text} spellCheck={false}
              onValueChange={(value) => changeQuery({ q: value }, true)} clearLabel="清除标的搜索" />
          </div>
          {fields.map(({ key, label, options, value }) => <label key={key} className="research-field"><span>{label}</span>
            <select value={value} onChange={(event) => changeQuery({ [key]: event.currentTarget.value })}>
              {Object.entries(options).map(([id, name]) => <option value={id} key={id}>{name}</option>)}
            </select>
          </label>)}
        </div>
        <div className="screener-readout">
          <ScreenerSummary rows={filtered} total={rows.length} />
          <button className="button-quiet" type="button" disabled={!hasFilters}
            onClick={() => changeQuery({ q: '', ...Object.fromEntries(filters.map(({ key }) => [key, ''])) })}>清除筛选</button>
        </div>
        {!reportId && rows.length > 0 && <p className="research-muted">关注标的已列出，生成第一份市场研究后会显示归档日线指标。</p>}
        {filtered.length > 0 ? <TableFrame label={tableTitle}>
          <table className="ui-table screener-table" data-sticky="first">
            <caption className="sr-only">{tableTitle}</caption>
            <thead><tr>
              <th scope="col">对比 · 标的</th>
              {columns.map(({ key, label }) => <th key={key} scope="col" className="table-number"
                aria-sort={key === metric ? (ascending ? 'ascending' : 'descending') : undefined}>
                <button type="button" className="screener-sort" aria-label={`按${label}排序`}
                  onClick={() => changeQuery({ sort: key === defaultSort ? '' : key,
                    direction: key === metric && !ascending ? 'asc' : '' })}>
                  {label} <span aria-hidden="true">{key === metric ? (ascending ? '↑' : '↓') : '↕'}</span>
                </button>
              </th>)}
              <th scope="col">SMA50 趋势</th>
              <th scope="col">日线与来源</th>
              <th scope="col">归档引用</th>
            </tr></thead>
            <tbody>{filtered.map((row) => {
              const checked = selected.includes(row.instrumentId);
              const reason = row.closeHistory.length < 2 ? '至少需要两条连续收盘记录' :
                selected.length >= comparisonLimit ? '最多可选 4 个标的' : '';
              const benchmark = row.benchmarkId && catalog.get(row.benchmarkId);
              return <tr key={row.instrumentId} data-selected={checked}>
                <th scope="row"><div className="screener-instrument">
                  <label title={checked ? '移出对比' : reason || '加入对比'}>
                    <input type="checkbox" aria-label={`对比 ${row.symbol}`} checked={checked} disabled={!checked && !!reason}
                      onChange={() => toggle(row.instrumentId)} />
                  </label>
                  <div><Link className="text-link" to={stockPath(row.instrumentId)}>{row.symbol}</Link>
                    {!demoOnly && row.source === 'demo' && <> <FixtureBadge /></>}
                    {row.status !== 'fresh' && <span className="research-tag" data-state={row.status}>{sourceLabel[row.status]}</span>}
                    <small className="research-muted screener-cell-note screener-name" title={row.name}>
                      {row.name === row.symbol ? (row.assetClass === 'crypto' ? '加密货币' : '美股') : row.name}
                    </small>
                  </div>
                </div></th>
                <td className="table-number"><Movement value={row.return1Pct} /></td>
                <td className="table-number"><Movement value={row.return5Pct} /></td>
                <td className="table-number"><Movement value={row.return20Pct} /><CloseTrend row={row} /></td>
                <td className="table-number"><Movement value={row.relative20Pp} unit="pp" />
                  {row.benchmarkId && <small className="research-muted screener-cell-note">
                    {reportId && benchmark && row.relative20Pp !== null ?
                      <Link className="screener-benchmark" aria-label={`与基准 ${benchmark.symbol} 对比走势`}
                        to={comparisonPath(reportId, [row.instrumentId, benchmark.instrumentId], query)}>
                        {benchmark.symbol} ↗
                      </Link> : row.benchmarkId === 'CRYPTO:BTC-USD' ? 'BTC/USD' : labelSymbol(row.benchmarkId)}
                  </small>}
                </td>
                <td className="table-number">{row.relativeVolume20 === null ? '—' : `${formatNumber(row.relativeVolume20)}×`}</td>
                <td className="table-number">{formatNumber(row.rsi14)}</td>
                <td>{row.aboveSma50 === null ? '—' : row.aboveSma50 ? '高于均线' : '低于或等于均线'}</td>
                <td>{row.sessionDate ? <time dateTime={row.sessionDate}>{row.sessionDate}</time> : '—'}
                  <small className="research-muted screener-cell-note">
                    {row.source === 'demo' ? (demoOnly && <FixtureBadge />) : row.source && (sourceLabel[row.source] ?? row.source)}
                    {row.status === 'fresh' && ' 可用'}
                  </small>
                </td>
                <td>{reportId && row.evidenceId ? <EvidenceLinks ids={[row.evidenceId]} reportId={reportId} /> : '—'}</td>
              </tr>;
            })}</tbody>
          </table>
        </TableFrame> : <StatePanel layout="compact" announce="polite"
          title={rows.length > 0 ? '没有匹配的标的' : '暂无筛选数据'}
          description={rows.length > 0 ? '请调整筛选条件，或清除筛选查看全部标的。' : '生成一份市场研究后，这里会读取归档的日线数据。'} />}
        <div className="screener-foot">
          <details className="research-details"><summary>指标口径</summary>
            <p className="research-muted">美股按完整交易日计期，对比 SPY。加密货币按完整 UTC 日线计期，USD 交易对对比 BTC/USD。相对收益是同一窗口两者的 20 期收益率之差，正值表示跑赢基准，负值表示跑输基准。样例与实际行情分别计算。</p>
            <p className="research-muted">量比以此前 20 期的平均成交量为基准。缺少连续日线、可比基准或指标时显示「—」，缺失值排在最后，不计入涨跌和趋势判断。样例时效按固定样例截点核对。</p>
          </details>
          {freshnessCheckedAt && <span className="research-muted">时效核对 <UtcTime value={freshnessCheckedAt} /></span>}
        </div>
        {selected.length > 0 && <div className="screener-selection" role="group" aria-label="已选对比标的">
          <div className="screener-chips">
            <span role="status">{problem ?? (selected.length === 1 ? '再选 1 个' : `已选 ${selected.length} / ${comparisonLimit}`)}</span>
            {chosen.map((row) => <button type="button" className="button-quiet" key={row.instrumentId}
              aria-label={`移除 ${row.symbol}`} onClick={() => toggle(row.instrumentId)}>
              {row.symbol}<span aria-hidden="true">×</span>
            </button>)}
          </div>
          <div className="screener-selection-actions">
            <button type="button" className="button-quiet" onClick={() => changeQuery({ compare: '' }, true)}>清空对比</button>
            {reportId && !problem && selected.length >= 2 ?
              <Link className="research-primary" to={comparisonPath(reportId, selected, query)}>对比走势</Link> :
              <button type="button" className="research-primary" disabled>对比走势</button>}
          </div>
        </div>}
      </Panel>
    </div>
  </>;
}
