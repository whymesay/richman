import { ArrowDown, ArrowUp, ArrowUpDown, ChartSpline, Columns3, LayoutGrid, Rows3, Scale, Star } from 'lucide-react';
import { Link, useLoaderData, useLocation, useOutletContext, useSearchParams } from 'react-router';
import { AssetIcon, instrumentNames } from '../shared/AssetIcon';
import { formatPrice } from '../shared/price';
import { sourceLabel } from '../shared/sourceLabel';
import { RefreshNotice, usePageRefresh } from '../shared/pageRefresh';
import { FixtureBadge, UtcTime } from '../shared/display';
import { SearchField } from '../shared/search-field';
import { useMarketSession } from '../shared/SessionClock';
import { lazy, Suspense } from 'react';
import { LoadingSkeleton, PageLoadFailure, StatePanel } from '../shared/states';
import { DashboardQuotes, useInstrumentPrices } from '../research/DashboardQuote';
import { MarketRefresh } from '../research/MarketRefresh';
import { Breadth } from '../research/boards/Breadth';
import { WatchStamp, withPrice } from '../research/boards/WatchPrice';
import { CloseTrend, Movement } from '../research/PriceTrend';
import { signed } from '../research/numbers';
import { supportsCompany } from '../research/company/contract';
import type { WatchRow } from '../research/boards/WatchPrice';
import { readMarketBoard } from './api';
import { BoardPages } from './BoardPages';
import { BoardDailyLookup } from './BoardDailyLookup';
import type { BoardRefresh } from './BoardDailyLookup';
import { directoryState, stockPath } from './contract';
import type { Instrument, MarketBoard } from './contract';
import { quoteSources } from './latestQuote';
import { instrumentMatch } from './instrumentSearch';
import { RowSignal, SignalFilter, SignalLink, useSignalScreen } from './EquitySignal';
import type { EquityOpinion } from '../research/contract';
import './market-board.css';

const BoardComparison = lazy(() => import('./BoardComparison')
  .then(module => ({ default: module.BoardComparison }))
  .catch(() => ({ default: PageLoadFailure })));

const ResearchBoard = lazy(() => import('./ResearchBoard')
  .then(module => ({ default: module.ResearchBoard }))
  .catch(() => ({ default: PageLoadFailure })));

const JudgmentBoard = lazy(() => import('./JudgmentBoard').catch(() => ({ default: PageLoadFailure })));

const pageSize = 12;
const exchanges: Record<string, string> = { XNAS: 'Nasdaq', XNYS: 'NYSE', ARCX: 'NYSE Arca', BATS: 'Cboe' };
const measures = {
  day: { label: '日涨跌', value: (row: WatchRow) => row.return1Pct },
  post: { label: '盘后变动', value: (row: WatchRow) => row.afterHours?.pct ?? null },
  five: { label: '近 5 日', value: (row: WatchRow) => row.status === 'fresh' ? row.return5Pct : null },
  twenty: { label: '近 20 日', value: (row: WatchRow) => row.status === 'fresh' ? row.return20Pct : null },
};

export function MarketBoardPage() {
  const initial = useLoaderData<MarketBoard>();
  const refresh = usePageRefresh(initial, (_, signal) => readMarketBoard(initial.assetClass, signal), 60_000);
  const board = refresh.data;
  const [query] = useSearchParams();
  return <>
    <RefreshNotice subject="行情目录" refresh={refresh} />
    {query.has('compare') ? <Suspense fallback={<LoadingSkeleton label="正在加载走势对比…" />}>
      <BoardComparison refresh={refresh} />
    </Suspense>
      : <DashboardQuotes enabled={board.dataMode === 'live' &&
        (board.assetClass === 'crypto' || !['research', 'judgment'].includes(query.get('view') ?? ''))}>
        <MarketDirectory board={board} refresh={refresh} />
      </DashboardQuotes>}
  </>;
}

function MarketDirectory({ board, refresh }: { board: MarketBoard; refresh: BoardRefresh }) {
  const instruments = useOutletContext<Instrument[]>();
  const [query, setQuery] = useSearchParams();
  const session = useMarketSession();
  const crypto = board.assetClass === 'crypto';
  const heat = query.get('view') === 'heat';
  const research = !crypto && query.get('view') === 'research';
  const judgment = !crypto && query.get('view') === 'judgment';
  const search = query.get('q') ?? '';
  const following = query.get('watch') === '1';
  const watched = new Set(board.watched);
  const groups = new Map(instruments.map(item => [item.id, crypto ? item.quote ?? item.currency : item.mic ?? '']));
  const venues = [...new Set(board.rows.map(row => groups.get(row.instrumentId)).filter(Boolean))];
  const venue = venues.find(code => code === query.get('market')) ?? '';
  const matching = board.rows.filter(row => (!(research || judgment) || (row.currency === 'USD' && supportsCompany(row.instrumentId))) &&
    (!following || watched.has(row.instrumentId)) &&
    (!venue || groups.get(row.instrumentId) === venue) && instrumentMatch(row, search));
  const screen = useSignalScreen(matching, query, !crypto && !judgment);
  const filtered = screen.visible;
  // Page membership is stable when a price moves. Ordering changes only within
  // the current page, without opening connections for the rest of the catalog.
  filtered.sort((a, b) => Number(watched.has(b.instrumentId)) - Number(watched.has(a.instrumentId)));
  const pages = Math.max(1, Math.ceil(filtered.length / pageSize));
  const page = Math.max(1, Math.min(pages, Math.floor(Number(query.get('page'))) || 1));
  const selected = research || judgment ? [] : filtered.slice((page - 1) * pageSize, page * pageSize);
  const book = useInstrumentPrices(selected.filter(row => row.source !== 'demo').map(row => row.instrumentId));
  const allowPost = !crypto && book.enabled && session?.extended === 'afterhours';
  const options = (Object.keys(measures) as (keyof typeof measures)[]).filter(key => key !== 'post' || allowPost);
  const metric = options.find(key => query.get('period') === key) ?? 'day';
  const { label, value } = measures[metric];
  const order = query.get('sort');
  const direction = order === 'up' ? 1 : order === 'down' ? -1 : 0;
  const rows = selected.map(row => withPrice(row, book));
  if (direction) rows.sort((a, b) => {
    const left = value(a), right = value(b);
    return left == null || right == null ? Number(left == null) - Number(right == null) : direction * (left - right);
  });
  const SortIcon = direction ? direction === 1 ? ArrowUp : ArrowDown : ArrowUpDown;
  const sortLabel = direction < 0 ? '跌幅优先' : direction > 0 ? '恢复默认顺序' : '涨幅优先';
  function change(key: string, option: string) {
    const next = new URLSearchParams(query);
    if (option) next.set(key, option);
    else next.delete(key);
    if (['q', 'watch', 'market', 'bias', 'co', 'fund', 'rank', 'basis', 'call', 'check', 'cohort', 'horizon'].includes(key) ||
      (key === 'view' && (research || judgment || option === 'research' || option === 'judgment'))) {
      next.delete('page');
    }
    if (key === 'view' && (judgment || option === 'judgment')) {
      next.delete('bias');
      next.delete('call');
      next.delete('check');
      next.delete('horizon');
      next.delete('cohort');
    }
    if (key === 'view' && research) {
      next.delete('co');
      next.delete('fund');
      next.delete('rank');
      next.delete('basis');
    }
    setQuery(next, { replace: key === 'q', preventScrollReset: key !== 'page', flushSync: true });
  }
  function clear() {
    const next = new URLSearchParams(query);
    for (const key of ['q', 'market', 'watch', 'page', 'bias', 'co', 'fund', 'rank', 'basis', 'call', 'check']) next.delete(key);
    setQuery(next, { replace: true, preventScrollReset: true });
  }
  const pageName = crypto ? '加密货币行情' : '美股行情';
  return <div className="market-directory">
    <div className="md-filters">
      <SearchField aria-label="筛选行情" value={search} placeholder={crypto ? '名称或交易对' : '股票或公司'}
        onValueChange={text => change('q', text)} clearLabel="清空行情搜索" />
      {venues.length > 1 && <select aria-label={crypto ? '计价币' : '交易所'} className="field-control" value={venue}
        onChange={event => change('market', event.target.value)}>
        <option value="">{crypto ? '全部计价币' : '全部交易所'}</option>
        {venues.map(code => code && <option key={code} value={code}>{exchanges[code] ?? code}</option>)}
      </select>}
      <button type="button" className="secondary-button md-watch" aria-label="仅自选" title="仅自选"
        aria-pressed={following} onClick={() => change('watch', following ? '' : '1')}>
        <Star size={15} fill={following ? 'currentColor' : 'none'} aria-hidden="true" />仅自选
      </button>
      <div className="segmented-control md-layout" role="group" aria-label="行情视图">
        <button type="button" className="segmented-option" aria-pressed={!heat && !research && !judgment} onClick={() => change('view', '')}>
          <Rows3 size={16} aria-hidden="true" />列表</button>
        <button type="button" className="segmented-option" aria-pressed={heat} onClick={() => change('view', 'heat')}>
          <LayoutGrid size={16} aria-hidden="true" />热力图</button>
        {!crypto && <button type="button" className="segmented-option" aria-pressed={research}
          onClick={() => !research && change('view', 'research')}>
          <Columns3 size={16} aria-hidden="true" />研究对照</button>}
        {!crypto && <button type="button" className="segmented-option" aria-pressed={judgment}
          onClick={() => !judgment && change('view', 'judgment')}>
          <Scale size={16} aria-hidden="true" />综合判断</button>}
      </div>
      <MarketRefresh refresh={refresh} action={book.enabled ? '刷新行情' : '重新读取日线'} subject="行情目录" iconOnly />
    </div>
    <SignalFilter screen={screen} change={bias => change('bias', bias)} />
    {judgment ? <Suspense fallback={<LoadingSkeleton label="正在核对综合判断…" />}>
      <JudgmentBoard key={board.dataMode} board={board} rows={filtered} change={change} clear={clear} />
    </Suspense> : research ? <Suspense fallback={<LoadingSkeleton label="正在加载研究对照…" />}>
      <ResearchBoard key={board.dataMode} board={board} rows={filtered} opinions={screen.opinions}
        refresh={refresh} change={change} clear={clear} />
    </Suspense> : rows.length ? <div className="md-content">
      <div className="md-tools">
        <div className="segmented-control" role="group" aria-label="涨跌区间">
          {options.map(key => <button key={key} type="button" className="segmented-option" aria-pressed={metric === key}
            onClick={() => change('period', key === 'day' ? '' : key)}>{measures[key].label}</button>)}
        </div>
        <button type="button" className="md-sort text-link" onClick={() => change('sort', direction < 0 ? 'up' : direction > 0 ? '' : 'down')}
          data-sorted={direction || undefined} aria-label={`${pages > 1 ? '本页' : ''}${label}，${sortLabel}`} title={sortLabel}>
          <span>{direction < 0 ? '涨幅优先' : direction > 0 ? '跌幅优先' : '默认顺序'}</span><SortIcon size={16} aria-hidden />
        </button>
      </div>
      <div className="md-summary">
        <Breadth rows={rows} total={pages > 1 ? filtered.length : board.rows.length} label={label} value={value} paged={pages > 1} />
        {board.dataMode === 'demo' ? <FixtureBadge />
          : <BoardDailyLookup key={selected.map(row => row.instrumentId).join(',')} rows={selected} refresh={refresh} />}
      </div>
      <MarketRows rows={rows} label={label} value={value} pageName={pageName} watched={watched}
        opinions={screen.opinions} groups={groups} live={book.enabled} heat={heat} post={metric === 'post'} />
      <BoardPages page={page} pages={pages} change={change} />
    </div> : <StatePanel layout="panel" title={board.rows.length ? '没有匹配的标的' : '当前目录暂无可用标的'}
      actions={board.rows.length ? <button type="button" className="secondary-button" onClick={clear}>清除筛选</button> : undefined} />}
    {!research && !judgment && <div className="md-note">
      <span>{metric === 'post' ? '盘后变动仅与同源的当日收盘价比较。' : metric !== 'day'
        ? `区间涨跌按已完成的${crypto ? ' UTC 日线' : '交易日收盘价'}计算，未更新的日线不参与排名。` : book.enabled
          ? '最新价随行情更新。缺少可比前收的标的不计入涨跌。' : '日涨跌按相邻两次收盘价计算。'}
        {!crypto && ' 趋势按收盘价与 20 日前、20 日及 50 日均线比较。'}
        {heat && ' 色块等大，颜色越深表示涨跌幅度越大。'}{pages > 1 && ' 涨跌统计和排序仅限本页。'}</span>
      <span>日线核对 <UtcTime value={board.freshnessCheckedAt} /></span>
    </div>}
  </div>;
}

function QuoteStamp({ row, live }: { row: WatchRow; live: boolean }) {
  if (row.quote) return <WatchStamp quote={row.quote} />;
  if (!row.sessionDate) return <small>{live ? '暂无报价' : '暂无日线'}</small>;
  return <small title={row.source ? sourceLabel[row.source] ?? row.source : undefined}>
    <time dateTime={row.sessionDate}>{row.sessionDate}</time> {row.status === 'stale' ? '历史收盘' : '收盘'}
  </small>;
}

function MarketRows({ rows, label, value, watched, groups, live, heat, pageName, post, opinions }: {
  rows: WatchRow[]; label: string; value: (row: WatchRow) => number | null; watched: Set<string>;
  groups: Map<string, string>; live: boolean; heat: boolean; pageName: string; post: boolean;
  opinions: Map<string, EquityOpinion>;
}) {
  const state = directoryState(useLocation());
  const equity = rows[0]?.assetClass === 'equity';
  const prepared = rows.map(row => {
    const id = row.instrumentId;
    const group = groups.get(id) ?? '';
    const name = instrumentNames[row.symbol] ?? (row.name !== row.symbol ? row.name : '');
    const move = value(row);
    const price = formatPrice(row.quote?.price ?? row.closeHistory.at(-1)?.close);
    const path = stockPath(id, post ? 'afterhours' : undefined);
    const symbol = <span className="md-symbol">{row.symbol}
      {watched.has(id) && <Star size={12} fill="currentColor" aria-label="已自选" role="img" />}</span>;
    return { row, id, name, move, price, path, symbol, venue: exchanges[group] ?? group };
  });
  if (heat) return <ul className="md-map" aria-label={pageName + '热力图'}>
    {prepared.map(({ row, id, name, move, price, path, symbol }) => {
      const intensity = move === null || move === 0 ? 0 : Math.abs(move) < 1 ? 1 : Math.abs(move) < 3 ? 2 : 3;
      return <li key={id}>
        <Link state={state} to={path} data-direction={move ? move > 0 ? 'up' : 'down' : undefined} data-level={intensity}>
          <span className="md-key"><AssetIcon symbol={row.symbol} size={24} />{symbol}</span>
          <span className="md-company" title={name}>{name}</span>
          {equity && <RowSignal row={row} opinion={opinions.get(id)} />}
          <strong><span className="sr-only">{label} </span>{signed(move)}</strong>
          <span className="md-price">{price} <small>{row.currency}</small></span>
          <QuoteStamp row={row} live={live} />
        </Link>
      </li>;
    })}
  </ul>;
  return <table className="md-table" data-equity={equity}>
    <caption className="sr-only">{pageName}列表</caption>
    <thead><tr>
      <th scope="col">标的</th><th scope="col">{live ? '最新价' : '收盘价'}</th><th scope="col">{label}</th>
      {equity && <th scope="col" className="md-signal">20 日趋势</th>}
      <th scope="col" className="md-reference">{post ? '当日收盘' : '近 20 日走势'}</th>
      <th scope="col" className="md-source">行情源</th>
      {live && <th scope="col" className="md-action">分时</th>}
    </tr></thead>
    <tbody>{prepared.map(({ row, id, name, move, price, path, symbol, venue }) =>
      <tr key={id}>
        <th scope="row">
          <Link state={state} to={path} className="md-key" aria-label={row.symbol + ' 行情详情'}>
            <AssetIcon symbol={row.symbol} size={30} />
            <span>{symbol}
              <span className="md-company" title={[venue, name].filter(Boolean).join(' · ')}>
                {row.assetClass !== 'crypto' && venue && <span>{venue} · </span>}{name}
              </span>
            </span>
          </Link>
        </th>
        <td>
          <strong className="md-price">{price} <small>{row.currency}</small></strong>
          <QuoteStamp row={row} live={live} />
        </td>
        <td><Movement value={move} /></td>
        {equity && <td className="md-signal"><SignalLink row={row} opinion={opinions.get(id)} state={state} /></td>}
        <td className="md-reference">{post ? formatPrice(row.afterHours?.close)
          : row.status !== 'fresh' || row.return20Pct == null ? '—' : <Link state={state} to={stockPath(id)}
            aria-label={`查看 ${row.symbol} 日 K，近 20 日 ${signed(row.return20Pct)}`} title={`近 20 日 ${signed(row.return20Pct)}`}>
            <CloseTrend row={row} />
          </Link>}</td>
        <td className="md-source">{row.quote ? quoteSources[row.quote.source] ?? row.quote.source
          : row.source ? sourceLabel[row.source] ?? row.source : '—'}</td>
        {live && <td className="md-action">
          <Link state={state} className="icon-control" to={stockPath(id, post ? 'afterhours' : 'intraday')}
            aria-label={`查看 ${row.symbol} 分时`} title={`查看 ${row.symbol} 分时`}><ChartSpline size={17} aria-hidden /></Link>
        </td>}
      </tr>)}</tbody>
  </table>;
}
