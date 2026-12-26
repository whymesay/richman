import { formatPrice } from '../shared/price';
import { useState } from 'react';
import { BellPlus, ChevronUp, LayoutGrid, Plus, Rows3 } from 'lucide-react';
import { Link, useLoaderData, useSearchParams } from 'react-router';
import { AssetIcon, instrumentNames } from '../shared/AssetIcon';
import { readPreference, remember } from '../shared/preferences';
import { FixtureBadge, UtcTime } from '../shared/display';
import { PageHeading } from '../shared/page-heading';
import { SearchField } from '../shared/search-field';
import { StatePanel } from '../shared/states';
import { Notice } from '../shared/surfaces';
import type { Refresh } from '../shared/pageRefresh';
import { MarketRefresh } from './MarketRefresh';
import { RefreshNotice, usePageRefresh } from '../shared/pageRefresh';
import { stockPath } from '../stocks/contract';
import { SignalFilter, SignalLink, useSignalScreen } from '../stocks/EquitySignal';
import { instrumentMatch } from '../stocks/instrumentSearch';
import type { loadWatchlist } from './boards/api';
import { readWatchlistPage, unfollow } from './boards/api';
import type { WatchBoard } from './boards/contract';
import { Breadth } from './boards/Breadth';
import { RefreshReport } from './boards/RefreshReport';
import { companyPath, supportsCompany } from './company/contract';
import { useQuoteMode } from './useQuoteMode';
import { DashboardQuotes, useInstrumentPrices } from './DashboardQuote';
import type { EquityOpinion, ScreenerRow } from './contract';
import { CloseTrend, Movement } from './PriceTrend';
import { reportPath } from './researchActions';
import { DataTable, EvidenceLinks, Feedback, formatNumber, natureLabel, sourceLabel, useResearchAction } from './ui';
import { WatchlistPanel } from './WatchlistPanel';
import { WatchStamp, withPrice } from './boards/WatchPrice';
import type { WatchRow } from './boards/WatchPrice';

function RemoveWatch({ row }: { row: ScreenerRow }) {
  const [confirming, setConfirming] = useState(false);
  const task = useResearchAction();
  return confirming ? <div className="research-actions">
    <span className="research-muted">保留持仓、提醒和历史记录。</span>
    <button className="secondary-button" type="button" disabled={task.busy} onClick={() => void task.execute(async () => {
      await unfollow(row.instrumentId);
      await task.refresh();
    })}>确认移除</button>
    <button className="button-quiet" type="button" disabled={task.busy} onClick={() => setConfirming(false)}>取消</button>
    <Feedback {...task} />
  </div> : <button type="button" className="button-quiet" aria-label={`移除关注 ${row.symbol}`}
    onClick={() => setConfirming(true)}>移除关注</button>;
}

function WatchIdentity({ row, card = false }: { row: WatchRow; card?: boolean }) {
  const symbol = <Link className="text-link" to={stockPath(row.instrumentId)}>{row.symbol}</Link>;
  return <>
    <AssetIcon symbol={row.symbol} size={34} />
    <div className="watch-name">
      {card ? <h2>{symbol}</h2> : symbol}
      <span>{instrumentNames[row.symbol] ?? (row.name !== row.symbol ? row.name : row.assetClass === 'crypto' ? '加密货币' : '美股')}</span>
    </div>
    {row.assetClass === 'equity' && supportsCompany(row.instrumentId) &&
      <Link className="text-link" to={companyPath(row.instrumentId)}>公司研究</Link>}
    {row.source === 'demo' && <FixtureBadge />}
    {row.status !== 'fresh' && <span className="research-tag" data-state={row.status}>
      {row.status === 'stale' ? '日线延迟' : '暂无归档日线'}</span>}
  </>;
}

function WatchTable({ rows, board, live, opinions }: {
  rows: WatchRow[]; board: WatchBoard; live: boolean; opinions: Map<string, EquityOpinion>;
}) {
  const equity = rows.some(row => row.assetClass === 'equity');
  return <div className="watch-table">
    <DataTable caption="自选行情" stickyFirst numericColumns={equity ? [1, 3, 4, 5, 6, 7] : [1, 2, 3, 4, 5, 6]}
      labels={['标的', live ? '报价 / 收盘价' : '收盘价', ...(equity ? ['20 日趋势'] : []), '日涨跌', '5 日涨跌', '20 日涨跌', '近 20 日', 'RSI 14', '收盘日期', '提醒']}>
      {rows.map(row => {
        const query = new URLSearchParams({ instrument: row.instrumentId });
        const count = board.conditions.filter(rule => rule.instrumentId === row.instrumentId).length;
        return <tr key={row.instrumentId}>
          <th scope="row"><div className="watch-table-symbol"><WatchIdentity row={row} /></div></th>
          <td className="table-number">
            <strong>{formatPrice(row.quote?.price ?? row.closeHistory.at(-1)?.close)}</strong> <small>{row.currency}</small>
            {row.quote ? <WatchStamp quote={row.quote} afterHours={row.afterHours} /> : live && row.sessionDate && <small className="watch-close">{row.sessionDate} 收盘</small>}
          </td>
          {equity && <td>{row.assetClass === 'equity' ? <SignalLink row={row} opinion={opinions.get(row.instrumentId)} /> : '—'}</td>}
          <td className="table-number"><Movement value={row.return1Pct} /></td>
          <td className="table-number"><Movement value={row.return5Pct} /></td>
          <td className="table-number"><Movement value={row.return20Pct} /></td>
          <td className="table-number">{row.return20Pct !== null ? <CloseTrend row={row} /> : '—'}</td>
          <td className="table-number">{formatNumber(row.rsi14)}</td>
          <td>{row.sessionDate ?? '—'}<small>{row.source && (sourceLabel[row.source] ?? row.source)}</small></td>
          <td><Link className="text-link" to={`/alerts?${query}`} aria-label={`设置 ${row.symbol} 提醒，已启用 ${count} 条`}>
            <BellPlus size={16} aria-hidden="true" />{count || '设置'}</Link>
          </td>
        </tr>;
      })}
    </DataTable>
  </div>;
}

function WatchItem({ row, board, opinion }: { row: WatchRow; board: WatchBoard; opinion?: EquityOpinion }) {
  const id = row.instrumentId;
  const query = new URLSearchParams({ instrument: id });
  const event = board.latestEvents[id];
  const conditions = board.conditions.filter(rule => rule.instrumentId === id);
  return <article className="research-panel watch-card" aria-label={row.symbol}>
    <header className="research-row-title">
      <WatchIdentity row={row} card />
      <SignalLink row={row} opinion={opinion} />
    </header>
    <div className="watch-quote">
      <div>
        <strong>{formatPrice(row.quote?.price ?? row.closeHistory.at(-1)?.close)}</strong> <span>{row.currency}</span>{' '}
        {row.quote?.session === 'afterhours' && <span>日涨跌</span>}<Movement value={row.return1Pct} />
        {row.quote && <div className="research-meta"><WatchStamp quote={row.quote} afterHours={row.afterHours} /></div>}
        <div className="research-meta">{row.sessionDate ? <>
          <span>{row.sessionDate} {row.quote ? '日线' : '收盘'}</span>
          {row.source && row.source !== 'demo' && (sourceLabel[row.source] ?? row.source)}
          {row.evidenceId && <EvidenceLinks ids={[row.evidenceId]} reportId={board.reportId ?? undefined} />}
        </> : '更新盘中研究后可查看归档日线。'}</div>
      </div>
      {row.return20Pct !== null && <div className="watch-trend">
        <CloseTrend row={row} /><span>20 日 <Movement value={row.return20Pct} /></span>
      </div>}
    </div>
    <dl className="watch-indicators">
      <div><dt>5 日涨跌</dt><dd><Movement value={row.return5Pct} /></dd></div>
      <div><dt>RSI 14</dt><dd>{formatNumber(row.rsi14)}</dd></div>
      <div><dt>20 日量比</dt><dd>{row.relativeVolume20 === null ? '—' : `${formatNumber(row.relativeVolume20)}×`}</dd></div>
      <div><dt>SMA 50</dt><dd>{row.aboveSma50 === null ? '—' : row.aboveSma50 ? '均线上方' : '均线及以下'}</dd></div>
    </dl>
    <div className="watch-event">
      <div className="research-meta"><span>最新事件</span>
        {event && <><span className={`nature-${event.nature}`}>{natureLabel[event.nature]}</span>
          <UtcTime value={event.publishedAt} />{event.demo && <FixtureBadge />}</>}
      </div>
      {event ? <Link className="text-link" to={`/intelligence?${query}#event-${encodeURIComponent(event.id)}`}>{event.title}</Link>
        : <p className="research-muted">暂无相关事件</p>}
    </div>
    <footer>
      <div className="research-row-title"><h3>触发条件 · {conditions.length}</h3>
        <Link className="text-link" to={`/alerts?${query}`}><BellPlus size={14} aria-hidden="true" />设置提醒</Link>
      </div>
      {conditions.length > 0 && <ul className="research-list">{conditions.map(rule => <li className="research-list-item" key={rule.id}>
        {rule.conditionLabel} {rule.lastStatus === 'matched' && <span className="research-tag">已满足</span>}
      </li>)}</ul>}
      {board.removable.includes(id) && <RemoveWatch row={row} />}
    </footer>
  </article>;
}

const viewKey = 'richman.watch.view';
const sortOptions: Record<string, string> = { default: '关注顺序', gain: '日涨幅优先', loss: '日跌幅优先', month: '20 日涨幅优先' };

export function WatchlistPage() {
  const initial = useLoaderData<typeof loadWatchlist>();
  const mode = useQuoteMode(initial.mode);
  const refresh = usePageRefresh(initial.data, (_, signal) => readWatchlistPage(signal), 60_000);
  return <>
    <RefreshNotice subject="自选列表" refresh={refresh} />
    {mode.notice}
    <DashboardQuotes enabled={mode.live}><Watchlist {...refresh.data} refresh={refresh} /></DashboardQuotes>
  </>;
}

function Watchlist({ board, instruments, refresh }: Awaited<ReturnType<typeof readWatchlistPage>> & { refresh: Refresh }) {
  const [query, setQuery] = useSearchParams();
  const [adding, setAdding] = useState(false);
  const [table, setTable] = useState(() => readPreference(viewKey) === 'table');
  const text = query.get('q') ?? '';
  const asset = ['equity', 'crypto'].find(key => key === query.get('asset')) ?? '';
  const order = Object.keys(sortOptions).find(key => key === query.get('sort')) ?? 'default';
  const matching = board.rows.filter(row => (!asset || row.assetClass === asset) && instrumentMatch(row, text));
  const screen = useSignalScreen(matching, query, asset !== 'crypto' && board.rows.some(row => row.assetClass === 'equity'));
  const { visible } = screen;
  const book = useInstrumentPrices(visible.filter(row => row.source !== 'demo').map(row => row.instrumentId));
  const { enabled } = book;
  const rows = visible.map(row => withPrice(row, book));
  if (order !== 'default') {
    const key = order === 'month' ? 'return20Pct' : 'return1Pct';
    rows.sort((a, b) => {
      const left = a[key];
      const right = b[key];
      if (left === null || right === null) return Number(left === null) - Number(right === null);
      return order === 'loss' ? left - right : right - left;
    });
  }
  function filter(key: string, value: string) {
    setQuery(current => {
      const next = new URLSearchParams(current);
      if (key === 'asset' && value === 'crypto') next.delete('bias');
      if (value) next.set(key, value); else next.delete(key);
      return next;
    }, { replace: true, preventScrollReset: true, flushSync: true });
  }
  function view(value: boolean) {
    setTable(value);
    remember(viewKey, value ? 'table' : 'cards');
  }
  return <>
    <PageHeading title="自选看板" description={enabled ? '跟踪最新价和日涨跌。多日涨跌与技术指标按已收盘日线计算。' :
      '跟踪自选标的的收盘行情、最新事件和价格提醒。'}>
      <button type="button" className="secondary-button" aria-expanded={adding} aria-controls="watch-picker"
        onClick={() => setAdding(!adding)}>{adding ? <><ChevronUp size={16} aria-hidden="true" />收起添加</> : <><Plus size={16} aria-hidden="true" />添加关注</>}</button>
      {enabled && <MarketRefresh refresh={refresh} action="刷新行情" subject="自选列表" />}
      <RefreshReport initial={!board.reportId} />
    </PageHeading>
    <div className="research-stack">
      <div id="watch-picker" hidden={!adding}>{adding && <WatchlistPanel instruments={instruments}
        settings={{ instruments: board.rows.map(row => row.instrumentId), unknownInstruments: board.unknownInstruments }} />}</div>
      {!adding && board.unknownInstruments.length > 0 && <Notice tone="warning">
        尚未注册的关注标的 {board.unknownInstruments.join('、')}
      </Notice>}
      <div className="watch-filters">
        <div className="segmented-control watch-asset-filter" role="group" aria-label="市场筛选">
          {([['', '全部'], ['equity', '美股'], ['crypto', '加密货币']] as const).map(([value, name]) =>
            <button type="button" key={value} className="segmented-option" aria-pressed={asset === value} onClick={() => filter('asset', value)}>{name}</button>)}
        </div>
        <SearchField value={text} aria-label="筛选自选标的" maxLength={120} placeholder="代码、名称或交易对"
          onValueChange={value => filter('q', value)} />
        <select className="field-control" value={order} aria-label="自选排序"
          onChange={event => filter('sort', event.target.value === 'default' ? '' : event.target.value)}>
          {Object.entries(sortOptions).map(([value, name]) => <option key={value} value={value}>{name}</option>)}
        </select>
        <div className="segmented-control watch-switch" role="group" aria-label="自选布局">
          <button className="segmented-option" type="button" title="卡片视图" aria-label="卡片视图" aria-pressed={!table}
            onClick={() => view(false)}><LayoutGrid size={16} aria-hidden="true" /></button>
          <button className="segmented-option" type="button" title="表格视图" aria-label="表格视图" aria-pressed={table}
            onClick={() => view(true)}><Rows3 size={16} aria-hidden="true" /></button>
        </div>
      </div>
      <SignalFilter screen={screen} change={bias => filter('bias', bias)} />
      <div className="research-row-title watch-summary">
        <Breadth rows={rows} total={board.rows.length} />
        {board.reportId && board.reportCreatedAt && <Link className="text-link" to={reportPath(board.reportId)}>
          报告 <UtcTime value={board.reportCreatedAt} /></Link>}
      </div>
      {rows.length ? table ? <WatchTable rows={rows} board={board} live={enabled} opinions={screen.opinions} /> : <div className="watch-grid">
        {rows.map(row => <WatchItem key={row.instrumentId} board={board} row={row} opinion={screen.opinions.get(row.instrumentId)} />)}
      </div> : <StatePanel layout="compact" title={text || asset || screen.bias ? '没有匹配的自选标的' : '暂无关注标的'}
        actions={(text || asset || screen.bias) && <Link className="secondary-button" to="/watchlist">清除筛选</Link>} />}
      <p className="research-muted">{enabled ? '暂无报价时显示最近收盘价，缺失涨跌幅不计入涨跌家数。' : '涨跌幅按连续收盘价计算。'}美股按交易日，加密货币按完整 UTC 日。可到系统设置的<Link to="/settings?section=subscriptions" className="text-link">关注与日历</Link>调整关注列表。</p>
    </div>
  </>;
}
