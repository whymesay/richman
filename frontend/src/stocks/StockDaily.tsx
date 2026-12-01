import { useEffect, useEffectEvent, useRef, useState } from 'react';
import { CandlestickSeries, ColorType, CrosshairMode, HistogramSeries, LineSeries, createChart } from 'lightweight-charts';
import type { IChartApi, ISeriesApi, Time } from 'lightweight-charts';
import type { DailyBar, DailyIndicators, Overview } from './contract';
import { SourceNote, barTarget, formatChange, formatPrice, formatVolume, indicatorTarget, metricLabels } from './display';

type DaySelection = { date: string | undefined };

const palette = { rising: '#22644e', falling: '#a64152', sma20: '#2c6db8', sma50: '#aa6317', volume: '#648d7d' };
const priceFields = [['open', '开盘'], ['high', '最高'], ['low', '最低'], ['close', '收盘']] as const;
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

function CandlePlot({ bars, indicators, selectedBar, selection, onHover, showVolume }: {
  bars: DailyBar[];
  indicators: DailyIndicators[];
  selectedBar: DailyBar;
  selection: DaySelection;
  onHover: (date: string | null) => void;
  showVolume: boolean;
}) {
  const container = useRef<HTMLDivElement>(null);
  const plot = useRef<{ chart: IChartApi; candles: ISeriesApi<'Candlestick'>; clearHover: () => void } | null>(null);
  const restoreCrosshair = useEffectEvent((chart: IChartApi, candles: ISeriesApi<'Candlestick'>) => {
    chart.setCrosshairPosition(selectedBar.close, selectedBar.sessionDate, candles);
  });

  useEffect(() => {
    const element = container.current;
    if (!element) return;
    const chart = createChart(element, {
      autoSize: true,
      layout: { background: { type: ColorType.Solid, color: '#ffffff' }, textColor: '#4d5e54', attributionLogo: false },
      localization: { locale: 'zh-CN', priceFormatter: formatPrice },
      grid: { vertLines: { color: '#eff2ee' }, horzLines: { color: '#eff2ee' } },
      rightPriceScale: { borderColor: '#d9e3da' },
      timeScale: { borderColor: '#d9e3da' },
      crosshair: { mode: CrosshairMode.Normal },
      handleScale: { mouseWheel: false },
      handleScroll: { mouseWheel: false, vertTouchDrag: false },
    });
    const candles = chart.addSeries(CandlestickSeries, {
      upColor: '#ffffff', borderUpColor: palette.rising, wickUpColor: palette.rising,
      downColor: palette.falling, borderDownColor: palette.falling, wickDownColor: palette.falling,
      lastValueVisible: false, priceLineVisible: false,
    });
    candles.setData(bars.map(({ sessionDate: time, open, high, low, close }) => ({ time, open, high, low, close })));

    for (const metric of ['sma20', 'sma50'] as const) {
      const line = chart.addSeries(LineSeries, {
        color: palette[metric], lineWidth: 2, lastValueVisible: false, priceLineVisible: false,
      });
      line.setData(indicators.map((row) => row[metric] == null
        ? { time: row.sessionDate }
        : { time: row.sessionDate, value: row[metric] }));
    }

    if (showVolume) {
      const volumeSeries = chart.addSeries(HistogramSeries, {
        color: palette.volume, priceFormat: { type: 'volume' }, lastValueVisible: false, priceLineVisible: false,
      }, 1);
      volumeSeries.setData(bars.map(({ sessionDate: time, volume }) => volume == null ? { time } : { time, value: volume }));
      chart.panes()[0].setStretchFactor(3);
    }

    chart.timeScale().fitContent();
    let inspecting = false;
    function startHover() {
      inspecting = true;
    }
    function clearHover() {
      inspecting = false;
      onHover(null);
    }
    element.addEventListener('pointermove', startHover);
    element.addEventListener('pointerdown', startHover);
    element.addEventListener('pointerleave', clearHover);
    element.addEventListener('pointercancel', clearHover);
    chart.subscribeCrosshairMove(({ time, sourceEvent }) => {
      // 引用定位后的滚动也可能触发鼠标进入事件，保持被引用交易日可见。
      if (inspecting) onHover(sessionDate(time));
      else if (sourceEvent) restoreCrosshair(chart, candles);
    });
    plot.current = { chart, candles, clearHover };
    return () => {
      element.removeEventListener('pointermove', startHover);
      element.removeEventListener('pointerdown', startHover);
      element.removeEventListener('pointerleave', clearHover);
      element.removeEventListener('pointercancel', clearHover);
      plot.current = null;
      chart.remove();
    };
  }, [bars, indicators, onHover, showVolume]);

  useEffect(() => {
    if (!plot.current) return;
    const { chart, candles, clearHover } = plot.current;
    clearHover();
    const scale = chart.timeScale();
    const range = scale.getVisibleLogicalRange();
    const index = bars.indexOf(selectedBar);
    if (range && (index <= range.from || index >= range.to)) scale.fitContent();
    restoreCrosshair(chart, candles);
  }, [bars, indicators, selectedBar, selection, showVolume]);

  return <div ref={container} className={`stock-chart${showVolume ? ' stock-chart-volume' : ''}`} aria-hidden="true" />;
}

function PricesTable({ bars, indicators, quoteCurrency, volumeLabel, open, equity }: {
  bars: DailyBar[];
  indicators: Map<string, DailyIndicators>;
  quoteCurrency: string;
  volumeLabel: string;
  open: boolean;
  equity: boolean;
}) {
  return (
    <div id="stock-prices-table" className="stock-table-scroll" role="region" aria-label="日 K 与指标数据表" tabIndex={0} hidden={!open}>
      {open && (
        <table className="stock-table">
          <caption className="sr-only">各交易日的日 K 与指标，价格单位 {quoteCurrency}</caption>
          <thead><tr>
            <th scope="col">交易日</th>
            {priceFields.map(([field, label]) => <th key={field} scope="col">{label}</th>)}
            <th scope="col">{volumeLabel}</th><th scope="col">日涨跌幅</th><th scope="col">SMA20</th><th scope="col">SMA50</th>
            {equity && equityMetrics.map(([metric]) => <th key={metric} scope="col">{metricLabels[metric]}</th>)}
          </tr></thead>
          <tbody>{[...bars].reverse().map((bar) => {
            const row = indicators.get(bar.sessionDate);
            return (
              <tr key={bar.sessionDate}>
                <th scope="row"><time dateTime={bar.sessionDate}>{bar.sessionDate}</time></th>
                {priceFields.map(([field]) => <td key={field}>{formatPrice(bar[field])}</td>)}
                <td>{formatVolume(bar.volume)}</td><td>{formatChange(row?.dayChangePct)}</td>
                <td>{formatPrice(row?.sma20)}</td><td>{formatPrice(row?.sma50)}</td>
                {equity && equityMetrics.map(([metric, format]) => <td key={metric}>{format(row?.[metric])}</td>)}
              </tr>
            );
          })}</tbody>
        </table>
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
      <li><span className="legend-line" style={{ color: palette.sma50 }} aria-hidden="true" />SMA50</li>
      {showVolume && <li><span className="legend-candle legend-down" style={{ color: palette.volume }} aria-hidden="true" />{volumeLabel}</li>}
    </ul>
  );
}

export function StockDaily({ overview, quoteCurrency, selection, onSelectDate }: {
  overview: Overview;
  quoteCurrency: string;
  selection: DaySelection;
  onSelectDate: (date: string) => void;
}) {
  const { bars, indicators, instrument, marketMeta } = overview;
  const equity = instrument.assetClass !== 'crypto';
  const priceBasis = equity ? '拆股调整' : 'UTC 划日';
  const volumeLabel = instrument.base ? `成交量（${instrument.base}）` : '成交量（股）';
  const showVolume = equity && bars.some((bar) => bar.volume != null);
  const [hoverDate, setHoverDate] = useState<string | null>(null);
  const [tableOpen, setTableOpen] = useState(false);
  const selectedBar = bars.find((bar) => bar.sessionDate === selection.date) ?? bars.at(-1);
  const reading = bars.find((bar) => bar.sessionDate === hoverDate) ?? selectedBar;
  const indicatorsByDate = new Map(indicators.map((row) => [row.sessionDate, row]));
  const values = reading ? indicatorsByDate.get(reading.sessionDate) : undefined;

  return (
    <section className="panel stock-daily" aria-labelledby="stock-daily-title">
      <div className="stock-panel-heading">
        <h2 id="stock-daily-title">日 K 与指标</h2>
        {bars.length > 0 && <span className="stock-chart-unit">{bars.length} 个交易日 · {quoteCurrency} · {priceBasis}</span>}
      </div>
      <SourceNote meta={marketMeta} />
      {selectedBar && reading ? (
        <>
          <dl className="stock-metrics" aria-label={`${reading.sessionDate} 指标`}>
            <div><dt>收盘价</dt><dd>{formatPrice(reading.close)}</dd></div>
            <div id={indicatorTarget('dayChangePct')} tabIndex={-1}><dt>{metricLabels.dayChangePct}</dt><dd>{formatChange(values?.dayChangePct)}</dd></div>
            <div id={indicatorTarget('sma20')} tabIndex={-1}><dt>{metricLabels.sma20}</dt><dd>{formatPrice(values?.sma20)}</dd></div>
            <div id={indicatorTarget('sma50')} tabIndex={-1}><dt>{metricLabels.sma50}</dt><dd>{formatPrice(values?.sma50)}</dd></div>
            {equity && equityMetrics.map(([metric, format]) => (
              <div key={metric} id={indicatorTarget(metric)} tabIndex={-1}><dt>{metricLabels[metric]}</dt><dd>{format(values?.[metric])}</dd></div>
            ))}
          </dl>
          {equity && (reading.volume == null || values?.sma20 == null || values?.sma50 == null
            || equityMetrics.some(([metric]) => values?.[metric] == null)) && (
            <p className="stock-metric-note">— 表示上游数据缺失、连续交易日不足或量比基准为零。</p>
          )}
          <div className="stock-chart-controls">
            <label className="stock-field">
              <span>交易日</span>
              <select value={selectedBar.sessionDate} onChange={(event) => onSelectDate(event.currentTarget.value)}>
                {[...bars].reverse().map((bar) => <option key={bar.sessionDate} value={bar.sessionDate}>{bar.sessionDate}</option>)}
              </select>
            </label>
            <button className="secondary-button" type="button" aria-expanded={tableOpen} aria-controls="stock-prices-table" onClick={() => setTableOpen(!tableOpen)}>
              {tableOpen ? '收起数据表' : '查看数据表'}
            </button>
          </div>
          <ChartLegend showVolume={showVolume} volumeLabel={volumeLabel} />
          <CandlePlot bars={bars} indicators={indicators} selectedBar={selectedBar} selection={selection} onHover={setHoverDate} showVolume={showVolume} />
          <div className="stock-chart-attribution">Lightweight Charts™ 由 <a className="text-link" href="https://www.tradingview.com/" target="_blank" rel="noreferrer">TradingView</a> 提供</div>
          <section id={barTarget} className="stock-daily-reading" tabIndex={-1} aria-labelledby="stock-reading-title">
            <h3 id="stock-reading-title"><time dateTime={reading.sessionDate}>{reading.sessionDate}</time> 日 K</h3>
            <dl>
              {priceFields.map(([field, label]) => <div key={field}><dt>{label}</dt><dd>{formatPrice(reading[field])}</dd></div>)}
              <div><dt>{volumeLabel}</dt><dd>{formatVolume(reading.volume)}</dd></div>
            </dl>
          </section>
          <PricesTable bars={bars} indicators={indicatorsByDate} quoteCurrency={quoteCurrency} volumeLabel={volumeLabel} open={tableOpen} equity={equity} />
        </>
      ) : <p className="stock-empty">{marketMeta.status === 'unavailable' ? '日 K 与指标暂不可用。' : '暂无可展示的日 K。'}</p>}
    </section>
  );
}
