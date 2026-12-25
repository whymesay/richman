import { useEffect, useRef, useState } from 'react';
import { Link, useLoaderData, useSearchParams } from 'react-router';
import { Pause, Play, RefreshCw } from 'lucide-react';
import { PageHeading } from '../shared/page-heading';
import { RefreshNotice, usePageRefresh } from '../shared/pageRefresh';
import { StatePanel } from '../shared/states';
import { ActivityTabs } from './ActivityTabs';
import { readActivity, readTrades, setWatch, type loadActivity } from './api';
import { activityPath, marketDetailPath, marketTopics, selectedTopic } from './contract';
import type { MarketMovers, ListedMarket, MarketFlow, MarketTrade, TradeActivity } from './contract';
import { FixtureBadge, formatPercent, MarketTime } from './display';
import { FavoriteButton, useFavorites } from './favorites';
import { useTitles } from './Translation';
import { TradeAlerts } from './TradeAlerts';
import { WalletProfile } from './WalletProfile';
import { Consensus } from './Consensus';
import { Wallets } from './Wallets';
import { FlowHistoryPage, TradeFilters } from './FlowHistoryPage';
import { amount, appendTrades, netLabel, number, performancePath, shortWallet, sign, walletPath } from './tradeTools';
import './markets.css';
import './activity.css';

const signed = new Intl.NumberFormat('zh-CN', { signDisplay: 'exceptZero', maximumFractionDigits: 2 });
type Row = ListedMarket | MarketTrade | MarketFlow;

// Scope updates to one sample query. Changing the amount, time or market starts a fresh baseline.
function useNewTrades(initial: object, sample?: TradeActivity) {
  const previous = useRef<{ initial: object; ids: Set<string> }>(undefined);
  const [added, setAdded] = useState(new Set<string>());
  useEffect(() => {
    const current = new Set(sample?.trades.map(trade => trade.id));
    const last = previous.current;
    const next = new Set<string>();
    if (sample?.source === 'polymarket' && last?.initial === initial && sample !== initial) {
      for (const id of current) if (!last.ids.has(id)) next.add(id);
    }
    previous.current = sample ? { initial, ids: current } : undefined;
    setAdded(next);
  }, [sample, initial]);
  return added;
}

function Summary({ data, markets }: { data?: TradeActivity; markets: ListedMarket[] }) {
  const bought = data?.flows.reduce((sum, flow) => sum + flow.buyAmount, 0) ?? 0;
  const sold = data?.flows.reduce((sum, flow) => sum + flow.sellAmount, 0) ?? 0;
  const changes = markets.map(item => item.preview!.priceChange24h! * 100);
  return <dl className="activity-summary">
    {data ? <>
      <div><dt>样本成交</dt><dd>{data.trades.length} 笔</dd></div>
      <div><dt>主动买入</dt><dd data-direction="up">{amount(bought)}</dd></div>
      <div><dt>主动卖出</dt><dd data-direction="down">{amount(sold)}</dd></div>
      <div><dt>净主动买入</dt><dd data-direction={sign(bought - sold)}>{netLabel(Math.round((bought - sold) * 1e6) / 1e6)}</dd></div>
    </> : <>
      <div><dt>候选市场</dt><dd>{changes.length} 个</dd></div>
      <div><dt>24h 上涨</dt><dd data-direction="up">{changes.filter(n => n > 0).length} 个</dd></div>
      <div><dt>24h 下跌</dt><dd data-direction="down">{changes.filter(n => n < 0).length} 个</dd></div>
      <div><dt>最大绝对变化</dt><dd>{changes.length ? number.format(Math.max(...changes.map(Math.abs))) + ' 个百分点' : '—'}</dd></div>
    </>}
  </dl>;
}

function TradeCells({ trade }: { trade: MarketTrade }) {
  return <>
    <td data-label="方向" data-direction={trade.side === 'BUY' ? 'up' : 'down'}>{trade.side === 'BUY' ? '主动买入' : '主动卖出'}</td>
    <td data-label="成交价">{formatPercent(trade.price)}</td>
    <td data-label="份额">{number.format(trade.shares)}</td>
    <td data-label="成交额"><b>{amount(trade.amount)}</b></td>
    <td data-label="成交时间"><MarketTime value={trade.tradedAt} seconds /></td>
  </>;
}

function FlowCells({ flow }: { flow: MarketFlow }) {
  const percent = flow.buyAmount / (flow.buyAmount + flow.sellAmount);
  return <>
    <td data-label="成交笔数">{flow.count}</td>
    <td data-label="主动买入">{amount(flow.buyAmount)}</td>
    <td data-label="主动卖出">{amount(flow.sellAmount)}</td>
    <td data-label="净主动买入" data-direction={sign(flow.netBuy)}><b>{netLabel(flow.netBuy)}</b></td>
    <td data-label="买入占比">{formatPercent(percent)}
      <div className="activity-bar" aria-hidden="true"><i style={{ width: percent * 100 + '%' }} /></div>
    </td>
  </>;
}

function MoverCells({ market }: { market: ListedMarket }) {
  const change = market.preview!.priceChange24h!;
  return <>
    <td data-label="参考价">{formatPercent(market.preview?.outcomePrices?.[0]) ?? '—'}</td>
    <td data-label="24h 变化" data-direction={sign(change)}><b>{signed.format(change * 100)} 个百分点</b></td>
    <td data-label="24h 成交额">{amount(market.preview?.volume24h)}</td>
    <td data-label="流动性">{amount(market.preview?.liquidity)}</td>
    <td data-label="自选"><FavoriteButton compact market={market} /></td>
  </>;
}

const columns = {
  trades: ['方向', '成交价', '份额', '成交额', '成交时间'],
  flow: ['成交笔数', '主动买入', '主动卖出', '净主动买入', '买入占比'],
  movers: ['参考价', '24h 变化', '24h 成交额', '流动性', '自选'],
};
const labels = { trades: '大额交易', flow: '资金流向', movers: '异动排行榜' };

export function MarketActivityPage() {
  const initial = useLoaderData<typeof loadActivity>();
  const [params] = useSearchParams();
  if ('portfolioValue' in initial) return <WalletProfile key={initial.wallet + initial.asOf + initial.period} profile={initial} />;
  if ('signals' in initial) return <Consensus key={params.toString()} initial={initial} />;
  if ('leaders' in initial) return <Wallets initial={initial} />;
  if ('buckets' in initial) return <FlowHistoryPage key={params.toString()} initial={initial} />;
  return <ActivityTable initial={initial} />;
}

function ActivityTable({ initial }: { initial: TradeActivity | MarketMovers }) {
  const [params, setParams] = useSearchParams();
  const wallet = params.get('wallet');
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState('');
  const [expanded, setExpanded] = useState(false);
  const [tracking, setTracking] = useState('');
  const request = useRef<AbortController>(null);
  const follow = useRef<AbortController>(null);
  useEffect(() => {
    setExpanded(false);
    setLoading(false);
    setError('');
    setTracking('');
    setPageIndex(0);
    return () => { request.current?.abort(); follow.current?.abort(); };
  }, [initial]);
  const [paused, setPaused] = useState(false);
  const [pageIndex, setPageIndex] = useState(0);
  const tableHead = useRef<HTMLDivElement>(null);
  const favorites = useFavorites();
  const refresh = usePageRefresh(initial, (_, signal) => readActivity(params, signal),
    () => paused || expanded || loading ? null : 'markets' in initial ? 60_000 : 30_000);
  const { data } = refresh;
  const sample = 'trades' in data ? data : undefined;
  const added = useNewTrades(initial, expanded ? undefined : sample);
  async function earlier() {
    if (loading || !sample?.nextCursor) return;
    setLoading(true);
    setError('');
    request.current = new AbortController();
    const { signal } = request.current;
    try {
      const page = await readTrades(params, signal, sample.nextCursor);
      signal.throwIfAborted();
      const combined = appendTrades(sample, page);
      setExpanded(true);
      refresh.update(() => combined);
    } catch {
      if (!signal.aborted) setError('无法加载更早成交。请重试，或刷新后从最新成交开始。');
    } finally {
      if (!signal.aborted) setLoading(false);
    }
  }
  async function track(address: string) {
    follow.current = new AbortController();
    const { signal } = follow.current;
    setTracking('保存中…');
    try {
      await setWatch(address, '', signal);
      if (!signal.aborted) setTracking('已追踪');
    } catch {
      if (!signal.aborted) setTracking('保存失败，请重试');
    }
  }
  const markets = 'markets' in data ? data.markets : [];
  const tab = !sample ? 'movers' : params.get('tab') === 'flow' ? 'flow' : 'trades';
  const condition = params.get('conditionId');
  const mode = params.get('mode') ?? '';
  const saved = params.get('scope') === 'saved';
  const matches = (item: Row) => !saved || favorites.has(item.conditionId);
  let rows: Row[];
  if (tab === 'trades' && sample) {
    const trades = sample.trades.filter(matches);
    rows = mode === 'largest' ? trades.sort((a, b) => b.amount - a.amount) : trades;
  } else if (tab === 'flow' && sample) {
    const flows = sample.flows.filter(matches);
    rows = mode === 'buy' ? flows.filter(row => row.netBuy > 0) : mode === 'sell' ? flows.filter(row => row.netBuy < 0) : flows;
  } else {
    rows = markets.filter(row => matches(row) &&
      (mode === 'up' ? row.preview!.priceChange24h! > 0 : mode === 'down' ? row.preview!.priceChange24h! < 0 : true));
  }
  const last = Math.max(0, Math.ceil(rows.length / 30) - 1);
  const page = Math.min(pageIndex, last);
  const offset = page * 30;
  const visible = rows.slice(offset, offset + 30);
  function go(index: number) {
    setPageIndex(index);
    tableHead.current?.scrollIntoView({ block: 'start' });
  }
  const pager = last > 0 && <div className="activity-pager">
    <button className="text-link" disabled={!page} onClick={() => go(0)}>首页</button>
    <button className="text-link" disabled={!page} onClick={() => go(page - 1)}>上一页</button>
    <span>{page + 1} / {last + 1}</span>
    <button className="text-link" disabled={page === last} onClick={() => go(page + 1)}>下一页</button>
    <button className="text-link" disabled={page === last} onClick={() => go(last)}>末页</button>
  </div>;
  const titles = visible.map(row => ({ conditionId: row.conditionId, question: row.question, source: data.source,
    eventTitle: null, eventSlug: null }));
  const language = useTitles([...new Map(titles.map(item => [item.conditionId, item])).values()]);
  function change(key: string, value: string) {
    const next = new URLSearchParams(params);
    if (value) next.set(key, value);
    else next.delete(key);
    setPageIndex(0);
    setParams(next, { replace: true, preventScrollReset: true });
  }

  const options = tab === 'trades' ? [['', '最新成交'], ['largest', '成交额最高']] :
    tab === 'flow' ? [['', '净额绝对值'], ['buy', '净买入'], ['sell', '净卖出']] :
      [['', '绝对变化'], ['up', '涨幅榜'], ['down', '跌幅榜']];
  const demo = data.source === 'demo';
  return <div className="market-activity">
    <PageHeading title="Polymarket 市场监控" description="查看主动成交、各结果的净买入和 24 小时价格变化。">
      {demo ? <FixtureBadge /> : language.control}
      <button className="secondary-button" type="button" disabled={loading} aria-pressed={paused || expanded} onClick={async () => {
        if (expanded && !await refresh.retry()) return;
        setPaused(!(paused || expanded));
        setExpanded(false);
      }}>
        {paused || expanded ? <Play size={15} /> : <Pause size={15} />}{paused || expanded ? '恢复更新' : '暂停更新'}
      </button>
      <button className="secondary-button" type="button" disabled={refresh.paused || refresh.retrying || loading}
        onClick={async () => { if (await refresh.retry()) { setExpanded(false); setError(''); } }}>
        <RefreshCw size={15} aria-hidden="true" />刷新
      </button>
    </PageHeading>
    <ActivityTabs active={tab} />
    <RefreshNotice subject="市场监控" refresh={refresh} />
    <div className="activity-toolbar">
      {sample ? <TradeFilters minutes={sample.windowMinutes} minimum={sample.minimum} change={change} />
        : !demo && <select aria-label="排行分类" className="field-control" value={selectedTopic(params)}
        onChange={e => change('topic', e.target.value)}>
        {Object.entries(marketTopics).map(([id, name]) => <option key={id} value={id}>{name}</option>)}
      </select>}
      <select className="field-control" aria-label="榜单排序" value={mode} onChange={e => change('mode', e.target.value)}>
        {options.map(([id, name]) => <option key={id} value={id}>{name}</option>)}
      </select>
      <button type="button" className="secondary-button" aria-pressed={saved} onClick={() => change('scope', saved ? '' : 'saved')}>只看自选</button>
      {condition && sample && <button type="button" className="text-link" onClick={() => change('conditionId', '')}>退出单一市场</button>}
      <span>{expanded ? '历史快照 · 已暂停更新' : paused ? '已暂停' : sample ? '每 30 秒更新' : '每 60 秒更新'} · <MarketTime value={data.asOf} seconds /></span>
    </div>
    {condition && sample && <p className="activity-condition">当前合约 · <Link to={marketDetailPath(condition)}
      className="text-link">{titles[0] ? language.display(titles[0]).question : condition}</Link></p>}
    {wallet && sample && <div className="activity-toolbar activity-wallet">
      <code>{wallet}</code>
      <Link className="text-link" to={performancePath(wallet)}>持仓与盈亏</Link>
      {tracking === '已追踪' ? <Link className="text-link" to={activityPath + '?tab=wallets'}>已追踪 · 查看钱包</Link> :
        <button className="text-link" disabled={tracking === '保存中…'} onClick={() => track(wallet)}>{tracking || '追踪钱包'}</button>}
      <button className="text-link" onClick={() => change('wallet', '')}>退出单一钱包</button>
    </div>}
    {sample && <TradeAlerts key={[wallet, condition, sample.minimum].join(':')} wallet={wallet} conditionId={condition}
      minimum={sample.minimum} demo={demo} />}
    <Summary data={sample} markets={markets} />
    {sample && sample.trades.length > 0 && <div className="activity-coverage">
      <span>最近成交 <MarketTime value={sample.trades[0].tradedAt} seconds /></span>
      {sample.hasMore && <span>样本起点 <MarketTime value={sample.trades.at(-1)!.tradedAt} seconds /></span>}
      {added.size > 0 && <strong role="status">本轮新增 {added.size} 笔</strong>}
    </div>}
    <div className="activity-caption" ref={tableHead}>
      <h2>{labels[tab]} <small>{rows.length} {tab === 'trades' ? '笔' : '项'}</small></h2>
      <span>{sample ? '按主动方统计，成交额为价格 × 份额。净买入为买额减卖额，不代表市场净入金。' :
        '合并官方 24h 涨跌各前 50 名，按首个结果计算，排除无有效参考价的合约。'}</span>
    </div>
    {sample?.hasMore && <div className="activity-toolbar activity-limit">
      <button type="button" disabled={loading || !sample.nextCursor || refresh.retrying} className="secondary-button" onClick={earlier}>
        {loading ? '正在加载…' : '加载更早成交'}
      </button>
      {error || '窗口内还有更早成交。加载后暂停刷新，汇总按成交去重。'}
    </div>}
    {(saved || ['buy', 'sell', 'up', 'down'].includes(mode)) && <p className="market-panel-note">列表已筛选，上方汇总保留全部样本。</p>}
    {pager}
    {visible.length ? <div className="ui-table-frame activity-frame">
      <table className="ui-table activity-table" aria-label={labels[tab]}>
        <thead><tr><th>#</th><th>市场与结果</th>{columns[tab].map(name => <th key={name}>{name}</th>)}</tr></thead>
        <tbody>{visible.map((row, index) => {
          const outcome = 'outcome' in row ? row.outcome : row.outcomeLabels[0];
          const scoped = new URLSearchParams(params);
          scoped.set('conditionId', row.conditionId);
          if (tab === 'movers') {
            scoped.set('minimum', '0');
            scoped.delete('topic');
          }
          scoped.set('tab', tab === 'flow' ? 'trades' : 'flow');
          scoped.delete('mode');
          scoped.delete('scope');
          const history = new URLSearchParams(scoped);
          history.set('tab', 'history');
          if ('outcomeIndex' in row) history.set('outcome', String(row.outcomeIndex));
          return <tr key={'id' in row ? row.id : row.conditionId + outcome} data-new={'id' in row && added.has(row.id) || undefined}>
            <td>{offset + index + 1}</td>
            <td>
              <Link className="activity-title" state={{ activitySearch: '?' + params }} to={marketDetailPath(row.conditionId)}
                title={row.question}>{language.display(titles[index]).question}</Link>
              <div className="activity-meta">
                <span className="activity-rank">#{offset + index + 1}</span>
                <strong>{outcome}</strong>
                {'wallet' in row && row.wallet && <Link className="text-link" title={row.wallet}
                  to={walletPath(row.wallet)}>{shortWallet(row.wallet)}</Link>}
                {'id' in row && added.has(row.id) && <strong className="activity-new">新成交</strong>}
                <Link className="text-link" to={activityPath + '?' + scoped}>{tab === 'flow' ? '逐笔成交' : '资金流向'}</Link>
                {'netBuy' in row && <Link className="text-link" to={activityPath + '?' + history}>结果历史</Link>}
              </div>
              {'transactionHash' in row && row.transactionHash && <details className="activity-hash">
                <summary>交易哈希</summary><code>{row.transactionHash}</code>
              </details>}
            </td>
            {'tradedAt' in row ? <TradeCells trade={row} /> : 'netBuy' in row ? <FlowCells flow={row} /> : <MoverCells market={row} />}
          </tr>;
        })}</tbody>
      </table>
    </div> : <StatePanel layout="compact" title="暂无匹配记录"
      description={saved ? '当前样本没有匹配的自选市场。' : '试试更长的时间范围、较低的金额或其他分类。'} />}
    {pager}
  </div>;
}
