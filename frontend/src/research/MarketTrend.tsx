import { formatPrice } from '../shared/price';
import { useCallback, useEffect, useId, useMemo, useState } from 'react';
import type { RefObject } from 'react';
import { ArrowUpRight, ChartCandlestick, ChartSpline, ChevronDown, Columns2, Maximize2, Minimize2 } from 'lucide-react';
import { Link, useLocation, useSearchParams } from 'react-router';
import { AssetIcon, instrumentNames } from '../shared/AssetIcon';
import { useMarketSession } from '../shared/SessionClock';
import { useExpandedChart } from '../shared/useExpandedChart';
import { StatePanel } from '../shared/states';
import { DayChange } from '../stocks/DayChange';
import { SessionChart } from '../stocks/SessionChart';
import { chartParam, stockPath } from '../stocks/contract';
import type { StockChart } from '../stocks/contract';
import { readScreener } from './api';
import { useArchivedCharts } from './useArchivedCharts';
import { comparisonPath, periods, sessionComparisonPath } from './comparison';
import type { MarketMark } from './boards/useWatchMarket';
import type { Period, ScreenerRow } from './contract';
import { SignalLink, signalFor } from '../stocks/EquitySignal';
import { DashboardQuote, isDailyMarket, useDashboardQuotes } from './DashboardQuote';
import { SeriesPlot } from './SeriesPlot';
import type { View } from './SeriesPlot';
import { signed, sourceLabel } from './ui';
import './market-trend.css';

// The card series and chart must always come from the displayed report.
export function useReportTrends(reportId: string | null) {
  const [series, setSeries] = useState<{ reportId: string; rows: ScreenerRow[] }>();
  const [attempt, setAttempt] = useState(0);
  const [failure, setFailure] = useState<string>();
  useEffect(() => {
    if (!reportId) return;
    const request = new AbortController();
    readScreener(reportId, { signal: AbortSignal.any([request.signal, AbortSignal.timeout(12_000)]) }).then(result => {
      if (request.signal.aborted) return;
      if (result.reportId !== reportId) return setFailure(reportId);
      setFailure(undefined);
      setSeries({ reportId, rows: result.rows.filter(row => row.closeHistory.length > 1) });
    }).catch(() => {
      if (!request.signal.aborted) setFailure(reportId);
    });
    return () => request.abort();
  }, [reportId, attempt]);
  return {
    rows: series?.reportId === reportId ? series.rows : undefined,
    failed: failure === reportId,
    retry: () => { setFailure(undefined); setAttempt(attempt + 1); },
  };
}

const defaultDays = { intraday: 5, premarket: 20, close: 60, weekly: 120 };

type Choice = Pick<ScreenerRow, 'instrumentId' | 'symbol' | 'name' | 'currency'>;

export function useMarketPeriod(focus: Period) {
  const session = useMarketSession();
  const [query, setQuery] = useSearchParams();
  const { state } = useLocation();
  const instrument = query.get('instrument');
  const type = query.get('chart');
  const intraday = chartParam(query);
  const days = periods.find(value => String(value) === query.get('days'));
  const view: View = type === 'candles' ? 'candles' : 'line';
  const phase = intraday && intraday !== 'intraday' ? intraday : focus === 'premarket' ? 'premarket'
    : focus === 'intraday' ? 'regular' : focus === 'close' ? 'afterhours' : session?.extended ?? 'regular';
  const postMarket = focus === 'close' && session?.extended === 'afterhours';
  const sessionView = !!intraday || (!days && type !== 'line' && type !== 'candles' &&
    (focus === 'intraday' || focus === 'premarket' || postMarket));

  // Replace just this view. Back from a detail or comparison restores the chart,
  // while changing a chart control doesn't create a chain of history entries.
  const change = useCallback((fields: Record<string, string>) => {
    const next = new URLSearchParams(query);
    for (const [key, value] of Object.entries(fields)) {
      if (value) next.set(key, value);
      else next.delete(key);
    }
    if (next.toString() !== query.toString()) setQuery(next, { state, replace: true, preventScrollReset: true, flushSync: true });
  }, [query, setQuery, state]);
  const select = useCallback((id: string) => change({ instrument: id }), [change]);
  const showSession = (chart: StockChart) => change({ chart });
  const showDaily = (chart: View, range = days) => change({ chart, days: range ? String(range) : '' });
  return { session, phase, sessionView, days: days ?? defaultDays[focus], view, instrument, select, showDaily, showSession };
}

export function MarketTrend({ reportId, marks, rows, failed, retry, chart, instrument, timing }: ReturnType<typeof useReportTrends> & {
  reportId: string | null; marks: MarketMark[]; chart: RefObject<HTMLElement | null>;
  instrument: string | undefined; timing: ReturnType<typeof useMarketPeriod>;
}) {
  const { session, phase, sessionView, days: requestedDays, view, select, showSession, showDaily } = timing;
  const { expanded, toggle, onKeyDown } = useExpandedChart(chart);
  const quotes = useDashboardQuotes();
  // A new ticker or a failed daily archive can still have a working intraday feed.
  const choices = new Map<string, Choice>(rows?.map(row => [row.instrumentId, row]));
  if (rows || failed || sessionView) {
    for (const mark of marks) {
      if (!isDailyMarket(mark) || choices.has(mark.id) || !quotes.has(mark.id)) continue;
      choices.set(mark.id, { instrumentId: mark.id, symbol: mark.name, name: 'watch' in mark ? mark.watch.name : mark.id, currency: mark.unit });
    }
  }
  const choice = choices.get(instrument ?? '') ?? choices.values().next().value;
  const row = rows?.find(item => item.instrumentId === choice?.instrumentId);
  const origin = (id?: string) => {
    const mark = marks.find(item => item.id === id);
    return mark && 'watch' in mark ? mark.watchReport : reportId;
  };
  const archiveId = origin(row?.instrumentId);
  const selectedRows = useMemo(() => row ? [row] : [], [row]);
  const archive = useArchivedCharts(archiveId, selectedRows);
  const complete = archive.charts?.[0].bars;
  const headingId = useId();
  const series = complete ?? row?.closeHistory ?? [];
  const period = (!archiveId || complete || archive.failed) && requestedDays >= series.length ? 251 : requestedDays;
  const bars = useMemo(() => series.slice(-period - 1), [series, period]);
  const reading = choice && quotes.get(choice.instrumentId);
  const mark = marks.find(item => item.id === choice?.instrumentId);
  const afterHours = !!reading && mark?.category === 'equity' && session?.extended === 'afterhours';
  const regularClose = reading?.afterHours ? { ...reading.afterHours, source: reading.source }
    : mark && { date: mark.date, close: mark.value, source: mark.source };
  const current = reading?.provider && reading.state !== 'stale' ? reading : null;
  const latest = bars.at(-1);
  const price = reading?.price ?? latest?.close;
  const move = reading ? reading.move : row?.return1Pct ?? null;
  if (rows && !choices.size) return null;
  const full = Boolean(complete);
  const intraday = (sessionView || !row) && !!reading;
  const peers = intraday ? [...choices.values()].filter(item => quotes.has(item.instrumentId))
    : rows?.filter(item => row && origin(item.instrumentId) === archiveId && (item.source === 'demo') === (row.source === 'demo')) ?? [];
  const compareWith = peers.filter(item => item.instrumentId !== choice?.instrumentId && item.currency === choice?.currency);
  const crypto = choice?.instrumentId.startsWith('CRYPTO:');
  const references = crypto ? ['CRYPTO:BTC-USD', 'CRYPTO:ETH-USD'] : ['ARCX:SPY', 'XNAS:QQQ'];
  const benchmark = [row?.benchmarkId, ...references].map(id => compareWith.find(item => item.instrumentId === id))
    .find(Boolean) ?? compareWith.find(item => item.instrumentId.startsWith('CRYPTO:') === crypto) ?? compareWith[0];
  const pair = choice && benchmark && [choice.instrumentId, benchmark.instrumentId];
  const compare = pair && (intraday ? sessionComparisonPath(pair, crypto ? 'intraday' : phase)
    : archiveId && comparisonPath(archiveId, pair, new URLSearchParams({ range: String(requestedDays) })));
  const daily = row && <>
    <SeriesPlot key={`${row.instrumentId}:${requestedDays}`}
      metric={{ kind: 'price', symbol: row.symbol, currency: row.currency,
        reference: current?.price ?? undefined, referenceLabel: current?.state === 'closed' ? current.label
          : current?.session ? `${current.label}价` : '最新价' }} bars={bars} view={full ? view : 'line'} />
    <div className="trend-caption">
      <span>{archiveId !== reportId || !reportId ? '自选日线' : '日线'} · {row.source && <>{sourceLabel[row.source] ?? row.source} · </>}
        {row.status !== 'fresh' && <span className="trend-stale">{sourceLabel[row.status]} · </span>}
        {series.length <= period && period !== 251 && '仅有 '}{bars.length - 1}
        {row.assetClass === 'crypto' ? ' 个完整 UTC 日' : ' 个交易日'}
        {latest && <> · 截至 <time dateTime={latest.sessionDate}>{latest.sessionDate}</time></>}
        {archive.failed && <button type="button" className="text-link" onClick={archive.retry}>重试完整日线</button>}
      </span>
      {signalFor(row) && (!mark || (mark.source === 'demo') === (row.source === 'demo')) &&
        <span className="trend-bias">20 日趋势 <SignalLink row={row} /></span>}
      <Link className="text-link" to={stockPath(row.instrumentId)}>查看日 K<ArrowUpRight size={14} aria-hidden="true" /></Link>
    </div>
  </>;
  const expandText = expanded ? '还原图表' : '展开图表';

  return <section ref={chart} className="research-panel market-trend" data-expanded={expanded} aria-labelledby={headingId}
    onKeyDown={onKeyDown}>
    <h2 className="sr-only" id={headingId}>行情走势</h2>
    {failed && !choice ? <StatePanel layout="compact" kind="error" title="暂时无法读取归档日线"
      actions={<button type="button" className="button-quiet" onClick={retry}>重新加载走势</button>} /> :
      choice ? <>
        <div className="trend-heading">
          <label className="ui-select-trigger trend-choice">
            <AssetIcon symbol={choice.symbol} size={32} />
            <strong>{choice.symbol}</strong><ChevronDown size={16} aria-hidden="true" />
            <select aria-label="走势标的" value={choice.instrumentId} onChange={event => select(event.target.value)}>
              {[...choices.values()].map(item => <option key={item.instrumentId} value={item.instrumentId}>
                {item.symbol} · {instrumentNames[item.symbol] ?? item.name}
              </option>)}
            </select>
          </label>
          <span className="trend-name">{instrumentNames[choice.symbol] ?? choice.name}</span>
          <div className="trend-controls">
            <div role="group" aria-label="图表类型" className="trend-types">
              <button type="button" className="icon-control" aria-label="折线图" title="折线图" aria-pressed={intraday || view === 'line' || !full}
                onClick={() => { if (!intraday) showDaily('line'); }}><ChartSpline size={17} aria-hidden="true" /></button>
              <button type="button" className="icon-control" aria-label="K 线图" title={full ? 'K 线图' : '需要完整日线'}
                aria-pressed={!intraday && view === 'candles' && full} disabled={!full}
                onClick={() => showDaily('candles')}><ChartCandlestick size={17} aria-hidden="true" /></button>
            </div>
            {compare && benchmark && <Link className="icon-control trend-compare" title={`与 ${benchmark.symbol} 对比${intraday ? '分时' : '日线'}`}
              aria-label={`对比 ${choice.symbol} 与 ${benchmark.symbol}`} to={compare}>
              <Columns2 size={17} aria-hidden="true" />
            </Link>}
            <button type="button" className="icon-control" title={expandText} aria-label={expandText}
              aria-pressed={expanded} onClick={toggle}>
              {expanded ? <Minimize2 size={16} aria-hidden="true" /> : <Maximize2 size={16} aria-hidden="true" />}
            </button>
          </div>
        </div>
        {timing.instrument && rows && timing.instrument !== choice.instrumentId && <div className="session-message" role="status">
          <span>当前列表无所选标的，暂时显示 {choice.symbol}。</span>
          <button type="button" className="text-link" onClick={() => select('')}>清除选择</button>
        </div>}
        <div className="trend-headline">
          <strong>{price != null && choice.currency === 'USD' && '$'}{formatPrice(price)}{choice.currency !== 'USD' && ` ${choice.currency}`}</strong>
          {move != null && <DayChange key={choice.instrumentId} movement={reading?.movement} currency={choice.currency}
            symbol={choice.symbol} archive={row} afterHours={reading?.afterHours}>
            <span className="research-delta" data-direction={move ? move > 0 ? 'up' : 'down' : undefined}>
              {signed(move)} <small>日涨跌</small>
            </span>
          </DayChange>}
          {reading ? !afterHours && <DashboardQuote reading={reading} /> : latest && <time dateTime={latest.sessionDate}>{latest.sessionDate} 收盘</time>}
        </div>
        {afterHours && <div className="trend-post">
          {reading.afterHours ? <span className="trend-after-hours">
            较<span>当日</span>收盘 {formatPrice(reading.afterHours.close)}<span> {choice.currency}</span>　{signed(reading.afterHours.pct)}
          </span> : reading.session === 'afterhours' && <span>等待同源收盘价</span>}
          <DashboardQuote reading={reading} />
        </div>}
        <div className="trend-ranges" role="group" aria-label="走势区间">
          {reading && <button type="button" aria-pressed={intraday}
            onClick={() => { if (!intraday) showSession('intraday'); }}>分时</button>}
          {row && periods.map(days => <button key={days} type="button" aria-pressed={!intraday && period === days}
            disabled={days !== 251 && days >= series.length && (!archiveId || full || archive.failed)}
            onClick={() => showDaily(view, days)}>{days === 251 ? '全部' : `${days}日`}</button>)}
        </div>
        {!row && (rows || failed) && <div className="session-message" role="status">
          <span>{failed ? '归档日线加载失败' : '暂无完整日线'}，当前显示分时行情。</span>
          {failed && <button type="button" className="text-link" onClick={retry}>重新加载走势</button>}
        </div>}
        {intraday ? <SessionChart key={choice.instrumentId} id={choice.instrumentId} symbol={choice.symbol} currency={choice.currency} showDetail
          regularClose={regularClose}
          trade={current?.source && current.time && current.price != null ? {
            source: current.source, asOf: current.time, price: current.price, session: current.session,
            kind: current.kind, regularClose: current.regularClose,
          } : null}
          preferred={phase} onPhase={showSession}>{daily}</SessionChart> : daily}
      </> : <p className="research-muted" role="status">正在加载归档日线…</p>}
  </section>;
}
