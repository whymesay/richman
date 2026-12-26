import { formatPrice } from '../shared/price';
import { useState } from 'react';
import { Link, useLoaderData, useSearchParams } from 'react-router';
import { ArrowDown, ArrowUp, ArrowUpDown, ChartLine } from 'lucide-react';
import { AssetIcon, instrumentNames } from '../shared/AssetIcon';
import { BrandIcon } from '../shared/brand-icon';
import { FixtureBadge, UtcTime } from '../shared/display';
import { PageHeading } from '../shared/page-heading';
import { SearchField } from '../shared/search-field';
import { StatePanel } from '../shared/states';
import { TableFrame } from '../shared/surfaces';
import { stockPath } from '../stocks/contract';
import { reason, RowSignal, SignalFilter, signalFor, useSignalScreen } from '../stocks/EquitySignal';
import { instrumentMatch } from '../stocks/instrumentSearch';
import type { Refresh } from '../shared/pageRefresh';
import { MarketRefresh } from './MarketRefresh';
import { RefreshNotice, usePageRefresh } from '../shared/pageRefresh';
import { useQuoteMode } from './useQuoteMode';
import { readScreener } from './api';
import type { loadScreener } from './api';
import { Breadth } from './boards/Breadth';
import { WatchStamp, withPrice } from './boards/WatchPrice';
import { useQuoteDisplay } from '../shared/QuoteDisplay';
import { DashboardQuotes, useInstrumentPrices } from './DashboardQuote';
import { comparisonIds, comparisonLimit, comparisonPath, comparisonProblem, sessionComparisonPath } from './comparison';
import type { ScreenerRow } from './contract';
import { reportPath } from './researchActions';
import { EvidenceLinks, Panel, formatNumber, labelSymbol, sourceLabel } from './ui';
import { CloseTrend, Movement } from './PriceTrend';
import './screener.css';

const columns = [
  { key: 'selection', label: '选股分' },
  { key: 'return1Pct', label: '1 期涨跌' },
  { key: 'return5Pct', label: '5 期涨跌' },
  { key: 'return20Pct', label: '20 期涨跌' },
  { key: 'relative20Pp', label: '20 期相对收益' },
  { key: 'relativeVolume20', label: '20 期量比' },
  { key: 'cmf5', label: 'CMF 5' },
  { key: 'cmf20', label: 'CMF 20' },
  { key: 'rsi14', label: 'RSI 14' },
] as const;
type SortMetric = typeof columns[number]['key'];
const defaultSort: SortMetric = 'relative20Pp';
const filters = [
  { key: 'asset', label: '资产类别', options: { '': '全部资产', equity: '美股', crypto: '加密货币' },
    read: (row: ScreenerRow) => row.assetClass },
  { key: 'status', label: '数据时效', options: { '': '全部时效', fresh: '可用', stale: '已过期', unavailable: '暂不可用' },
    read: (row: ScreenerRow) => row.status },
  { key: 'trend', label: 'SMA50 趋势', options: { '': '全部趋势', above: '高于均线', below: '不高于均线' },
    read: (row: ScreenerRow) => row.aboveSma50 === null ? null : row.aboveSma50 ? 'above' : 'below' },
  { key: 'relative', label: '20 期相对收益',
    options: { '': '全部表现', ahead: '跑赢基准', behind: '跑输基准', flat: '与基准持平', missing: '无可比数据' },
    read: (row: ScreenerRow) => row.relative20Pp === null ? 'missing' : row.relative20Pp > 0 ? 'ahead' : row.relative20Pp < 0 ? 'behind' : 'flat' },
] as const;

function compareRows(left: ScreenerRow, right: ScreenerRow, metric: SortMetric, ascending: boolean) {
  const a = metric === 'selection' ? left.selection?.score ?? null : left[metric];
  const b = metric === 'selection' ? right.selection?.score ?? null : right[metric];
  if (a === null && b !== null) return 1;
  if (a !== null && b === null) return -1;
  if (a !== null && b !== null && a !== b) return ascending ? a - b : b - a;
  return left.symbol.localeCompare(right.symbol) || left.instrumentId.localeCompare(right.instrumentId);
}

export function ScreenerPage() {
  const initial = useLoaderData<typeof loadScreener>();
  const [query] = useSearchParams();
  const archived = query.has('reportId');
  const mode = useQuoteMode(initial.mode, !archived);
  const display = useQuoteDisplay();
  const canStream = mode.live && display;
  const refresh = usePageRefresh(initial.data, async (current, signal) => {
    const next = await readScreener(null, { signal, cache: 'no-store' });
    if (current.reportCreatedAt && (!next.reportCreatedAt ||
        Date.parse(next.reportCreatedAt) < Date.parse(current.reportCreatedAt))) throw new Error('old_screener');
    return next;
  }, archived ? 0 : 60_000);
  return <DashboardQuotes enabled={mode.live && query.get('prices') !== 'close'}>
    <RefreshNotice subject="标的筛选" refresh={refresh} />
    {mode.notice}
    <Screener canStream={canStream} data={refresh.data} refresh={refresh} />
  </DashboardQuotes>;
}

function Screener({ canStream, data, refresh }: {
  canStream: boolean; data: Awaited<ReturnType<typeof readScreener>>; refresh: Refresh;
}) {
  const { rows, reportId, reportCreatedAt, freshnessCheckedAt } = data;
  const [query, setQuery] = useSearchParams();
  const archived = query.has('reportId');
  const catalog = new Map(rows.map((row) => [row.instrumentId, row]));
  const selected = comparisonIds(query.get('compare')).filter((id) => catalog.has(id)).slice(0, comparisonLimit);
  const chosen = selected.map((id) => catalog.get(id)!);
  const problem = comparisonProblem(chosen);
  const text = query.get('q') ?? '';
  const fields = filters.map((filter) => {
    const value = query.get(filter.key) ?? '';
    return { ...filter, value: Object.hasOwn(filter.options, value) ? value : '' };
  });
  const hasSelections = rows.some(row => row.selection);
  const activeColumns = hasSelections ? columns : columns.slice(1);
  const indexOptions = [...new Set(rows.flatMap(row => row.selection?.checkedIndexes ?? []))];
  const index = indexOptions.find(name => name === query.get('index')) ?? '';
  const metric = activeColumns.find(({ key }) => key === query.get('sort'))?.key ?? defaultSort;
  const ascending = query.get('direction') === 'asc';
  const SortArrow = ascending ? ArrowUp : ArrowDown;
  const matching = rows.filter(row => (!index || row.selection?.membersOf.includes(index))
    && fields.every(({ value, read }) => !value || read(row) === value) && instrumentMatch(row, text));
  const equity = fields[0].value !== 'crypto' && rows.some(row => row.assetClass === 'equity');
  const screen = useSignalScreen(matching, query, equity, archived);
  const { visible } = screen;
  const [examined, examine] = useState<string>();
  const focus = visible.find(row => row.instrumentId === examined);
  const signal = focus && signalFor(focus, archived);
  const book = useInstrumentPrices(visible.filter(row => row.source !== 'demo').map(row => row.instrumentId));
  const { enabled } = book;
  const liveSelection = enabled && chosen.every(row => row.source !== 'demo');
  const dailySelection = !!reportId && !problem && selected.length >= 2;
  const filtered = visible.map(row => withPrice(row, book))
    .sort((left, right) => compareRows(left, right, metric, ascending));
  const tableTitle = enabled ? '最新行情与日线指标' : '归档日线指标';
  const hasFilters = Boolean(text || index || screen.bias || fields.some(({ value }) => value));
  const demoOnly = filtered.length > 0 && filtered.every((row) => row.source === 'demo');

  function changeQuery(updates: Record<string, string>, replace = false) {
    const next = new URLSearchParams(query);
    if (updates.asset === 'crypto') next.delete('bias');
    for (const [key, value] of Object.entries(updates)) {
      if (value) next.set(key, value);
      else next.delete(key);
    }
    if (next.toString() !== query.toString()) {
      setQuery(next, { preventScrollReset: true, replace, flushSync: 'compare' in updates || 'q' in updates });
    }
  }

  function toggle(id: string) {
    const next = selected.includes(id) ? selected.filter((value) => id !== value) : [...selected, id];
    changeQuery({ compare: next.join(',') }, true);
  }

  return <>
    <PageHeading title="标的筛选" description={enabled ? '价格和日涨跌随报价更新。多日指标与走势对比使用完整日线。'
      : `${archived ? '已固定报告' : '使用最近归档的完整日线'}，勾选 2–4 个标的对比走势。`}>
      {archived ? <button className="research-primary" type="button" onClick={() => changeQuery({ reportId: '' })}>
        查看最新筛选
      </button> : <MarketRefresh key={enabled ? 'live' : 'archive'} refresh={refresh}
        className="research-primary" action="刷新筛选" subject="筛选结果" />}
      {reportId ? <Link className="research-ghost-link" to={reportPath(reportId)}>查看原报告</Link> :
        <Link className="research-ghost-link" to="/">前往市场总览</Link>}
    </PageHeading>
    <div className="research-stack">
      <Panel title={tableTitle} action={<div className="research-meta screener-source">
        {demoOnly && <FixtureBadge />}{reportCreatedAt && <span>报告 <UtcTime value={reportCreatedAt} /></span>}
        {canStream && <div className="segmented-control" role="group" aria-label="价格口径">
          <button className="segmented-option" type="button" aria-pressed={enabled}
            onClick={() => changeQuery({ prices: '' })}>最新报价</button>
          <button className="segmented-option" type="button" aria-pressed={!enabled}
            onClick={() => changeQuery({ prices: 'close' })}>收盘价</button>
        </div>}
      </div>}>
        <div className="screener-filters" role="group" aria-label="筛选条件">
          <div className="research-field screener-search"><label htmlFor="screener-search">搜索标的</label>
            <SearchField id="screener-search" placeholder="代码、中文名或交易对" value={text} spellCheck={false}
              onValueChange={(value) => changeQuery({ q: value }, true)} clearLabel="清除标的搜索" />
          </div>
          {fields.map(({ key, label, options, value }) => <label key={key} className="research-field"><span>{enabled && key === 'status' ? '日线时效' : label}</span>
            <select value={value} onChange={(event) => changeQuery({ [key]: event.currentTarget.value })}>
              {Object.entries(options).map(([id, name]) => <option value={id} key={id}>{name}</option>)}
            </select>
          </label>)}
        </div>
        <SignalFilter screen={screen} change={bias => changeQuery({ bias })} />
        <div className="screener-readout">
          <Breadth rows={filtered} total={rows.length} />
          {indexOptions.length > 0 && <label className="screener-index">指数成分
            <select value={index} onChange={event => changeQuery({ index: event.currentTarget.value })}>
              <option value="">全部标的</option>
              {indexOptions.map(name => <option key={name}>{name}</option>)}
            </select>
          </label>}
          <button className="button-quiet" type="button" disabled={!hasFilters}
            onClick={() => changeQuery({ q: '', index: '', bias: '', ...Object.fromEntries(filters.map(({ key }) => [key, ''])) })}>清除筛选</button>
        </div>
        {focus && signal && <div className="screener-signal" role="status">
          <strong>{focus.symbol} · {signal.sessionDate}</strong>
          <span>{reason(signal)}。收盘 {formatPrice(signal.close)}，20 日前 {formatPrice(signal.referenceClose)}，
            SMA20 {formatPrice(signal.sma20)}，SMA50 {formatPrice(signal.sma50)}。</span>
          <button type="button" className="text-link" onClick={() => examine(undefined)}>收起依据</button>
        </div>}
        {!reportId && rows.length > 0 && <p className="research-muted">关注标的已列出，生成第一份市场研究后会显示归档日线指标。</p>}
        {filtered.length > 0 ? <TableFrame label={tableTitle}>
          <table className="ui-table screener-table" data-sticky="first">
            <caption className="sr-only">{tableTitle}</caption>
            <thead><tr>
              <th scope="col">对比 · 标的</th>
              <th scope="col" className="table-number">{enabled ? '报价 / 收盘价' : '收盘价'}</th>
              {equity && <th scope="col">{archived ? '报告日趋势' : '20 日趋势'}</th>}
              {activeColumns.map(({ key, label }) => <th key={key} scope="col" className="table-number"
                aria-sort={key === metric ? (ascending ? 'ascending' : 'descending') : undefined}>
                <button type="button" className="screener-sort" aria-label={`按${enabled && key === 'return1Pct' ? '日涨跌' : label}排序`}
                  onClick={() => changeQuery({ sort: key === defaultSort ? '' : key,
                    direction: key === metric && !ascending ? 'asc' : '' })}>
                  {enabled && key === 'return1Pct' ? '日涨跌' : label}{key === metric ? <SortArrow size={14} aria-hidden="true" /> : <ArrowUpDown size={13} aria-hidden="true" />}
                </button>
              </th>)}
              <th scope="col">SMA50 趋势</th>
              <th scope="col">日线与来源</th>
              <th scope="col">归档引用</th>
            </tr></thead>
            <tbody>{filtered.map((row) => {
              const checked = selected.includes(row.instrumentId);
              const reason = row.closeHistory.length < 2 && (!enabled || row.source === 'demo') ? '至少需要两条连续收盘记录' :
                selected.length >= comparisonLimit ? '最多可选 4 个标的' : '';
              const benchmark = row.benchmarkId && catalog.get(row.benchmarkId);
              return <tr key={row.instrumentId} data-selected={checked}>
                <th scope="row"><div className="screener-instrument">
                  <label title={checked ? '移出对比' : reason || '加入对比'}>
                    <input type="checkbox" aria-label={`对比 ${row.symbol}`} checked={checked} disabled={!checked && !!reason}
                      onChange={() => toggle(row.instrumentId)} />
                  </label>
                  <AssetIcon symbol={row.symbol} size={27} />
                  <div><Link className="text-link" to={stockPath(row.instrumentId)}>{row.symbol}</Link>
                    {!demoOnly && row.source === 'demo' && <> <FixtureBadge /></>}
                    {!enabled && row.status !== 'fresh' && <span className="research-tag" data-state={row.status}>{sourceLabel[row.status]}</span>}
                    <small className="research-muted screener-cell-note screener-name" title={row.name}>
                      {instrumentNames[row.symbol] ?? (row.name === row.symbol ? (row.assetClass === 'crypto' ? '加密货币' : '美股') : row.name)}
                    </small>
                  </div>
                </div></th>
                <td className="table-number screener-price">
                  <strong>{formatPrice(row.quote?.price ?? row.closeHistory.at(-1)?.close)}</strong> <small>{row.currency}</small>
                  {row.quote ? <WatchStamp quote={row.quote} afterHours={row.afterHours} /> : enabled && row.sessionDate &&
                    <small className="research-muted screener-cell-note">{row.sessionDate} 收盘</small>}
                </td>
                {equity && <td>{row.assetClass !== 'equity' ? '—' : signalFor(row, archived) ?
                  <button type="button" className="eq-open" aria-label={row.symbol + ' 收盘趋势依据'}
                    aria-expanded={focus?.instrumentId === row.instrumentId}
                    onClick={() => examine(focus?.instrumentId === row.instrumentId ? undefined : row.instrumentId)}>
                    <RowSignal row={row} archived={archived} opinion={screen.opinions.get(row.instrumentId)} />
                  </button> : <RowSignal row={row} opinion={screen.opinions.get(row.instrumentId)} />}</td>}
                {hasSelections && <td className="table-number screener-score">
                  {row.selection && reportId ? <>
                    <Link className="text-link" aria-label={`查看 ${row.symbol} 选股依据`}
                      to={`/history/evidence/${encodeURIComponent(row.selection.evidenceId)}?reportId=${encodeURIComponent(reportId)}`}>
                      {row.selection.score === null ? '暂不评分' : `${row.selection.score} 分`} ↗
                    </Link>
                    <small className="research-muted screener-cell-note">
                      {row.selection.membersOf.join(' · ') || (row.selection.checkedIndexes.length ? '已查指数未入选' : '成分暂缺')}
                    </small>
                  </> : '—'}
                </td>}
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
                <td className="table-number">{row.cmf5?.toFixed(3) ?? '—'}</td>
                <td className="table-number">{row.cmf20?.toFixed(3) ?? '—'}</td>
                <td className="table-number">{formatNumber(row.rsi14)}</td>
                <td>{row.aboveSma50 === null ? '—' : row.aboveSma50 ? '高于均线' : '不高于均线'}</td>
                <td>{row.sessionDate ? <time dateTime={row.sessionDate}>{row.sessionDate}</time> : '—'}
                  <small className="research-muted screener-cell-note">
                    {row.source === 'demo' ? (demoOnly && <FixtureBadge />) : row.source && (sourceLabel[row.source] ?? row.source)}
                    {row.status === 'fresh' ? ' 可用' : enabled && ` ${sourceLabel[row.status]}`}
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
            <p className="research-muted">选股分使用报告生成时已披露的 AlphaPilot 美股财报。50 分起算，净利率权重 25 分，经营现金流占营收的权重 20 分，各项按「权重 × 比率 ÷（0.25 + 比率绝对值）」取最近整数，负值扣分。属于标普500、纳指100、道指中任一指数加 5 分。缺项不加减，两项均缺或报告期末超过 180 天时不评分。点击分数查看披露和分项。分数仅供研究排序。</p>
            <p className="research-muted">美股按完整交易日计期，对比 SPY。加密货币按完整 UTC 日线计期，USD 交易对对比 BTC/USD。相对收益是同一窗口两者的 20 期收益率之差，正值表示跑赢基准，负值表示跑输基准。样例与实际行情分别计算。</p>
            <p className="research-muted">资金流向指标 CMF 用成交量加权计算近 5 或 20 期收盘价在日内区间的位置，范围为 −1 至 1。正值偏向高点，负值偏向低点。平价日按中性处理，缺量或总量为零时留空。指标无法确认真实资金净流入。</p>
            <p className="research-muted">量比以此前 20 期的平均成交量为基准。缺少连续日线、可比基准或指标时显示「—」，缺失值排在最后，不计入涨跌和趋势判断。样例时效按固定样例截点核对。</p>
          </details>
          {freshnessCheckedAt && <span className="research-muted">时效核对 <UtcTime value={freshnessCheckedAt} /></span>}
        </div>
        {selected.length > 0 && <div className="screener-selection" role="group" aria-label="已选对比标的">
          <div className="screener-picked">
            <div className="screener-chips">
              <span role="status">{selected.length === 1 ? '再选 1 个' : problem && liveSelection ? '仅有分时对比'
                : problem ?? `已选 ${selected.length} / ${comparisonLimit}`}</span>
              {chosen.map((row) => <button type="button" className="button-quiet" key={row.instrumentId}
                aria-label={`移除 ${row.symbol}`} onClick={() => toggle(row.instrumentId)}>
                {row.symbol}<BrandIcon name="close" />
              </button>)}
            </div>
            <button type="button" className="button-quiet" aria-label="清空对比"
              onClick={() => changeQuery({ compare: '' }, true)}>清空<span>对比</span></button>
          </div>
          <div className="screener-selection-actions">
            {liveSelection && selected.length >= 2 && <Link className={dailySelection ? 'secondary-button' : 'research-primary'}
              to={sessionComparisonPath(selected, 'intraday', query)}>分时对比</Link>}
            {reportId && dailySelection ?
              <Link className="research-primary" to={comparisonPath(reportId, selected, query)}>
                <ChartLine size={16} aria-hidden="true" />{liveSelection ? '日线对比' : '对比走势'}
              </Link> :
              !(liveSelection && selected.length >= 2) && <button type="button" className="research-primary" disabled>对比走势</button>}
          </div>
        </div>}
      </Panel>
    </div>
  </>;
}
