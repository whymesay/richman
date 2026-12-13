import { useState } from 'react';
import { BellPlus, ChartCandlestick, ChevronUp, Coins, Plus } from 'lucide-react';
import { Link, useLoaderData, useSearchParams } from 'react-router';
import { FixtureBadge, UtcTime } from '../shared/display';
import { PageHeading } from '../shared/page-heading';
import { SearchField } from '../shared/search-field';
import { StatePanel } from '../shared/states';
import { Notice } from '../shared/surfaces';
import { stockPath } from '../stocks/contract';
import { instrumentMatch } from '../stocks/instrumentSearch';
import type { loadWatchlist } from './boards/api';
import { unfollow } from './boards/api';
import type { WatchBoard } from './boards/contract';
import { Breadth } from './boards/Breadth';
import { RefreshReport } from './boards/RefreshReport';
import type { ScreenerRow } from './contract';
import { CloseTrend, Movement } from './PriceTrend';
import { reportPath } from './researchActions';
import { EvidenceLinks, Feedback, formatNumber, natureLabel, sourceLabel, useResearchAction } from './ui';
import { WatchlistPanel } from './WatchlistPanel';
import './boards/styles.css';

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

function WatchItem({ row, board }: { row: ScreenerRow; board: WatchBoard }) {
  const id = row.instrumentId;
  const query = new URLSearchParams({ instrument: id });
  const event = board.latestEvents[id];
  const conditions = board.conditions.filter(rule => rule.instrumentId === id);
  const AssetIcon = row.assetClass === 'crypto' ? Coins : ChartCandlestick;
  return <article className="research-panel watch-card" aria-label={row.symbol}>
    <header className="research-row-title">
      <span className="watch-asset" data-kind={row.assetClass}><AssetIcon size={18} aria-hidden="true" /></span>
      <h2><Link className="text-link" to={stockPath(id)}>{row.symbol}</Link>
        <span>{row.name === row.symbol ? (row.assetClass === 'crypto' ? '加密货币' : '美股') : row.name}</span>
      </h2>
      {row.source === 'demo' && <FixtureBadge />}
      {row.status !== 'fresh' && <span className="research-tag" data-state={row.status}>
        {row.status === 'stale' ? '行情已过期' : '暂无归档日线'}</span>}
    </header>
    <div className="watch-quote">
      <div>
        <strong>{formatNumber(row.closeHistory.at(-1)?.close)}</strong> <span>{row.currency}</span>{' '}
        <Movement value={row.return1Pct} />
        <div className="research-meta">{row.sessionDate ? <>
          <span>{row.sessionDate} 收盘</span>
          {row.source && row.source !== 'demo' && (sourceLabel[row.source] ?? row.source)}
          {row.evidenceId && <EvidenceLinks ids={[row.evidenceId]} reportId={board.reportId ?? undefined} />}
        </> : '更新盘中研究后可查看已采集的行情。'}</div>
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

export function WatchlistPage() {
  const { board, instruments } = useLoaderData<typeof loadWatchlist>();
  const [query, setQuery] = useSearchParams();
  const [adding, setAdding] = useState(false);
  const text = query.get('q') ?? '';
  const rows = board.rows.filter(row => instrumentMatch(row, text));
  return <>
    <PageHeading title="自选看板" description="按关注顺序展示最近一份报告的完整日线、最新归档事件和已启用的提醒。">
      <button type="button" className="secondary-button" aria-expanded={adding} aria-controls="watch-picker"
        onClick={() => setAdding(!adding)}>{adding ? <><ChevronUp size={16} aria-hidden="true" />收起添加</> : <><Plus size={16} aria-hidden="true" />添加关注</>}</button>
      <RefreshReport initial={!board.reportId} />
    </PageHeading>
    <div className="research-stack">
      <div id="watch-picker" hidden={!adding}>{adding && <WatchlistPanel instruments={instruments}
        settings={{ instruments: board.rows.map(row => row.instrumentId), unknownInstruments: board.unknownInstruments }} />}</div>
      {!adding && board.unknownInstruments.length > 0 && <Notice tone="warning">
        尚未注册的关注标的 {board.unknownInstruments.join('、')}
      </Notice>}
      <div className="research-row-title watch-filters">
        <SearchField value={text} aria-label="筛选自选标的" maxLength={120} placeholder="筛选代码、名称或交易对"
          onValueChange={value => setQuery(current => {
            const next = new URLSearchParams(current);
            if (value) next.set('q', value); else next.delete('q');
            return next;
          }, { replace: true, preventScrollReset: true })} />
        <Breadth rows={rows} total={board.rows.length} />
        {board.reportId && board.reportCreatedAt && <Link className="text-link" to={reportPath(board.reportId)}>
          报告 <UtcTime value={board.reportCreatedAt} /></Link>}
      </div>
      {rows.length ? <div className="watch-grid">
        {rows.map(row => <WatchItem key={row.instrumentId} board={board} row={row} />)}
      </div> : <StatePanel layout="compact" title={text ? '没有匹配的自选标的' : '暂无关注标的'}
        actions={text && <Link className="secondary-button" to="/watchlist">清除筛选</Link>} />}
      <p className="research-muted">涨跌幅按连续收盘价计算。美股按交易日，加密货币按完整 UTC 日。默认研究标的由部署配置管理。</p>
    </div>
  </>;
}
