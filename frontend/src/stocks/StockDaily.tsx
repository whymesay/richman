import { Suspense, useEffect, useEffectEvent, useLayoutEffect, useRef, useState } from 'react';
import type { ReactNode } from 'react';
import { CandlestickSeries, ColorType, CrosshairMode, HistogramSeries, LineSeries, LineStyle, createChart } from 'lightweight-charts';
import type { IChartApi, ISeriesApi, Time } from 'lightweight-charts';
import { Await } from 'react-router';
import { FixtureBadge, UtcTime } from '../shared/display';
import { chartRanges } from './chartRange';
import type { ChartRange, DailyView } from './chartRange';
import type { DailyBar, DailyIndicators, Instrument, LatestQuote, SourceMeta } from './contract';
import { SourceNote, barTarget, formatChange, formatPrice, formatVolume, indicatorTarget, isDemoSource, metricLabels } from './display';

const venues: Record<string, string> = { XNAS: 'Nasdaq', XNYS: 'NYSE' };
const palette = { rising: '#278055', falling: '#8e2d28', sma20: '#2d6497', sma50: '#986623', volume: '#687b71' };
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

function CandlePlot({ bars, indicators, selectedBar, view, onHover, showVolume }: {
  bars: DailyBar[];
  indicators: Map<string, DailyIndicators>;
  selectedBar: DailyBar;
  view: DailyView;
  onHover: (date: string | null) => void;
  showVolume: boolean;
}) {
  const container = useRef<HTMLDivElement>(null);
  const plot = useRef<{ chart: IChartApi; clearHover: () => void } | null>(null);
  const restoreCrosshair = useEffectEvent((chart: IChartApi, candles: ISeriesApi<'Candlestick'>) => {
    const x = chart.timeScale().timeToCoordinate(selectedBar.sessionDate);
    if (x !== null && x >= 0 && x < chart.paneSize().width) {
      chart.setCrosshairPosition(selectedBar.close, selectedBar.sessionDate, candles);
    } else {
      chart.clearCrosshairPosition();
    }
  });

  useEffect(() => {
    const element = container.current;
    if (!element) return;
    const background = getComputedStyle(element).backgroundColor;
    const chart = createChart(element, {
      autoSize: true,
      layout: { background: { type: ColorType.Solid, color: background }, textColor: '#4e6056', attributionLogo: false },
      localization: { locale: 'zh-CN', dateFormat: 'yyyy-MM-dd' },
      grid: { vertLines: { visible: false }, horzLines: { color: '#e7e4d9' } },
      rightPriceScale: { borderColor: '#d6d3c5' },
      timeScale: { borderColor: '#d6d3c5', lockVisibleTimeRangeOnResize: true },
      crosshair: { mode: CrosshairMode.Normal },
      handleScale: { mouseWheel: false },
      handleScroll: { mouseWheel: false, vertTouchDrag: false },
    });
    const candles = chart.addSeries(CandlestickSeries, {
      upColor: background, borderUpColor: palette.rising, wickUpColor: palette.rising,
      downColor: palette.falling, borderDownColor: palette.falling, wickDownColor: palette.falling,
      priceFormat: { type: 'custom', formatter: formatPrice },
      lastValueVisible: false, priceLineVisible: false,
    });
    candles.setData(bars.map(({ sessionDate: time, open, high, low, close }) => ({ time, open, high, low, close })));

    for (const metric of ['sma20', 'sma50'] as const) {
      const line = chart.addSeries(LineSeries, {
        color: palette[metric], lineWidth: 2, lineStyle: metric === 'sma50' ? LineStyle.Dashed : LineStyle.Solid,
        lastValueVisible: false, priceLineVisible: false,
      });
      line.setData(bars.map(({ sessionDate: time }) => {
        const value = indicators.get(time)?.[metric];
        return value == null ? { time } : { time, value };
      }));
    }

    if (showVolume) {
      const volumeSeries = chart.addSeries(HistogramSeries, {
        color: palette.volume, priceFormat: { type: 'volume' }, lastValueVisible: false, priceLineVisible: false,
      }, 1);
      volumeSeries.setData(bars.map(({ sessionDate: time, volume }) => volume == null ? { time } : { time, value: volume }));
      chart.panes()[0].setStretchFactor(3);
    }

    const scale = chart.timeScale();
    // 给首尾蜡烛和十字线留出空间，窄屏显示全部日 K 时仍能定位。
    scale.setVisibleLogicalRange({ from: -chartEdgePadding, to: bars.length - 1 + chartEdgePadding });
    let inspecting = false;
    let frame = 0;
    function restoreSelection() {
      cancelAnimationFrame(frame);
      frame = requestAnimationFrame(() => {
        if (!inspecting) restoreCrosshair(chart, candles);
      });
    }
    function startHover() {
      inspecting = true;
    }
    function clearHover() {
      inspecting = false;
      onHover(null);
      restoreSelection();
    }
    element.addEventListener('pointermove', startHover);
    element.addEventListener('pointerdown', startHover);
    element.addEventListener('pointerleave', clearHover);
    element.addEventListener('pointercancel', clearHover);
    scale.subscribeVisibleLogicalRangeChange(restoreSelection);
    scale.subscribeSizeChange(restoreSelection);
    chart.subscribeCrosshairMove(({ time, sourceEvent }) => {
      if (!sourceEvent) return;
      // 引用定位后的滚动也可能触发鼠标进入事件，保持被引用交易日可见。
      if (inspecting) onHover(sessionDate(time));
      else restoreSelection();
    });
    plot.current = { chart, clearHover };
    return () => {
      cancelAnimationFrame(frame);
      element.removeEventListener('pointermove', startHover);
      element.removeEventListener('pointerdown', startHover);
      element.removeEventListener('pointerleave', clearHover);
      element.removeEventListener('pointercancel', clearHover);
      scale.unsubscribeVisibleLogicalRangeChange(restoreSelection);
      scale.unsubscribeSizeChange(restoreSelection);
      plot.current = null;
      chart.remove();
    };
  }, [bars, indicators, onHover, showVolume]);

  useEffect(() => {
    if (!plot.current) return;
    const { chart, clearHover } = plot.current;
    const scale = chart.timeScale();
    const range = scale.getVisibleLogicalRange();
    const x = scale.timeToCoordinate(selectedBar.sessionDate);
    if (range && x !== null && (x < 0 || x >= scale.width())) {
      const span = range.to - range.from;
      const index = bars.indexOf(selectedBar);
      const from = Math.max(-chartEdgePadding, Math.min(index - span / 2, bars.length - 1 + chartEdgePadding - span));
      scale.setVisibleLogicalRange({ from, to: from + span });
    }
    clearHover();
  }, [bars, indicators, selectedBar, view, showVolume]);

  return <div ref={container} className={`stock-chart${showVolume ? ' stock-chart-volume' : ''}`} aria-hidden="true" />;
}

type ColumnEdge = 'start' | 'end' | null;

function PricesTable({ bars, indicators, quoteCurrency, volumeLabel, open, equity, selectedDate }: {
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
  const [{ overflows, edges }, setClipping] = useState<{ overflows: boolean; edges: ColumnEdge[] }>({ overflows: false, edges: [] });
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
      setClipping((previous) => previous.overflows === overflows && previous.edges.length === edges.length
        && previous.edges.every((edge, index) => edge === edges[index]) ? previous : { overflows, edges });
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
      <p id="stock-table-hint" className="stock-table-hint" hidden={!overflows}>
        {clippedLabels.length > 0 ? `${clippedLabels.join('、')} 列未完整显示。横向滚动查看完整数值。` : '横向滚动查看其余列'}
      </p>
      {open && (
        <div ref={viewportRef} className="stock-table-scroll" role="region" aria-label="日 K 与指标数据表" aria-describedby={overflows ? 'stock-table-hint' : undefined} tabIndex={0}>
          <table>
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
        </div>
      )}
    </div>
  );
}

function ChartLegend({ showVolume, volumeLabel }: { showVolume: boolean; volumeLabel: string }) {
  return (
    <ul className="stock-legend" aria-label="图例" role="list">
      <li><span className="legend-candle legend-up" style={{ color: palette.rising }} aria-hidden="true" />收盘 ≥ 开盘</li>
      <li><span className="legend-candle legend-down" style={{ color: palette.falling }} aria-hidden="true" />收盘 &lt; 开盘</li>
      <li><span className="legend-line" style={{ color: palette.sma20 }} aria-hidden="true" />SMA20</li>
      <li><span className="legend-line legend-dashed" style={{ color: palette.sma50 }} aria-hidden="true" />SMA50</li>
      {showVolume && <li><span className="legend-volume" style={{ color: palette.volume }} aria-hidden="true" />{volumeLabel}</li>}
    </ul>
  );
}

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
      <div className="heading-line">
        <h2>{instrument.symbol}</h2>
        {!isCrypto && instrument.name !== instrument.symbol && <span className="stock-name">{instrument.name}</span>}
        {isDemoSource(marketMeta) && <FixtureBadge />}
      </div>
      {isCrypto
        ? <p>交易场所 {venue ?? '暂不可用'} · 报价币种 {quoteCurrency} · {instrument.timezone}</p>
        : <p>{[venue, quoteCurrency, instrument.timezone].filter(Boolean).join(' · ')}</p>}
    </div>
  );
}

type CitationReturn = { targetId: string; button: ReactNode } | null;

export function StockQuote({ instrument, marketMeta, quoteCurrency, latestQuote, reading, values, citationReturn, action }: {
  instrument: Instrument;
  marketMeta: SourceMeta;
  quoteCurrency: string;
  latestQuote: Promise<LatestQuote | null> | null;
  reading: DailyBar | undefined;
  values: DailyIndicators | undefined;
  citationReturn: CitationReturn;
  action: ReactNode;
}) {
  const change = values?.dayChangePct ?? 0;

  return (
    <>
      <div className="stock-hero">
        <StockIdentity instrument={instrument} marketMeta={marketMeta} quoteCurrency={quoteCurrency} />
        {reading && (
          <div className="stock-quote-metrics">
            <dl className="stock-metrics" aria-label={`${reading.sessionDate} 指标`}>
              <div className="stock-close">
                <dt>收盘价</dt><dd>{formatPrice(reading.close)} <span>{quoteCurrency}</span></dd>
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
        {action}
      </div>
      <div className="stock-snapshot">
        <Suspense fallback={null}>
          <Await resolve={latestQuote}>{(quote: LatestQuote | null) => quote && (
            <p className="stock-latest-quote">
              最新报价 <strong>{formatPrice(quote.price)} {quoteCurrency}</strong>
              {quote.dayChangePct !== null && <> <span className={quote.dayChangePct > 0 ? 'change-up' : quote.dayChangePct < 0 ? 'change-down' : undefined}>
                {formatChange(quote.dayChangePct)}</span></>}
              {' · '}{quote.source === 'finnhub' ? 'Finnhub' : quote.source}{' · '}<UtcTime value={quote.asOf} />
            </p>
          )}</Await>
        </Suspense>
        <SourceNote meta={marketMeta} />
        {reading && <p className="stock-reading-date">读数日期 <time dateTime={reading.sessionDate}>{reading.sessionDate}</time></p>}
      </div>
    </>
  );
}

export function StockDaily({ bars, indicators, instrument, marketMeta, quoteCurrency, view, selectedBar, reading, citationReturn, onSelectRange, onSelectDate, onHover }: {
  bars: DailyBar[];
  indicators: Map<string, DailyIndicators>;
  instrument: Instrument;
  marketMeta: SourceMeta;
  quoteCurrency: string;
  view: DailyView;
  selectedBar: DailyBar | undefined;
  reading: DailyBar | undefined;
  citationReturn: CitationReturn;
  onSelectRange: (range: ChartRange) => void;
  onSelectDate: (date: string) => void;
  onHover: (date: string | null) => void;
}) {
  const equity = instrument.assetClass !== 'crypto';
  const priceBasis = equity ? '拆股调整' : 'UTC 划日';
  const volumeLabel = instrument.base ? `成交量（${instrument.base}）` : '成交量（股）';
  const showVolume = equity && bars.some((bar) => bar.volume != null);
  const [tableOpen, setTableOpen] = useState(false);
  const first = bars[0];
  const latest = bars.at(-1);
  const values = reading ? indicators.get(reading.sessionDate) : undefined;

  return (
    <section className="stock-daily" aria-labelledby="stock-daily-title">
      <div className="stock-chart-header">
        <h3 id="stock-daily-title">日 K 与指标</h3>
        {first && (
          <div className="filters stock-range-options" role="group" aria-label="图表范围">
            {chartRanges.map(({ value, label }) => (
              <button key={value} type="button" aria-pressed={view.range === value} onClick={() => onSelectRange(value)}>{label}</button>
            ))}
          </div>
        )}
      </div>
      {first && latest && selectedBar && reading ? (
        <>
          <div className="stock-chart-controls">
            <p className="stock-chart-unit stock-chart-range" role="status">
              <time dateTime={first.sessionDate}>{first.sessionDate}</time>
              {first !== latest && <> 至 <time dateTime={latest.sessionDate}>{latest.sessionDate}</time></>}
              {' · '}{bars.length} 个交易日 · {priceBasis}
            </p>
            <div className="stock-date-controls">
              <label className="stock-field stock-date-field">
                <span>交易日</span>
                <select value={selectedBar.sessionDate} onChange={(event) => onSelectDate(event.currentTarget.value)}>
                  {[...bars].reverse().map((bar) => <option key={bar.sessionDate} value={bar.sessionDate}>{bar.sessionDate}</option>)}
                </select>
              </label>
              <button className="secondary-button" type="button" aria-expanded={tableOpen} aria-controls="stock-prices-table" onClick={() => setTableOpen((open) => !open)}>
                {tableOpen ? '收起数据表' : '查看数据表'}
              </button>
            </div>
          </div>
          <div className="stock-chart-frame">
            <div className="stock-chart-key">
              <ChartLegend showVolume={showVolume} volumeLabel={volumeLabel} />
              <span className="stock-axis-unit">价格（{quoteCurrency}）</span>
            </div>
            <CandlePlot bars={bars} indicators={indicators} selectedBar={selectedBar} view={view} onHover={onHover} showVolume={showVolume} />
            <div className="stock-chart-attribution">Lightweight Charts™ 由 <a className="text-link" href="https://www.tradingview.com/" target="_blank" rel="noreferrer">TradingView</a> 提供</div>
            <section id={barTarget} className="stock-daily-reading" tabIndex={-1} aria-labelledby="stock-reading-title">
              <h4 id="stock-reading-title"><time dateTime={reading.sessionDate}>{reading.sessionDate}</time> 日 K</h4>
              <dl>
                {priceFields.map(([field, label]) => <div key={field}><dt>{label}</dt><dd>{formatPrice(reading[field])}</dd></div>)}
                <div><dt>{volumeLabel}</dt><dd>{formatVolume(reading.volume)}</dd></div>
              </dl>
            </section>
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
      ) : <p className="stock-empty">{marketMeta.status === 'unavailable' ? '日 K 与指标暂不可用。' : '暂无可展示的日 K。'}</p>}
    </section>
  );
}
