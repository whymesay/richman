import { memo, Suspense, useEffect, useEffectEvent, useLayoutEffect, useMemo, useRef, useState } from 'react';
import type { MouseEvent, ReactNode } from 'react';
import { CandlestickSeries, ColorType, CrosshairMode, HistogramSeries, LineSeries, LineStyle, createChart, createSeriesMarkers } from 'lightweight-charts';
import type { IChartApi, IPriceLine, ISeriesApi, ISeriesMarkersPluginApi, Time } from 'lightweight-charts';
import { Await } from 'react-router';
import { FixtureBadge, UtcTime } from '../shared/display';
import { StatePanel } from '../shared/states';
import { TableFrame } from '../shared/surfaces';
import type { LiveStatus } from '../shared/useLiveFeed';
import { chartRanges } from './chartRange';
import type { ChartRange, DailyView } from './chartRange';
import type { DailyBar, DailyIndicators, Instrument, LatestQuote, SourceMeta } from './contract';
import { SourceNote, barTarget, formatChange, formatPrice, formatVolume, indicatorTarget, isDemoSource, metricLabels } from './display';

const venues: Record<string, string> = { XNAS: 'Nasdaq', XNYS: 'NYSE' };
const movingAverages = ['sma20', 'sma50'] as const;
type MovingAverage = typeof movingAverages[number];
const chartEdgePadding = 2;
const priceFields = [['open', '开盘'], ['high', '最高'], ['low', '最低'], ['close', '收盘']] as const;
const dailyMetrics = [['dayChangePct', formatChange], ['sma20', formatPrice], ['sma50', formatPrice]] as const;
const equityMetrics = [
  ['volumeAvg20', formatPrice],
  ['relativeVolume20', (value: number | null | undefined) => value == null ? '—' : `${formatPrice(value)}×`],
  ['rsi14', formatPrice],
  ['atr14', formatPrice],
] as const;

function sessionDate(time: Time | undefined) {
  if (typeof time === 'string') return time;
  if (typeof time === 'number') return new Date(time * 1000).toISOString().slice(0, 10);
  if (!time) return null;
  return [time.year, String(time.month).padStart(2, '0'), String(time.day).padStart(2, '0')].join('-');
}

type Plot = {
  chart: IChartApi;
  candles: ISeriesApi<'Candlestick'>;
  averages: Partial<Record<MovingAverage, ISeriesApi<'Line'>>>;
  markers: ISeriesMarkersPluginApi<Time>;
  selectionColor: string;
  latestStyle: { color: string; axisLabelTextColor: string };
  fittedRange?: ChartRange;
  latestLine?: IPriceLine;
};

function fitRange(chart: IChartApi, range: ChartRange, firstDate: string, lastDate: string) {
  const scale = chart.timeScale();
  for (const pane of chart.panes()) pane.priceScale('right').applyOptions({ autoScale: true });
  if (range === 'all') {
    scale.fitContent();
    return;
  }
  const first = scale.timeToIndex(firstDate);
  const last = scale.timeToIndex(lastDate);
  if (first !== null && last !== null) {
    scale.setVisibleLogicalRange({ from: first - chartEdgePadding, to: last + chartEdgePadding });
  }
}

function CandlePlot({ bars, indicators, firstDate, lastDate, selectedDate, view, latestPrice, quoteCurrency, volumeLabel, reading, onHover, onSelectDate }: {
  bars: DailyBar[];
  indicators: Map<string, DailyIndicators>;
  firstDate: string;
  lastDate: string;
  selectedDate: string;
  view: DailyView;
  latestPrice: number | undefined;
  quoteCurrency: string;
  volumeLabel: string;
  reading: DailyBar;
  onHover: (date: string | null) => void;
  onSelectDate: (date: string) => void;
}) {
  const container = useRef<HTMLDivElement>(null);
  const plot = useRef<Plot | null>(null);
  const [hiddenAverages, setHiddenAverages] = useState<MovingAverage[]>([]);
  const { showVolume, averages } = useMemo(() => ({
    showVolume: bars.some(({ volume }) => volume != null),
    averages: movingAverages.filter((metric) => bars.some(({ sessionDate }) => indicators.get(sessionDate)?.[metric] != null)),
  }), [bars, indicators]);
  const hover = useEffectEvent(onHover);
  const selectDate = useEffectEvent(onSelectDate);
  const isPreview = reading.sessionDate !== selectedDate;

  useEffect(() => {
    const element = container.current;
    if (!element) return;
    const styles = getComputedStyle(element);
    const color = (token: string) => styles.getPropertyValue(`--${token}`).trim();
    const background = styles.backgroundColor;
    const rule = color('rule');
    const rising = color('up');
    const falling = color('down');
    const crosshairLine = { color: color('muted'), labelBackgroundColor: color('surface-soft'), style: LineStyle.Dashed };
    const chart = createChart(element, {
      autoSize: true,
      layout: {
        background: { type: ColorType.Solid, color: background },
        textColor: color('secondary'), fontFamily: color('mono-font'), fontSize: 11,
        panes: { separatorColor: rule, separatorHoverColor: color('control-border') },
        attributionLogo: true,
      },
      localization: { locale: 'zh-CN', dateFormat: 'yyyy-MM-dd' },
      grid: { vertLines: { color: color('border'), style: LineStyle.Dotted }, horzLines: { color: color('border') } },
      rightPriceScale: { borderColor: rule },
      timeScale: { borderColor: rule, lockVisibleTimeRangeOnResize: true, rightOffset: chartEdgePadding },
      crosshair: { mode: CrosshairMode.Normal, vertLine: crosshairLine, horzLine: crosshairLine },
      handleScroll: { vertTouchDrag: false },
    });
    const candles = chart.addSeries(CandlestickSeries, {
      upColor: background, borderUpColor: rising, wickUpColor: rising,
      downColor: falling, borderDownColor: falling, wickDownColor: falling,
      priceFormat: { type: 'custom', formatter: formatPrice },
      lastValueVisible: false, priceLineVisible: false,
    });
    candles.setData(bars.map(({ sessionDate: time, open, high, low, close }) => ({ time, open, high, low, close })));

    const averageLines: Plot['averages'] = {};
    for (const metric of averages) {
      const line = chart.addSeries(LineSeries, {
        color: color(`stock-${metric}`), lineWidth: 2, lineStyle: metric === 'sma50' ? LineStyle.Dashed : LineStyle.Solid,
        lastValueVisible: false, priceLineVisible: false, crosshairMarkerRadius: 3,
      });
      line.setData(bars.map(({ sessionDate: time }) => {
        const value = indicators.get(time)?.[metric];
        return value == null ? { time } : { time, value };
      }));
      averageLines[metric] = line;
    }

    if (showVolume) {
      const volumeSeries = chart.addSeries(HistogramSeries, {
        color: color('stock-volume'), priceFormat: { type: 'volume' }, lastValueVisible: false, priceLineVisible: false,
      }, 1);
      const volumeUp = color('stock-volume-up');
      const volumeDown = color('stock-volume-down');
      volumeSeries.setData(bars.map(({ sessionDate: time, volume, open, close }) => (
        volume == null ? { time } : { time, value: volume, color: close < open ? volumeDown : volumeUp }
      )));
      chart.panes()[0].setStretchFactor(3);
    }

    const markers = createSeriesMarkers(candles, [], { autoScale: false });
    chart.subscribeCrosshairMove(({ time, point, sourceEvent }) => {
      if (sourceEvent || !point) hover(sessionDate(time));
    });
    chart.subscribeClick(({ time, seriesData }) => {
      const date = sessionDate(time);
      if (date && seriesData.has(candles)) selectDate(date);
    });
    plot.current = {
      chart, candles, markers, averages: averageLines, selectionColor: color('accent-ink'),
      latestStyle: { color: color('accent-ink'), axisLabelTextColor: background },
    };
    return () => {
      plot.current = null;
      chart.remove();
    };
  }, [bars, indicators, averages, showVolume]);

  useEffect(() => {
    for (const metric of averages) {
      plot.current?.averages[metric]?.applyOptions({ visible: !hiddenAverages.includes(metric) });
    }
  }, [averages, hiddenAverages]);

  useEffect(() => {
    const current = plot.current;
    if (!current) return;
    const { chart, markers } = current;
    markers.setMarkers([{ time: selectedDate, position: 'aboveBar', shape: 'circle', size: 0.5, color: current.selectionColor }]);
    if (current.fittedRange !== view.range) {
      current.fittedRange = view.range;
      fitRange(chart, view.range, firstDate, lastDate);
      return;
    }
    const scale = chart.timeScale();
    const range = scale.getVisibleLogicalRange();
    const index = scale.timeToIndex(selectedDate);
    if (range && index !== null && (index < range.from + 0.5 || index > range.to - 0.5)) {
      const halfSpan = (range.to - range.from) / 2;
      scale.setVisibleLogicalRange({ from: index - halfSpan, to: index + halfSpan });
    }
  }, [bars, indicators, firstDate, lastDate, selectedDate, view]);

  useEffect(() => {
    const current = plot.current;
    if (!current) return;
    if (latestPrice === undefined) {
      if (current.latestLine) current.candles.removePriceLine(current.latestLine);
      current.latestLine = undefined;
    } else if (current.latestLine) {
      current.latestLine.applyOptions({ price: latestPrice });
    } else {
      current.latestLine = current.candles.createPriceLine({
        ...current.latestStyle, price: latestPrice, lineStyle: LineStyle.Dashed, title: '最新价',
      });
    }
  }, [bars, indicators, latestPrice]);

  return (
    <>
      <div className="stock-chart-key">
        <ul className="stock-legend" aria-label="图例" role="list">
          <li><span className="legend-candle legend-up" aria-hidden="true" />收盘 ≥ 开盘</li>
          <li><span className="legend-candle legend-down" aria-hidden="true" />收盘 &lt; 开盘</li>
          {showVolume && <li><span className="legend-volume" aria-hidden="true" />{volumeLabel}</li>}
          <li className="stock-axis-unit">价格 · {quoteCurrency}</li>
        </ul>
        <div className="stock-chart-tools" role="group" aria-label="图表工具">
          {averages.map((metric) => (
            <button key={metric} className="stock-average-toggle" type="button" aria-pressed={!hiddenAverages.includes(metric)}
              onClick={() => setHiddenAverages((hidden) => hidden.includes(metric) ? hidden.filter((item) => item !== metric) : [...hidden, metric])}>
              <span className={`legend-line legend-${metric}`} aria-hidden="true" />
              {metricLabels[metric]}
            </button>
          ))}
          <button className="secondary-button stock-chart-reset" type="button" onClick={() => {
            if (plot.current) fitRange(plot.current.chart, view.range, firstDate, lastDate);
          }}><span aria-hidden="true">↺</span> 重置视图</button>
        </div>
      </div>
      <div className="stock-chart-viewport">
        <div ref={container} className={`stock-chart${showVolume ? ' stock-chart-volume' : ''}`} role="group" aria-label="日 K 交互图表" />
        <span key={view.range} className="stock-chart-scale-flash" aria-hidden="true" />
      </div>
      <section id={barTarget} className="stock-daily-reading" data-preview={isPreview} tabIndex={-1} aria-labelledby="stock-reading-title">
        <div className="stock-reading-header">
          <h4 id="stock-reading-title"><time dateTime={reading.sessionDate}>{reading.sessionDate}</time> 日 K</h4>
          <span className="stock-reading-mode">
            {isPreview ? '图表预览' : reading.sessionDate === lastDate ? '最新交易日' : '已选交易日'}
          </span>
        </div>
        <dl>
          {priceFields.map(([field, label]) => <div key={field}><dt>{label}</dt><dd>{formatPrice(reading[field])}</dd></div>)}
          <div><dt>{volumeLabel}</dt><dd>{formatVolume(reading.volume)}</dd></div>
        </dl>
      </section>
    </>
  );
}

type ColumnEdge = 'start' | 'end' | null;

const PricesTable = memo(function PricesTable({ bars, indicators, quoteCurrency, volumeLabel, open, equity, selectedDate }: {
  bars: DailyBar[];
  indicators: Map<string, DailyIndicators>;
  quoteCurrency: string;
  volumeLabel: string;
  open: boolean;
  equity: boolean;
  selectedDate: string;
}) {
  const viewportRef = useRef<HTMLDivElement>(null);
  const currentRowRef = useRef<HTMLTableRowElement>(null);
  const [edges, setClipping] = useState<ColumnEdge[]>([]);
  const columns = [
    ...priceFields.map(([field, label]) => ({ label, read: (bar: DailyBar) => formatPrice(bar[field]) })),
    { label: volumeLabel, read: (bar: DailyBar) => formatVolume(bar.volume) },
    ...[...dailyMetrics, ...(equity ? equityMetrics : [])].map(([metric, format]) => ({
      label: metricLabels[metric], read: (_bar: DailyBar, row: DailyIndicators | undefined) => format(row?.[metric]),
    })),
  ];
  const clippedLabels = columns.flatMap(({ label }, index) => edges[index] ? [label] : []);

  useLayoutEffect(() => {
    const viewport = viewportRef.current;
    const header = viewport?.querySelector('thead')?.rows[0];
    if (!viewport || !header) return;
    const [frozenDate, ...valueHeaders] = Array.from(header.cells);

    const measure = () => {
      const overflows = viewport.scrollWidth > viewport.clientWidth;
      let edges: ColumnEdge[] = [];
      if (overflows) {
        // 固定交易日列覆盖滚动内容，数值可读区域从它的右边缘开始。
        const start = frozenDate.getBoundingClientRect().right;
        const end = viewport.getBoundingClientRect().left + viewport.clientLeft + viewport.clientWidth;
        edges = valueHeaders.map((cell) => {
          const { left, right } = cell.getBoundingClientRect();
          if (right <= start || left >= end) return null;
          // 用去掉单元格内边距后的内容区判定裁切。
          const { paddingLeft, paddingRight } = getComputedStyle(cell);
          if (left + Number.parseFloat(paddingLeft) < start) return 'start';
          return right - Number.parseFloat(paddingRight) > end ? 'end' : null;
        });
      }
      setClipping((previous) => previous.length === edges.length
        && previous.every((edge, index) => edge === edges[index]) ? previous : edges);
    };

    measure();
    viewport.addEventListener('scroll', measure, { passive: true });
    const observer = new ResizeObserver(measure);
    observer.observe(viewport);
    Array.from(header.cells).forEach((cell) => observer.observe(cell));
    return () => {
      viewport.removeEventListener('scroll', measure);
      observer.disconnect();
    };
  }, [open, equity]);

  useLayoutEffect(() => {
    const viewport = viewportRef.current;
    const row = currentRowRef.current;
    const header = viewport?.querySelector('thead');
    if (!viewport || !row || !header) return;

    const top = viewport.getBoundingClientRect().top + viewport.clientTop;
    const visibleTop = top + header.getBoundingClientRect().height;
    const visibleBottom = top + viewport.clientHeight;
    const bounds = row.getBoundingClientRect();
    if (bounds.top < visibleTop) viewport.scrollTop += bounds.top - visibleTop;
    else if (bounds.bottom > visibleBottom) viewport.scrollTop += bounds.bottom - visibleBottom;
  }, [open, bars, selectedDate]);

  return (
    <div id="stock-prices-table" className="stock-table" hidden={!open}>
      {open && (
        <TableFrame label="日 K 与指标数据表" viewportRef={viewportRef}
          scrollHint={clippedLabels.length > 0 ? `${clippedLabels.join('、')} 列未完整显示。横向滚动查看完整数值。` : undefined}>
          <table className="ui-table stock-history-table" data-sticky="first">
            <caption className="sr-only">各交易日的日 K 与指标，价格单位 {quoteCurrency}</caption>
            <thead><tr>
              <th scope="col">交易日</th>
              {columns.map(({ label }, index) => (
                <th key={label} scope="col" data-clipped={edges[index] ?? undefined}><span className="stock-table-cell-value">{label}</span></th>
              ))}
            </tr></thead>
            <tbody>{[...bars].reverse().map((bar) => {
              const row = indicators.get(bar.sessionDate);
              const current = bar.sessionDate === selectedDate;
              return (
                <tr key={bar.sessionDate} ref={current ? currentRowRef : undefined} className={current ? 'stock-table-current' : undefined}>
                  <th scope="row"><time dateTime={bar.sessionDate} aria-current={current ? 'date' : undefined}>{bar.sessionDate}</time></th>
                  {columns.map(({ label, read }, index) => (
                    <td key={label} data-clipped={edges[index] ?? undefined}><span className="stock-table-cell-value">{read(bar, row)}</span></td>
                  ))}
                </tr>
              );
            })}</tbody>
          </table>
        </TableFrame>
      )}
    </div>
  );
});

function StockIdentity({ instrument, marketMeta, quoteCurrency }: {
  instrument: Instrument;
  marketMeta: SourceMeta;
  quoteCurrency: string;
}) {
  const isCrypto = instrument.assetClass === 'crypto';
  const marketVenue = marketMeta.venue === 'Synthetic' ? 'Synthetic（模拟）' : marketMeta.venue;
  const listingVenue = instrument.mic ? venues[instrument.mic] ?? instrument.mic : null;
  const venue = marketVenue ?? listingVenue;

  return (
    <div className="stock-identity">
      <span className="stock-avatar" data-asset={isCrypto ? 'crypto' : 'equity'} aria-hidden="true">{instrument.symbol.slice(0, 1)}</span>
      <div>
        <div className="heading-line">
          <h2>{instrument.symbol}</h2>
          {!isCrypto && instrument.name !== instrument.symbol && <span className="stock-name">{instrument.name}</span>}
          {isDemoSource(marketMeta) && <FixtureBadge />}
        </div>
        <p className="stock-identity-meta">
          {isCrypto ? <span>交易场所 {venue ?? '暂不可用'}</span> : venue && <span>{venue}</span>}{' '}
          <span>{isCrypto && '报价币种 '}{[quoteCurrency, instrument.timezone].filter(Boolean).join(' · ')}</span>
        </p>
      </div>
    </div>
  );
}

type CitationReturn = { targetId: string; button: ReactNode } | null;

const quoteSources: Record<string, string> = {
  yfinance: 'Yahoo Finance', alpaca_iex: 'Alpaca IEX', finnhub: 'Finnhub',
  coinbase: 'Coinbase Exchange', okx: 'OKX Spot', binance: 'Binance Spot',
};
const quoteStatuses: Record<LiveStatus, string> = {
  connecting: '正在连接实时行情', live: '实时行情已连接', reconnecting: '实时行情重连中', unavailable: '实时行情暂不可用',
};

function QuoteDetails({ quote, currency }: { quote: LatestQuote | null; currency: string }) {
  if (!quote) return null;
  const change = quote.dayChangePct;
  return (
    <div className="stock-latest-quote">
      <span>最新报价</span>
      <strong className="stock-price-reading">{formatPrice(quote.price)} <span className="stock-quote-currency">{currency}</span></strong>
      {change !== null && <span className={`stock-latest-change ${change > 0 ? 'change-up' : change < 0 ? 'change-down' : ''}`}>{formatChange(change)}</span>}
      <span className="stock-latest-source">{quoteSources[quote.source] ?? quote.source} · <UtcTime value={quote.asOf} /></span>
    </div>
  );
}

export function StockQuote({ instrument, marketMeta, quoteCurrency, latestQuote, liveQuote, liveStatus, reading, values, citationReturn, action }: {
  instrument: Instrument;
  marketMeta: SourceMeta;
  quoteCurrency: string;
  latestQuote: Promise<LatestQuote | null> | null;
  liveQuote: LatestQuote | null;
  liveStatus: LiveStatus | null;
  reading: DailyBar | undefined;
  values: DailyIndicators | undefined;
  citationReturn: CitationReturn;
  action: ReactNode;
}) {
  const change = values?.dayChangePct ?? 0;

  return (
    <section className="stock-quote" aria-label="行情概览">
      <div className="stock-hero">
        <StockIdentity instrument={instrument} marketMeta={marketMeta} quoteCurrency={quoteCurrency} />
        {action}
      </div>
      {reading && (
        <div className="stock-quote-metrics">
          <dl className="stock-metrics" aria-label={`${reading.sessionDate} 指标`}>
            <div className="stock-close">
              <dt>收盘价</dt>
              <dd className="stock-price-reading">{formatPrice(reading.close)} <span className="stock-quote-currency">{quoteCurrency}</span></dd>
            </div>
            <div id={indicatorTarget('dayChangePct')} tabIndex={-1}>
              <dt>{metricLabels.dayChangePct}</dt>
              <dd className={change > 0 ? 'change-up' : change < 0 ? 'change-down' : undefined}>{formatChange(values?.dayChangePct)}</dd>
            </div>
            <div id={indicatorTarget('sma20')} tabIndex={-1}><dt>{metricLabels.sma20}</dt><dd>{formatPrice(values?.sma20)}</dd></div>
            <div id={indicatorTarget('sma50')} tabIndex={-1}><dt>{metricLabels.sma50}</dt><dd>{formatPrice(values?.sma50)}</dd></div>
          </dl>
          {citationReturn && dailyMetrics.some(([metric]) => indicatorTarget(metric) === citationReturn.targetId) && citationReturn.button}
        </div>
      )}
      <div className="stock-snapshot">
        <div className="stock-quote-line">
          <Suspense fallback={<QuoteDetails quote={liveQuote} currency={quoteCurrency} />}>
            <Await resolve={latestQuote} errorElement={<QuoteDetails quote={liveQuote} currency={quoteCurrency} />}>
              {(initial: LatestQuote | null) => (
                <QuoteDetails quote={!liveQuote || (initial && Date.parse(initial.asOf) > Date.parse(liveQuote.asOf)) ? initial : liveQuote} currency={quoteCurrency} />
              )}
            </Await>
          </Suspense>
          {liveStatus && <p className="stock-quote-status" role="status" data-status={liveStatus}>{quoteStatuses[liveStatus]}</p>}
        </div>
        <div className="stock-provenance">
          <SourceNote meta={marketMeta} />
          {reading && <p className="stock-reading-date">读数日期 <time dateTime={reading.sessionDate}>{reading.sessionDate}</time></p>}
        </div>
      </div>
    </section>
  );
}

export function StockDaily({ bars, chartBars, liveQuote, indicators, instrument, marketMeta, quoteCurrency, view, selectedBar, reading, citationReturn, retryAction, onSelectRange, onSelectDate, onHover }: {
  bars: DailyBar[];
  chartBars: DailyBar[];
  liveQuote: LatestQuote | null;
  indicators: Map<string, DailyIndicators>;
  instrument: Instrument;
  marketMeta: SourceMeta;
  quoteCurrency: string;
  view: DailyView;
  selectedBar: DailyBar | undefined;
  reading: DailyBar | undefined;
  citationReturn: CitationReturn;
  retryAction: ReactNode;
  onSelectRange: (range: ChartRange) => void;
  onSelectDate: (date: string) => void;
  onHover: (date: string | null) => void;
}) {
  const equity = instrument.assetClass !== 'crypto';
  const unavailable = marketMeta.status === 'unavailable';
  const priceBasis = equity ? '拆股调整' : 'UTC 划日';
  const volumeLabel = instrument.base ? `成交量（${instrument.base}）` : '成交量（股）';
  const [tableOpen, setTableOpen] = useState(false);
  const dateControl = useRef<HTMLSelectElement>(null);
  const dateOptions = useMemo(() => [...bars].reverse().map(({ sessionDate }) => (
    <option key={sessionDate} value={sessionDate}>{sessionDate}</option>
  )), [bars]);
  const first = bars[0];
  const latest = bars.at(-1);
  const selectedIndex = bars.findIndex(({ sessionDate }) => sessionDate === selectedBar?.sessionDate);
  const olderDay = bars[selectedIndex - 1];
  const newerDay = bars[selectedIndex + 1];
  const values = reading ? indicators.get(reading.sessionDate) : undefined;

  function selectDay(event: MouseEvent<HTMLButtonElement>, day: DailyBar, keepFocus: boolean) {
    if (!keepFocus && document.activeElement === event.currentTarget) dateControl.current?.focus({ preventScroll: true });
    onSelectDate(day.sessionDate);
  }

  return (
    <section className="stock-daily" aria-labelledby="stock-daily-title">
      <div className="stock-chart-header">
        <div>
          <h3 id="stock-daily-title">日 K 与指标</h3>
          {first && latest && (
            <p className="stock-chart-range" role="status">
              <span className="stock-chart-dates">
                <time dateTime={first.sessionDate}>{first.sessionDate}</time>
                {first !== latest && <> 至 <time dateTime={latest.sessionDate}>{latest.sessionDate}</time></>}
              </span>{' '}
              <span className="stock-chart-unit">{bars.length} 个交易日 · {priceBasis}</span>
            </p>
          )}
        </div>
        {first && (
          <div className="segmented-control stock-range-options" data-range={view.range} role="group" aria-label="图表范围">
            {chartRanges.map(({ value, label }) => (
              <button key={value} className="segmented-option" type="button"
                aria-pressed={view.range === value} onClick={() => onSelectRange(value)}>{label}</button>
            ))}
          </div>
        )}
      </div>
      {first && latest && selectedBar && reading ? (
        <>
          <div className="stock-chart-frame">
            <CandlePlot
              bars={chartBars} indicators={indicators} firstDate={first.sessionDate} lastDate={latest.sessionDate}
              selectedDate={selectedBar.sessionDate} view={view} latestPrice={liveQuote?.price}
              quoteCurrency={quoteCurrency} volumeLabel={volumeLabel} reading={reading} onHover={onHover} onSelectDate={onSelectDate}
            />
            <div className="stock-date-toolbar">
              <div className="stock-date-controls" role="group" aria-label="浏览交易日">
                <button className="secondary-button stock-step" type="button" aria-label="上一交易日" disabled={!olderDay}
                  title={olderDay?.sessionDate} onClick={(event) => olderDay && selectDay(event, olderDay, selectedIndex > 1)}>
                  <span aria-hidden="true">‹</span>
                </button>
                <label className="sr-only" htmlFor="stock-session-date">选定交易日</label>
                <select ref={dateControl} id="stock-session-date" className="field-control" value={selectedBar.sessionDate} onChange={(event) => onSelectDate(event.currentTarget.value)}>
                  {dateOptions}
                </select>
                <button className="secondary-button stock-step" type="button" aria-label="下一交易日" disabled={!newerDay}
                  title={newerDay?.sessionDate} onClick={(event) => newerDay && selectDay(event, newerDay, newerDay !== latest)}>
                  <span aria-hidden="true">›</span>
                </button>
                <span role="status" className="sr-only">已选交易日 {selectedBar.sessionDate}</span>
              </div>
              <div className="stock-date-actions">
                {selectedBar !== latest && <button className="secondary-button stock-date-latest" type="button"
                  onClick={(event) => selectDay(event, latest, false)}>返回最新日 <span aria-hidden="true">→</span></button>}
                <button className="secondary-button" type="button" aria-expanded={tableOpen} aria-controls="stock-prices-table" onClick={() => setTableOpen((open) => !open)}>
                  {tableOpen ? '收起数据表' : '查看数据表'}
                </button>
              </div>
            </div>
          </div>
          {equity && (
            <dl className="stock-extra-metrics" aria-label={`${reading.sessionDate} 补充技术指标`}>
              {equityMetrics.map(([metric, format]) => (
                <div key={metric} id={indicatorTarget(metric)} tabIndex={-1}><dt>{metricLabels[metric]}</dt><dd>{format(values?.[metric])}</dd></div>
              ))}
            </dl>
          )}
          {citationReturn && (citationReturn.targetId === barTarget ||
            (equity && equityMetrics.some(([metric]) => indicatorTarget(metric) === citationReturn.targetId))) && citationReturn.button}
          {equity && (reading.volume == null || values?.sma20 == null || values?.sma50 == null
            || equityMetrics.some(([metric]) => values?.[metric] == null)) && (
            <p className="stock-metric-note">— 表示上游数据缺失、连续交易日不足或量比基准为零。</p>
          )}
          <PricesTable bars={bars} indicators={indicators} quoteCurrency={quoteCurrency} volumeLabel={volumeLabel} open={tableOpen} equity={equity} selectedDate={selectedBar.sessionDate} />
        </>
      ) : <StatePanel layout="compact" kind={unavailable ? 'error' : 'empty'}
        title={unavailable ? '日 K 与指标暂不可用' : '暂无可展示的日 K'} actions={unavailable ? retryAction : undefined} />}
    </section>
  );
}
