import { useQuoteDisplay } from '../shared/QuoteDisplay';
import { comparePair, comparisonUrl } from './boardNavigation';
import { DayChange } from './DayChange';
import { afterHoursChange, closingLabel, extendedLabels, extendedSources, quoteMovement, quoteSources } from './latestQuote';
import { memo, useEffect, useEffectEvent, useLayoutEffect, useMemo, useRef, useState } from 'react';
import type { MouseEvent, ReactNode } from 'react';
import { Link, useLocation, useOutletContext, useSearchParams } from 'react-router';
import { ArrowRight, ChartNoAxesCombined, ChevronLeft, ChevronRight, Maximize2, Minimize2, RotateCcw, Table2 } from 'lucide-react';
import { CandlestickSeries, ColorType, CrosshairMode, HistogramSeries, LineSeries, LineStyle, createChart, createSeriesMarkers } from 'lightweight-charts';
import type { AutoscaleInfo, IChartApi, IPriceLine, ISeriesApi, ISeriesMarkersPluginApi, Time } from 'lightweight-charts';
import { AssetIcon, instrumentNames } from '../shared/AssetIcon';
import { useMarketSession } from '../shared/SessionClock';
import { priceDigits } from '../shared/price';
import { useExpandedChart } from '../shared/useExpandedChart';
import { FixtureBadge, UtcTime } from '../shared/display';
import { StatePanel } from '../shared/states';
import { TableFrame } from '../shared/surfaces';
import type { LiveStatus } from '../shared/useLiveFeed';
import { SessionChart } from './SessionChart';
import { QuoteRetry } from './QuoteRetry';
import type { CheckQuote } from './useInstrumentQuote';
import { chartRanges } from './chartRange';
import type { ChartRange, DailyView } from './chartRange';
import { chartParam } from './contract';
import type { DailyBar, DailyIndicators, EquityDirection, Instrument, LatestQuote, SourceMeta, StockChart } from './contract';
import { SignalBadge } from './EquitySignal';
import { SourceNote, barTarget, formatChange, formatPrice, formatVolume, indicatorTarget, metricLabels } from './display';

const venues: Record<string, string> = { XNAS: 'Nasdaq', XNYS: 'NYSE', ARCX: 'NYSE Arca' };
const movingAverages = ['sma20', 'sma50'] as const;
type MovingAverage = typeof movingAverages[number];
const chartEdgePadding = 2;
const priceFields = [['open', '开盘'], ['high', '最高'], ['low', '最低'], ['close', '收盘']] as const;
const dailyMetrics = [['dayChangePct', formatChange], ['sma20', formatPrice], ['sma50', formatPrice]] as const;
const extraMetrics = [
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
  volumeSeries?: ISeriesApi<'Histogram'>;
  markedDate?: string;
  averages: Partial<Record<MovingAverage, ISeriesApi<'Line'>>>;
  markers: ISeriesMarkersPluginApi<Time>;
  latestStyle: { color: string; axisLabelTextColor: string };
  fittedRange?: ChartRange;
  latestLine?: IPriceLine;
};

// The chart draws to canvas. Reapply colors in place so theme changes keep the current zoom and pan.
function applyChartTheme(element: HTMLElement, plot: Plot, volume?: ISeriesApi<'Histogram'>) {
  const styles = getComputedStyle(element);
  const color = (token: string) => styles.getPropertyValue(`--${token}`).trim();
  const background = styles.backgroundColor;
  const rule = color('rule');
  const rising = color('chart-up');
  const falling = color('chart-down');
  const crosshair = { color: color('muted'), labelBackgroundColor: color('surface-soft'), style: LineStyle.Dashed };
  plot.chart.applyOptions({
    layout: {
      background: { type: ColorType.Solid, color: background },
      textColor: color('secondary'), fontFamily: color('mono-font'),
      panes: { separatorColor: rule, separatorHoverColor: color('control-border') },
    },
    grid: { horzLines: { color: color('border'), style: LineStyle.Dashed } },
    rightPriceScale: { borderColor: rule },
    timeScale: { borderColor: rule },
    crosshair: { vertLine: crosshair, horzLine: crosshair },
  });
  plot.candles.applyOptions({
    upColor: background, borderUpColor: rising, wickUpColor: rising,
    downColor: falling, borderDownColor: falling, wickDownColor: falling,
  });
  for (const metric of movingAverages) {
    plot.averages[metric]?.applyOptions({ color: color(`stock-${metric}`) });
  }
  volume?.applyOptions({ color: color('stock-volume') });
  plot.latestStyle = { color: color('accent-ink'), axisLabelTextColor: background };
  plot.latestLine?.applyOptions(plot.latestStyle);
  plot.markers.setMarkers(plot.markers.markers().map((marker) => ({ ...marker, color: plot.latestStyle.color })));
}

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

function CandlePlot({ bars, indicators, firstDate, lastDate, selectedDate, view, latestPrice, quoteCurrency, volumeLabel, reading, direction, citationReturn, onHover, onSelectDate }: {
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
  direction?: EquityDirection | null;
  citationReturn: CitationReturn;
  onHover: (date: string | null) => void;
  onSelectDate: (date: string) => void;
}) {
  const container = useRef<HTMLDivElement>(null);
  const plot = useRef<Plot | null>(null);
  const [hiddenAverages, setHiddenAverages] = useState<MovingAverage[]>([]);
  const showVolume = useMemo(() => bars.some(({ volume }) => volume != null), [bars]);
  const averages = useMemo(() => movingAverages.filter(metric =>
    bars.some(({ sessionDate }) => indicators.get(sessionDate)?.[metric] != null)), [bars, indicators]);
  // Scrolling a cited bar into view can move the chart underneath a stationary
  // pointer. Keep the cited date pinned until an explicit selection or return.
  const hover = useEffectEvent((date: string | null) => { if (!citationReturn) onHover(date); });
  const selectDate = useEffectEvent(onSelectDate);
  const isPreview = reading.sessionDate !== selectedDate;

  useEffect(() => {
    const element = container.current;
    if (!element) return;
    const chart = createChart(element, {
      autoSize: true,
      layout: { fontSize: 11, attributionLogo: true },
      localization: { locale: 'zh-CN', dateFormat: 'yyyy-MM-dd' },
      grid: { vertLines: { visible: false } },
      timeScale: { lockVisibleTimeRangeOnResize: true, rightOffset: chartEdgePadding },
      crosshair: { mode: CrosshairMode.Normal },
      handleScroll: { vertTouchDrag: false },
    });
    const candles = chart.addSeries(CandlestickSeries, {
      priceFormat: { type: 'custom', formatter: formatPrice },
      lastValueVisible: false, priceLineVisible: false,
    });

    const averageLines: Plot['averages'] = {};
    for (const metric of movingAverages) {
      const line = chart.addSeries(LineSeries, {
        lineWidth: 2, lineStyle: metric === 'sma50' ? LineStyle.Dashed : LineStyle.Solid,
        lastValueVisible: false, priceLineVisible: false, crosshairMarkerRadius: 3,
      });
      averageLines[metric] = line;
    }

    let volumeSeries: ISeriesApi<'Histogram'> | undefined;
    if (showVolume) {
      volumeSeries = chart.addSeries(HistogramSeries, {
        priceFormat: { type: 'volume' }, lastValueVisible: false, priceLineVisible: false,
      }, 1);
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
    const current = { chart, candles, markers, volumeSeries, averages: averageLines, latestStyle: { color: '', axisLabelTextColor: '' } };
    plot.current = current;
    const applyTheme = () => applyChartTheme(element, current, volumeSeries);
    applyTheme();
    const observer = new MutationObserver(applyTheme);
    observer.observe(document.documentElement, { attributeFilter: ['data-theme'] });
    return () => {
      observer.disconnect();
      plot.current = null;
      chart.remove();
    };
  }, [showVolume]);

  // Refresh the existing series in place. News and source timestamps update more often than daily bars.
  useEffect(() => {
    const current = plot.current;
    if (!current) return;
    const minMove = 10 ** -priceDigits(Math.min(...bars.map(bar => bar.low)));
    current.candles.applyOptions({ priceFormat: { type: 'custom', formatter: formatPrice, minMove } });
    current.candles.setData(bars.map(({ sessionDate: time, open, high, low, close }) => ({ time, open, high, low, close })));
    for (const metric of movingAverages) {
      current.averages[metric]?.setData(bars.map(({ sessionDate: time }) => {
        const value = indicators.get(time)?.[metric];
        return value == null ? { time } : { time, value };
      }));
    }
    current.volumeSeries?.setData(bars.map(({ sessionDate: time, volume }) => (
      volume == null ? { time } : { time, value: volume }
    )));
  }, [bars, indicators, showVolume]);

  useEffect(() => {
    for (const metric of movingAverages) {
      plot.current?.averages[metric]?.applyOptions({ visible: averages.includes(metric) && !hiddenAverages.includes(metric) });
    }
  }, [averages, hiddenAverages, showVolume]);

  useEffect(() => {
    const current = plot.current;
    if (!current) return;
    if (current.fittedRange === view.range && current.markedDate === selectedDate) return;
    current.markedDate = selectedDate;
    const { chart, markers } = current;
    markers.setMarkers([{ time: selectedDate, position: 'aboveBar', shape: 'circle', size: 0.5, color: current.latestStyle.color }]);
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
  }, [showVolume, firstDate, lastDate, selectedDate, view]);

  useEffect(() => {
    const current = plot.current;
    if (!current) return;
    // Price lines are normally ignored by autoscale. Include a new high or low only at the live edge.
    current.candles.applyOptions({
      autoscaleInfoProvider: latestPrice == null ? null : (original: () => AutoscaleInfo | null) => {
        const info = original();
        const visible = current.chart.timeScale().getVisibleLogicalRange();
        if (!info?.priceRange || (visible && visible.to < bars.length - 1)) return info;
        return { ...info, priceRange: {
          minValue: Math.min(info.priceRange.minValue, latestPrice),
          maxValue: Math.max(info.priceRange.maxValue, latestPrice),
        } };
      },
    });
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
  }, [showVolume, bars.length, latestPrice]);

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
          <button className="button-quiet stock-chart-reset" type="button" aria-label="重置视图" title="重置视图" onClick={() => {
            if (plot.current) fitRange(plot.current.chart, view.range, firstDate, lastDate);
          }}><RotateCcw size={15} aria-hidden="true" /> <span>重置视图</span></button>
        </div>
      </div>
      <section id={barTarget} className="stock-daily-reading" data-preview={isPreview} tabIndex={-1} aria-labelledby="stock-reading-title">
        <div className="stock-reading-header">
          <h4 id="stock-reading-title"><time dateTime={reading.sessionDate}>{reading.sessionDate}</time> 日 K</h4>
          {direction !== undefined && <span className="stock-reading-trend">
            当日趋势 <SignalBadge direction={direction} title={direction ? '仅按截至当日的最近 50 根拆股调整日线计算' : '当前连续日线不足 50 根'} />
          </span>}
          <span className="stock-reading-mode">
            {isPreview ? '预览 · 点击选定' : reading.sessionDate === lastDate ? '最新日线' : '已选交易日'}
          </span>
        </div>
        <dl>
          {priceFields.map(([field, label]) => <div key={field}><dt>{label}</dt><dd>{formatPrice(reading[field])}</dd></div>)}
          <div><dt>{volumeLabel}</dt><dd>{formatVolume(reading.volume)}</dd></div>
        </dl>
        {citationReturn?.targetId === barTarget && citationReturn.button}
      </section>
      <div ref={container} className={`stock-chart${showVolume ? ' stock-chart-volume' : ''}`} role="group" aria-label="日 K 交互图表"
        aria-description={latestPrice === undefined ? undefined : `最新价 ${formatPrice(latestPrice)} ${quoteCurrency}`} />
    </>
  );
}

type ColumnEdge = 'start' | 'end' | null;

const PricesTable = memo(function PricesTable({ bars, indicators, quoteCurrency, volumeLabel, open, selectedDate }: {
  bars: DailyBar[];
  indicators: Map<string, DailyIndicators>;
  quoteCurrency: string;
  volumeLabel: string;
  open: boolean;
  selectedDate: string;
}) {
  const viewportRef = useRef<HTMLDivElement>(null);
  const currentRowRef = useRef<HTMLTableRowElement>(null);
  const [edges, setClipping] = useState<ColumnEdge[]>([]);
  const columns = [
    ...priceFields.map(([field, label]) => ({ label, read: (bar: DailyBar) => formatPrice(bar[field]) })),
    { label: volumeLabel, read: (bar: DailyBar) => formatVolume(bar.volume) },
    ...[...dailyMetrics, ...extraMetrics].map(([metric, format]) => ({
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
  }, [open]);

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
  const venue = isCrypto || marketMeta.source === 'demo' ? marketVenue : listingVenue;

  return (
    <div className="stock-identity" data-asset={instrument.assetClass}>
      <AssetIcon symbol={instrument.symbol} size={44} />
      <div className="heading-line">
        <h2>{instrument.symbol}</h2>
        <span className="stock-name">{instrumentNames[instrument.symbol] ?? (instrument.name !== instrument.symbol ? instrument.name : '')}</span>
      </div>
      <p className="stock-identity-meta">
        {marketMeta.source === 'demo' && <FixtureBadge />}
        {venue && <span>{venue}</span>}
        <span>{quoteCurrency} · {isCrypto ? 'UTC 日线' : '美东时间'}</span>
      </p>
    </div>
  );
}

type CitationReturn = { targetId: string; button: ReactNode } | null;

const quoteStatuses: Record<LiveStatus, string> = {
  connecting: '正在连接实时行情', live: '实时行情已连接', reconnecting: '实时行情重连中', unavailable: '实时行情暂不可用',
};

export function StockQuote({ instrument, marketMeta, quoteCurrency, quote, delayed, liveStatus, polled, bars, closeMove, action, retry }: {
  instrument: Instrument;
  marketMeta: SourceMeta;
  quoteCurrency: string;
  quote: LatestQuote | null;
  delayed: boolean;
  liveStatus: LiveStatus | null;
  retry?: CheckQuote;
  polled: boolean;
  bars: DailyBar[];
  closeMove: number | null;
  action: ReactNode;
}) {
  const session = useMarketSession();
  const latest = bars.at(-1);
  const closed = instrument.assetClass !== 'crypto' && session && !session.isOpen;
  const baseline = {
    assetClass: instrument.assetClass ?? 'equity', source: marketMeta.source,
    close: latest?.close ?? null, sessionDate: latest?.sessionDate ?? null, priorClose: session?.lastClose,
  };
  const movement = !delayed && quote ? quoteMovement(quote, baseline) : null;
  const afterHours = !delayed && quote ? afterHoursChange(quote, baseline) : null;
  const change = quote ? movement?.pct ?? null : closeMove;
  const label = quote?.session ? `${extendedLabels[quote.session]}价` : quote
    ? closed ? closingLabel(quote.asOf, session.lastClose) : delayed ? '延迟报价' : '最新报价'
    : latest ? '收盘价' : '暂无报价';
  const status = quote?.session ? quote.kind === 'trade' && liveStatus && liveStatus !== 'live'
    ? quoteStatuses[liveStatus] : extendedSources[quote.kind ?? 'minute']
    : closed ? session.extended && liveStatus ? `暂无${extendedLabels[session.extended]}报价` : '美股休市'
    : delayed ? '等待更新' : polled ? '定时查询' : liveStatus && quoteStatuses[liveStatus];

  return (
    <section className="stock-quote" aria-label="行情概览">
      <StockIdentity instrument={instrument} marketMeta={marketMeta} quoteCurrency={quoteCurrency} />
      <div className={quote ? 'stock-latest-quote' : 'stock-closing-quote'}>
        <div className="stock-quote-line">
          <span className="stock-price-label" data-delayed={!!delayed}>{label}</span>
          <strong className="stock-price-reading">
            {formatPrice(quote?.price ?? latest?.close)} <span className="stock-quote-currency">{quoteCurrency}</span>
          </strong>
          {change !== null && <DayChange movement={movement} currency={quoteCurrency} symbol={instrument.symbol}
            archive={{ source: marketMeta.source, closeHistory: bars }} afterHours={afterHours}>
            <span className={`stock-latest-change ${change > 0 ? 'change-up' : change < 0 ? 'change-down' : ''}`}>
              <span className={quote?.session === 'afterhours' ? 'stock-change-unit' : 'sr-only'}>
                {quote ? '日涨跌幅' : '收盘日涨跌幅'}
              </span>{formatChange(change)}
            </span>
          </DayChange>}
        </div>
        {afterHours && <div className="stock-after-hours">
          <span>较当日收盘 {formatPrice(afterHours.close)} {quoteCurrency}</span>
          <strong className={afterHours.pct > 0 ? 'change-up' : afterHours.pct < 0 ? 'change-down' : ''}>
            {formatChange(afterHours.pct)}
          </strong>
        </div>}
        <div className="stock-latest-source">
          {quote ? <><span>{quoteSources[quote.source] ?? quote.source}</span><UtcTime value={quote.asOf} seconds /></>
            : latest && <time dateTime={latest.sessionDate}>{latest.sessionDate} 收盘</time>}
          {status && <span className="stock-quote-status" role="status"
            data-status={closed && !quote?.session ? 'closed' : delayed ? 'delayed' : polled ? 'polling' : liveStatus}>{status}</span>}
          {retry && <QuoteRetry key={instrument.id} symbol={instrument.symbol} retry={retry} />}
        </div>
      </div>
      {action}
    </section>
  );
}

export function StockDaily({ bars, chartBars, quote, indicators, instrument, marketMeta, quoteCurrency, view, selectedBar, reading, direction, citationReturn, retryAction, onSelectRange, onSelectDate, onHover }: {
  bars: DailyBar[];
  chartBars: DailyBar[];
  quote: LatestQuote | null;
  indicators: Map<string, DailyIndicators>;
  instrument: Instrument;
  marketMeta: SourceMeta;
  quoteCurrency: string;
  view: DailyView;
  selectedBar: DailyBar | undefined;
  reading: DailyBar | undefined;
  direction?: EquityDirection | null;
  citationReturn: CitationReturn;
  retryAction: ReactNode;
  onSelectRange: (range: ChartRange) => void;
  onSelectDate: (date: string) => void;
  onHover: (date: string | null) => void;
}) {
  const equity = instrument.assetClass !== 'crypto';
  const unavailable = marketMeta.status === 'unavailable';
  const volumeLabel = instrument.base ? `成交量（${instrument.base}）` : '成交量（股）';
  const [tableOpen, setTableOpen] = useState(false);
  const [query, setQuery] = useSearchParams();
  const { state } = useLocation();
  const chart = chartParam(query);
  const display = useQuoteDisplay();
  const live = marketMeta.source !== 'demo' && display;
  const sessionView = live && !!chart && !citationReturn;
  const catalog = useOutletContext<Instrument[]>();
  const pair = useMemo(() => comparePair(catalog, !equity, instrument), [catalog, equity, instrument]);
  const panel = useRef<HTMLElement>(null);
  const { expanded, toggle, onKeyDown } = useExpandedChart(panel);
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

  function changeChart(choice?: StockChart) {
    if (choice === chart) return;
    onHover(null);
    const next = new URLSearchParams(query);
    if (choice) next.set('chart', choice);
    else next.delete('chart');
    setQuery(next, { replace: true, preventScrollReset: true, state });
  }

  function selectDay(event: MouseEvent<HTMLButtonElement>, day: DailyBar, keepFocus: boolean) {
    if (!keepFocus && document.activeElement === event.currentTarget) dateControl.current?.focus({ preventScroll: true });
    onSelectDate(day.sessionDate);
  }

  return (
    <section ref={panel} onKeyDown={onKeyDown} className="stock-daily" aria-labelledby="stock-daily-title" data-expanded={expanded}>
      <div className="stock-chart-header">
        <div>
          <div className="stock-chart-mode">
            <h3 id="stock-daily-title">{sessionView ? '分时走势' : '日 K 与指标'}</h3>
            {live && <div className="segmented-control" role="group" aria-label="行情图表">
              <button type="button" className="segmented-option" aria-label="查看分时" aria-pressed={sessionView}
                onClick={() => changeChart(chart ?? 'intraday')} disabled={!!citationReturn}>分时</button>
              <button type="button" className="segmented-option" aria-label="查看日 K" aria-pressed={!sessionView}
                onClick={() => changeChart()}>日 K</button>
            </div>}
            {pair && <Link className="icon-control stock-pair" to={comparisonUrl(pair, sessionView ? chart : undefined)}
              title={`与 ${pair[1].symbol} 对比`} aria-label={`与 ${pair[1].symbol} 对比`}>
              <ChartNoAxesCombined size={17} aria-hidden />
            </Link>}
          </div>
          {!sessionView && first && latest && (
            <p className="stock-chart-range" role="status">
              <span className="stock-chart-dates">
                <time dateTime={first.sessionDate}>{first.sessionDate}</time>
                {first !== latest && <> 至 <time dateTime={latest.sessionDate}>{latest.sessionDate}</time></>}
              </span>{' '}
              <span className="stock-chart-unit">{bars.length} {equity ? '个交易日 · 拆股调整' : '个完整 UTC 日'}</span>
            </p>
          )}
        </div>
        {(first || sessionView) && (
          <div className="stock-chart-actions">
            {first && !sessionView && <div className="segmented-control stock-range-options" role="group" aria-label="图表范围">
              {chartRanges.map(({ value, label }) => (
                <button key={value} className="segmented-option" type="button"
                  aria-pressed={view.range === value} onClick={() => onSelectRange(value)}>{label}</button>
              ))}
            </div>}
            <button className="button-quiet stock-expand" type="button" aria-label="宽屏图表" aria-pressed={expanded}
              title={expanded ? '恢复双栏' : '展开为宽屏图表'} onClick={toggle}>
              {expanded ? <Minimize2 size={16} aria-hidden="true" /> : <Maximize2 size={16} aria-hidden="true" />}
            </button>
          </div>
        )}
      </div>
      {sessionView && <div className="stock-session">
        <SessionChart key={instrument.id} id={instrument.id} symbol={instrument.symbol} currency={quoteCurrency} trade={quote}
          preferred={chart === 'intraday' ? undefined : chart} onPhase={changeChart}
          regularClose={latest && { date: latest.sessionDate, close: latest.close, source: marketMeta.source }} />
      </div>}
      {first && latest && selectedBar && reading ? (
        <div hidden={sessionView}>
          <div className="stock-chart-frame">
            <CandlePlot
              bars={chartBars} indicators={indicators} firstDate={first.sessionDate} lastDate={latest.sessionDate}
              selectedDate={selectedBar.sessionDate} view={view} latestPrice={quote?.price}
              quoteCurrency={quoteCurrency} volumeLabel={volumeLabel} reading={reading} direction={direction} citationReturn={citationReturn}
              onHover={onHover} onSelectDate={onSelectDate}
            />
            <div className="stock-date-toolbar">
              <div className="stock-date-controls" role="group" aria-label="浏览交易日">
                <button className="secondary-button stock-step" type="button" aria-label="上一交易日" disabled={!olderDay}
                  title={olderDay?.sessionDate} onClick={(event) => olderDay && selectDay(event, olderDay, selectedIndex > 1)}>
                  <ChevronLeft size={18} aria-hidden="true" />
                </button>
                <label className="sr-only" htmlFor="stock-session-date">选定交易日</label>
                <select ref={dateControl} id="stock-session-date" className="field-control" value={selectedBar.sessionDate} onChange={(event) => onSelectDate(event.currentTarget.value)}>
                  {dateOptions}
                </select>
                <button className="secondary-button stock-step" type="button" aria-label="下一交易日" disabled={!newerDay}
                  title={newerDay?.sessionDate} onClick={(event) => newerDay && selectDay(event, newerDay, newerDay !== latest)}>
                  <ChevronRight size={18} aria-hidden="true" />
                </button>
                <span role="status" className="sr-only">已选交易日 {selectedBar.sessionDate}</span>
              </div>
              <div className="stock-date-actions">
                {selectedBar !== latest && <button className="secondary-button stock-date-latest" type="button"
                  onClick={(event) => selectDay(event, latest, false)}>返回最新日 <ArrowRight size={15} aria-hidden="true" /></button>}
                <button className="secondary-button" type="button" aria-expanded={tableOpen} aria-controls="stock-prices-table" onClick={() => setTableOpen((open) => !open)}>
                  <Table2 size={15} aria-hidden="true" />
                  {tableOpen ? '收起数据表' : '查看数据表'}
                </button>
              </div>
            </div>
          </div>
          <div className="stock-study">
            <h4><time dateTime={reading.sessionDate}>{reading.sessionDate}</time> 日线指标</h4>
            <dl className="stock-extra-metrics" aria-label={`${reading.sessionDate} 指标`}>
              {[...dailyMetrics, ...extraMetrics].map(([metric, format]) => (
                <div key={metric} id={indicatorTarget(metric)} tabIndex={-1}>
                  <dt>{(metric === 'sma20' || metric === 'sma50') &&
                    <span className={`legend-line legend-${metric}`} aria-hidden="true" />}{metricLabels[metric]}</dt>
                  <dd>{format(values?.[metric])}</dd>
                </div>
              ))}
            </dl>
            {citationReturn && citationReturn.targetId !== barTarget && citationReturn.button}
          </div>
          {(reading.volume == null || values?.sma20 == null || values?.sma50 == null
            || extraMetrics.some(([metric]) => values?.[metric] == null)) && (
            <p className="stock-metric-note">— 表示上游数据缺失、连续日线不足或量比基准为零。</p>
          )}
          <PricesTable bars={bars} indicators={indicators} quoteCurrency={quoteCurrency} volumeLabel={volumeLabel} open={tableOpen} selectedDate={selectedBar.sessionDate} />
        </div>
      ) : !sessionView && <StatePanel layout="compact" kind={unavailable ? 'error' : 'empty'}
        title={unavailable ? '日 K 与指标暂不可用' : '暂无可展示的日 K'} actions={unavailable ? retryAction : undefined} />}
      {!sessionView && <div className="stock-provenance"><strong>日线</strong><SourceNote meta={marketMeta} /></div>}
    </section>
  );
}
