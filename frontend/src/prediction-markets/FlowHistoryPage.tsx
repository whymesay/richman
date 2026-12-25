import { useEffect, useRef, useState } from 'react';
import { Link, useSearchParams } from 'react-router';
import { PageHeading } from '../shared/page-heading';
import { RefreshNotice, usePageRefresh } from '../shared/pageRefresh';
import { ActivityTabs } from './ActivityTabs';
import { readHistory, readTrades } from './api';
import { activityPath, marketDetailPath } from './contract';
import type { FlowHistory } from './contract';
import { FixtureBadge, MarketTime } from './display';
import { amount, netLabel, number, shortWallet, sign } from './tradeTools';

export function TradeFilters({ minutes, minimum, change }: {
  minutes: number; minimum: number; change: (key: string, value: string) => void;
}) {
  return <>
    <select aria-label="成交时间范围" className="field-control" value={minutes} onChange={e => change('minutes', e.target.value)}>
      {[5, 15, 60, 240, 1440, 10080, 43200].map(n => <option key={n} value={n}>近 {
        n < 60 ? n + ' 分钟' : n <= 1440 ? n / 60 + ' 小时' : n / 1440 + ' 天'}</option>)}
    </select>
    <select aria-label="单笔最低成交额" className="field-control" value={minimum} onChange={e => change('minimum', e.target.value)}>
      {[0, 100, 1000, 5000, 10000, 50000, 100000].map(n =>
        <option key={n} value={n}>{n ? '单笔 ≥ $' + number.format(n) : '不限金额'}</option>)}
    </select>
  </>;
}

export function FlowHistoryPage({ initial }: { initial: FlowHistory }) {
  const [params, setParams] = useSearchParams();
  const condition = params.get('conditionId');
  const wallet = params.get('wallet');
  const [cursor, setCursor] = useState<string | null>();
  const [automatic, setAutomatic] = useState(true);
  const [scanned, setScanned] = useState(0);
  const [loading, setLoading] = useState(false);
  const [message, setMessage] = useState('');
  const controller = useRef<AbortController>(null);
  const refresh = usePageRefresh(initial, async (_, signal) => {
    if (initial.source !== 'demo') await readTrades(params, signal);
    return readHistory(params, signal);
  }, () => loading ? null : 30_000);
  const { data } = refresh;
  const demo = data.source === 'demo';
  const { buckets } = data;
  const bought = buckets.reduce((a, b) => a + b.buyAmount, 0);
  const sold = buckets.reduce((a, b) => a + b.sellAmount, 0);
  const net = buckets.at(-1)?.cumulative ?? 0;
  function change(key: string, value: string) {
    const next = new URLSearchParams(params);
    if (value) next.set(key, value);
    else next.delete(key);
    if (!next.has('conditionId')) next.delete('outcome');
    setParams(next, { replace: true, preventScrollReset: true });
  }
  async function collect(pages: number, start?: string) {
    controller.current?.abort();
    controller.current = new AbortController();
    const { signal } = controller.current;
    setMessage('');
    setLoading(true);
    let next = start;
    try {
      for (let i = 0; i < pages; i++) {
        const page = await readTrades(params, signal, next);
        signal.throwIfAborted();
        if (next && next === page.nextCursor) throw new Error('invalid_trade_cursor');
        setScanned(n => start ? n + 1 : 1);
        setCursor(page.nextCursor);
        if (!page.nextCursor) break;
        next = page.nextCursor;
      }
    } catch (error) {
      if (signal.aborted) return;
      setAutomatic(false);
      if (error instanceof Response && error.status === 400) setCursor(undefined);
      setMessage('采集未完成，已保留本机记录。可重试或从最新成交重新采集。');
    } finally {
      if (!signal.aborted) {
        try {
          const history = await readHistory(params, signal);
          if (!signal.aborted) refresh.update(() => history);
        } catch {
          if (!signal.aborted) {
            setAutomatic(false);
            setMessage('历史记录暂不可用，请重试。');
          }
        } finally {
          if (!signal.aborted) setLoading(false);
        }
      }
    }
  }
  useEffect(() => {
    if (!demo) void collect(1);
    return () => controller.current?.abort();
    // Parent keys this view by its archive query.
  }, []);
  useEffect(() => {
    if (!automatic || loading || !cursor || demo) return;
    const timer = window.setInterval(() => {
      if (document.hidden) return;
      window.clearInterval(timer);
      void collect(1, cursor);
    }, 1500);
    return () => window.clearInterval(timer);
  }, [automatic, loading, cursor, demo]);
  const trades = new URLSearchParams(params);
  trades.set('tab', 'trades');
  trades.set('minutes', String(data.windowMinutes));
  trades.delete('outcome');
  return <div className="market-activity">
    <PageHeading title="历史资金流向" description="以 UTC 划分时段，比较主动买入、主动卖出与累计净买入。">
      {demo ? <FixtureBadge /> : <button className="secondary-button" disabled={loading} onClick={() => collect(1)}>采集最新成交</button>}
    </PageHeading>
    <ActivityTabs active="history" />
    <RefreshNotice subject="资金流向" refresh={refresh} />
    <div className="activity-toolbar">
      <TradeFilters minutes={data.windowMinutes} minimum={Number(params.get('minimum') ?? 1000)} change={change} />
      {condition && <>
        <Link className="text-link" to={marketDetailPath(condition)}>合约 {condition.slice(0, 10)}…</Link>
        <select aria-label="合约结果" className="field-control" value={params.get('outcome') ?? ''} onChange={e => change('outcome', e.target.value)}>
          <option value="">全部结果</option><option value="0">首个结果</option><option value="1">第二个结果</option>
        </select>
        <button className="text-link" onClick={() => change('conditionId', '')}>退出单一市场</button>
      </>}
      {wallet && <button className="text-link" onClick={() => change('wallet', '')}>{shortWallet(wallet)} ×</button>}
      <Link className="text-link" to={activityPath + '?' + trades}>逐笔成交</Link>
      <span>每格 {data.intervalMinutes < 60 ? data.intervalMinutes + ' 分钟' : data.intervalMinutes / 60 + ' 小时'}</span>
    </div>
    <dl className="activity-summary">
      <div><dt>已采集成交</dt><dd>{number.format(buckets.reduce((s, b) => s + b.count, 0))} 笔</dd></div>
      <div><dt>主动买入</dt><dd data-direction="up">{buckets.length ? amount(bought) : '—'}</dd></div>
      <div><dt>主动卖出</dt><dd data-direction="down">{buckets.length ? amount(sold) : '—'}</dd></div>
      <div><dt>累计净买入</dt><dd data-direction={sign(net)}>{buckets.length ? netLabel(net) : '—'}</dd></div>
    </dl>
    {buckets.length > 0 ? <HistoryPlot data={data} /> : <p className="market-panel-note">本机暂无匹配成交。</p>}
    <div className="activity-toolbar history-collect">
      {!demo && cursor && <>
        <button className="secondary-button" onClick={() => setAutomatic(!automatic)}>
          {automatic ? '暂停自动补采' : '继续自动补采'}
        </button>
        {!automatic && <button className="text-link" disabled={loading} onClick={() => collect(1, cursor)}>手动补采一页</button>}
      </>}
      {!demo && scanned > 0 && <small>{cursor === null ? '已回查至窗口起点或数据源末尾' :
        automatic ? '正在自动补采' : '自动补采已暂停'} · {scanned} 页</small>}
      {loading && <span role="status">正在采集成交…</span>}
      {message && <p className="activity-limit" role="status">{message}</p>}
      {data.firstTrade && <span>已记录 <MarketTime value={data.firstTrade} /> 至 <MarketTime value={data.lastTrade} /></span>}
    </div>
    <p className="market-panel-note">仅统计本机近 30 天浏览、补采和后台追踪记录的主动成交。空白时段无样本，不能据此判断成交为零。净买入为买额减卖额，不代表平台入金。</p>
  </div>;
}

function HistoryPlot({ data }: { data: FlowHistory }) {
  const [selected, setSelected] = useState('');
  const [cumulative, setCumulative] = useState(false);
  const { buckets, intervalMinutes } = data;
  const current = buckets.find(b => b.start === selected) ?? buckets.at(-1)!;
  const step = intervalMinutes * 60_000;
  const end = Math.floor(Date.parse(data.asOf) / step);
  const start = Math.floor((Date.parse(data.asOf) - data.windowMinutes * 60_000) / step);
  const lookup = new Map(buckets.map(b => [Date.parse(b.start) / step, b]));
  const max = Math.max(.000001, ...buckets.map(b => cumulative ? Math.abs(b.cumulative) : Math.max(b.buyAmount, b.sellAmount)));
  const label = (i: number) => new Date(i * step).toISOString().slice(5, 16).replace('T', ' ');
  return <section className="flow-chart" aria-label="历史资金流向图">
    <div className="activity-caption">
      <h2>{cumulative ? '累计净买入' : '分时买卖'} <small>USD</small></h2>
      <button className="text-link" onClick={() => setCumulative(!cumulative)}>{cumulative ? '查看分时买卖' : '查看累计净买入'}</button>
    </div>
    <div className="flow-readout" aria-live="polite">
      <MarketTime value={current.start} /><span>{current.count} 笔</span>
      <span data-direction="up">买 {amount(current.buyAmount)}</span><span data-direction="down">卖 {amount(current.sellAmount)}</span>
      <strong>净额 {netLabel(current.netBuy)}</strong><span>累计 {netLabel(current.cumulative)}</span>
    </div>
    <div className="flow-bars">
      {Array.from({ length: end - start + 1 }, (_, i) => {
        const b = lookup.get(start + i);
        if (!b) return <span key={i} />;
        const up = cumulative ? Math.max(0, b.cumulative) : b.buyAmount;
        const down = cumulative ? Math.max(0, -b.cumulative) : b.sellAmount;
        return <button key={i} aria-label={label(start + i) + ' 净买入 ' + netLabel(b.netBuy)}
          aria-pressed={b === current} onFocus={() => setSelected(b.start)} onMouseEnter={() => setSelected(b.start)}
          onClick={() => setSelected(b.start)}>
          {!!up && <i style={{ height: up / max * 46 + '%' }} />}
          {!!down && <em style={{ height: down / max * 46 + '%' }} />}
        </button>;
      })}
    </div>
    <div className="flow-axis"><span>{label(start)}</span><span>UTC</span><span>{label(end)}</span></div>
  </section>;
}
