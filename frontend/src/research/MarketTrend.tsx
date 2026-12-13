import { useEffect, useId, useRef, useState } from 'react';
import type { KeyboardEvent, PointerEvent } from 'react';
import { ArrowUpRight, ChartSpline, X } from 'lucide-react';
import { Link } from 'react-router';
import { stockPath } from '../stocks/contract';
import { StatePanel } from '../shared/states';
import { readScreener } from './api';
import { periods } from './comparison';
import type { ScreenerRow } from './contract';
import { signed, sourceLabel } from './ui';
import './market-trend.css';

// Trends are optional. An old report may predate the archive of daily prices.
export function useReportTrends(reportId: string | null) {
  const [rows, setRows] = useState<ScreenerRow[]>();
  const [attempt, setAttempt] = useState(0);
  const [failed, setFailed] = useState(false);
  useEffect(() => {
    if (!reportId) return;
    const request = new AbortController();
    readScreener(reportId, { signal: request.signal }).then((result) => {
      if (request.signal.aborted) return;
      setRows(result.reportId === reportId ? result.rows.filter(row => row.closeHistory.length > 1) : []);
    }).catch(() => {
      if (!request.signal.aborted) setFailed(true);
    });
    return () => request.abort();
  }, [reportId, attempt]);
  return { rows, failed, retry: () => { setFailed(false); setAttempt(attempt + 1); } };
}

type Bars = ScreenerRow['closeHistory'];

function scale(bars: Bars) {
  const values = bars.map(bar => bar.close);
  const min = Math.min(...values);
  const max = Math.max(...values);
  // Keep tick labels round while leaving some room above and below the series.
  const spread = max - min || Math.abs(max) * 0.02 || 0.01;
  const magnitude = 10 ** Math.floor(Math.log10(spread / 4));
  const step = ([1, 1.5, 2, 2.5, 3, 4, 5, 6, 8].find(n => n * magnitude >= spread / 4) ?? 10) * magnitude;
  const top = Math.ceil((max + spread * .04) / step);
  const bottom = Math.floor((min - spread * .04) / step);
  const x = (index: number) => index * 100 / (bars.length - 1);
  const y = (value: number) => (top - value / step) * 100 / (top - bottom);
  const ticks = Array.from({ length: top - bottom + 1 }, (_, i) => (top - i) * step);
  return { x, y, ticks };
}

export function TrendLine({ bars, axes = scale(bars) }: { bars: Bars; axes?: ReturnType<typeof scale> }) {
  const id = useId();
  const { x, y } = axes;
  const points = bars.map(({ close }, i) => `${x(i)},${y(close)}`).join(' ');
  return <svg className="trend-line" viewBox="0 0 100 100" preserveAspectRatio="none" aria-hidden="true">
    <defs>
      <linearGradient id={id} x1="0" y1="0" x2="0" y2="1">
        <stop offset="0%" stopColor="currentColor" stopOpacity=".28" />
        <stop offset="100%" stopColor="currentColor" stopOpacity="0" />
      </linearGradient>
    </defs>
    <polygon points={`0,100 ${points} 100,100`} fill={`url(#${id})`} />
    <polyline points={points} fill="none" stroke="currentColor" strokeLinejoin="round" strokeLinecap="round" vectorEffect="non-scaling-stroke" />
  </svg>;
}

function PricePlot({ row, period }: { row: ScreenerRow; period: number }) {
  const [cursor, setCursor] = useState<number>();
  const [pinned, setPinned] = useState(false);
  const plot = useRef<HTMLDivElement>(null);
  const hint = useId();
  const bars = row.closeHistory.slice(-period - 1);
  const last = bars.length - 1;
  const axes = scale(bars);
  const { x, y, ticks } = axes;
  const selected = cursor ?? last;
  const { sessionDate, close } = bars[selected];
  const change = bars[0].close ? (close / bars[0].close - 1) * 100 : null;
  const dates = Array.from({ length: Math.min(6, bars.length) }, (_, i) => Math.round(last * i / Math.min(5, last)));
  const decimals = Math.max(2, Math.min(10, 1 - Math.floor(Math.log10(ticks[0] - ticks[1]))));
  const price = (n: number) => n.toLocaleString('zh-CN', { minimumFractionDigits: decimals, maximumFractionDigits: decimals });

  function indexAt(event: PointerEvent<HTMLDivElement>) {
    const { left, width } = event.currentTarget.getBoundingClientRect();
    return Math.min(last, Math.max(0, Math.round((event.clientX - left) / width * last)));
  }

  function clear() {
    setPinned(false);
    setCursor(undefined);
  }

  function step(event: KeyboardEvent<HTMLDivElement>) {
    switch (event.key) {
      case 'ArrowLeft': case 'ArrowDown': setCursor(Math.max(0, selected - 1)); break;
      case 'ArrowRight': case 'ArrowUp': setCursor(Math.min(last, selected + 1)); break;
      case 'Home': setCursor(0); break;
      case 'End': setCursor(last); break;
      case 'Enter': case ' ':
        if (!event.repeat) setPinned(!pinned);
        break;
      case 'Escape': clear(); break;
      default: return;
    }
    event.preventDefault();
  }

  return <>
    <div className="trend-readout">
      <span><strong>{price(close)}</strong> {row.currency}</span>
      <span className="research-delta" data-direction={change ? change > 0 ? 'up' : 'down' : undefined}>
        {signed(change)}
      </span>
      <span>较期初</span>
      {pinned ? <button type="button" className="trend-unpin" aria-label="取消固定，返回最新收盘价"
        onClick={() => { clear(); plot.current?.focus({ preventScroll: true }); }}>
        <time dateTime={sessionDate}>{sessionDate}</time><X size={14} aria-hidden="true" />
      </button> : <time dateTime={sessionDate}>{sessionDate}</time>}
    </div>
    <div className="trend-plot" ref={plot} tabIndex={0} role="slider" aria-label={`查看 ${row.symbol} 每日收盘价`}
      aria-valuemin={0} aria-valuemax={last} aria-valuenow={selected}
      aria-valuetext={`${sessionDate}，${price(close)} ${row.currency}，较期初 ${signed(change)}${pinned ? '，已固定' : ''}`}
      style={{ marginInlineEnd: `calc(${Math.max(...ticks.map(tick => price(tick).length))}ch + 20px)` }}
      aria-describedby={hint}
      onPointerMove={event => { if (!pinned || event.pointerType === 'touch') setCursor(indexAt(event)); }}
      onPointerDown={event => {
        if (event.button !== 0) return;
        const next = indexAt(event);
        if (pinned && cursor === next) return clear();
        setCursor(next);
        setPinned(true);
      }}
      onPointerLeave={event => { if (!pinned && event.pointerType === 'mouse') setCursor(undefined); }}
      onPointerCancel={clear} onKeyDown={step} onBlur={() => { if (!pinned) clear(); }}>
      {ticks.map((tick, index) => <div className="trend-rule" key={index} style={{ top: `${y(tick)}%` }} aria-hidden="true">
        {Math.abs(y(tick) - y(close)) >= 100 / 7 && <span>{price(tick)}</span>}
      </div>)}
      {dates.map(i => <time key={i} className="trend-date" aria-hidden="true" dateTime={bars[i].sessionDate}
        style={{ left: `${x(i)}%` }}>{bars[i].sessionDate.slice(5).replace('-', '/')}</time>)}
      <TrendLine bars={bars} axes={axes} />
      <div className="trend-level" aria-hidden="true" style={{ top: `${y(close)}%` }}>
        <span>{price(close)}</span>
      </div>
      <div className="trend-guide" data-active={cursor !== undefined || pinned} aria-hidden="true" style={{ left: `${x(selected)}%` }}>
        <span style={{ top: `${y(close)}%` }} />
      </div>
    </div>
    <span className="sr-only" id={hint}>方向键查看每日价格，回车固定或取消固定，Esc 返回最新收盘价。</span>
  </>;
}

export function MarketTrend({ rows, failed, retry }: ReturnType<typeof useReportTrends>) {
  const [instrument, setInstrument] = useState('XNAS:QQQ');
  const [period, setPeriod] = useState(60);
  const row = rows?.find(item => item.instrumentId === instrument) ?? rows?.[0];
  const headingId = useId();
  if (rows && !rows.length) return null;

  return <section className="research-panel market-trend" aria-labelledby={headingId}>
    <div className="research-panel-heading">
      <div className="trend-heading">
        <h2 id={headingId}><ChartSpline size={18} aria-hidden="true" />行情走势</h2>
        {row && <select className="field-control" aria-label="走势标的" value={row.instrumentId}
          onChange={event => setInstrument(event.target.value)}>
          {rows?.map(item => <option key={item.instrumentId} value={item.instrumentId}>{item.symbol}</option>)}
        </select>}
      </div>
      {row && <div className="trend-ranges" role="group" aria-label="走势区间">
        {periods.map(days => <button key={days} type="button" aria-pressed={period === days}
          onClick={() => setPeriod(days)}>{days}日</button>)}
      </div>}
    </div>
    {failed ? <StatePanel layout="compact" kind="error" title="暂时无法读取归档日线"
      actions={<button type="button" className="button-quiet" onClick={retry}>重新加载走势</button>} /> :
      row ? <>
        <PricePlot key={`${row.instrumentId}:${period}`} row={row} period={period} />
        <div className="trend-caption">
          <span>收盘价 · {row.closeHistory.length <= period && '仅有 '}{Math.min(period, row.closeHistory.length - 1)}
            {row.assetClass === 'crypto' ? ' 个完整 UTC 日' : ' 个交易日'}
            {row.source && <> · {sourceLabel[row.source] ?? row.source}</>}
            {row.status !== 'fresh' && <> · {sourceLabel[row.status]}</>}
          </span>
          <Link className="text-link" to={stockPath(row.instrumentId)}>查看日 K<ArrowUpRight size={14} aria-hidden="true" /></Link>
        </div>
      </> : <p className="research-muted" role="status">正在加载归档日线…</p>}
  </section>;
}
