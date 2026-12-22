import { useId, useState } from 'react';
import { X } from 'lucide-react';
import { formatPrice } from '../shared/price';
import { intervalGaps, LineSegments } from '../shared/TrendLine';
import { ReversalNote } from '../stocks/SessionInspection';
import type { Reversal } from '../stocks/sessionWindow';
import type { Comparison } from './comparison';
import { signed } from './ui';
import { usePlotCursor } from './usePlotCursor';

function chartScale(series: Comparison['series']) {
  const values = series.flatMap((line) => line.changes);
  const low = Math.min(...values);
  const high = Math.max(...values);
  const interval = (high - low || 2) / 5;
  const magnitude = 10 ** Math.floor(Math.log10(interval));
  const step = ([1, 2, 2.5, 5].find((factor) => factor * magnitude >= interval) ?? 10) * magnitude;
  const first = high === low ? -2 : Math.floor(low / step);
  const last = high === low ? 2 : Math.ceil(high / step);
  const y = (value: number) => (last - value / step) / (last - first) * 100;
  const ticks = Array.from({ length: last - first + 1 }, (_, i) => Number(((first + i) * step).toPrecision(4)));
  return { y, ticks };
}

export function ReturnPlot({ dates, series, interval, reversals = [] }: Comparison & {
  interval?: number; reversals?: (Reversal & { line: number })[];
}) {
  const hint = useId();
  const last = dates.length - 1;
  const [highlight, setHighlight] = useState<number>();
  const { ticks, y } = chartScale(series);
  const times = interval ? dates.map(Date.parse) : [];
  const range = interval ? times.map(time => time - times[0]) : dates.map((_, i) => i);
  const x = (i: number) => 100 * range[i] / range[last];
  const time = (i: number) => interval ? dates[i].slice(11, 16) + ' UTC' : dates[i];
  const { selected: cursor, pinned, reset, locate, controls } = usePlotCursor(dates, percent => {
    const target = percent / 100 * range[last];
    return range.reduce((nearest, value, i) =>
      Math.abs(value - target) < Math.abs(range[nearest] - target) ? i : nearest, 0);
  });
  const valueText = [time(cursor), ...series.map(({ row, changes }) => `${row.symbol} ${signed(changes[cursor])}`)].join('，');
  const dateTicks = [0];
  for (let i = 1; i < last; i++) {
    if (x(i) - x(dateTicks.at(-1)!) >= 18 && x(i) <= 82) dateTicks.push(i);
  }
  dateTicks.push(last);
  // All lines share the same time scale. A dashed bridge marks absent observations.
  const gaps = interval ? intervalGaps(times, interval) : [];

  return <>
    <div className="comparison-readout">
      <div className="comparison-date">
        {pinned ? <button type="button" className="comparison-unpin" aria-label="取消固定，返回区间末点" onClick={reset}>
          已固定<X size={13} aria-hidden="true" /></button>
          : <span>{interval ? cursor === last ? '区间末点' : '查看时刻' : cursor === last ? '区间末日' : '查看日期'}</span>}
        <time dateTime={dates[cursor]}>{time(cursor)}</time>
      </div>
      {series.map(({ row, changes, prices }, i) => <button className="comparison-legend" type="button" key={row.instrumentId}
        data-line={i} aria-pressed={highlight === i} aria-label={`突出显示 ${row.symbol}`}
        onClick={() => setHighlight(highlight === i ? undefined : i)}>
        <strong><span className="comparison-key" aria-hidden="true" />{row.symbol}</strong>
        <b className="research-delta" data-direction={changes[cursor] > 0 ? 'up' : changes[cursor] < 0 ? 'down' : undefined}>
          {signed(changes[cursor])}
        </b>
        <span>{formatPrice(prices[cursor])} {row.currency}</span>
      </button>)}
    </div>
    <span className="sr-only" id={hint}>方向键查看读数，回车固定或取消固定，Esc 返回区间末点。涨跌幅相对共同起点计算。</span>
    <div {...controls} className="comparison-plot" tabIndex={0} role="slider" aria-label={interval ? '查看共同分时点的涨跌幅' : '查看共同日期的涨跌幅'}
      aria-valuemin={0} aria-valuemax={last} aria-valuenow={cursor} aria-valuetext={valueText + (pinned ? '，已固定' : '')}
      aria-describedby={hint}>
      {ticks.map((tick) => <div key={tick} aria-hidden="true" className="comparison-grid" data-zero={tick === 0}
        style={{ top: `${y(tick)}%` }}><span>{tick > 0 ? '+' : ''}{tick}%</span></div>)}
      {dateTicks.map((index) => <time key={index} className="comparison-tick" aria-hidden="true"
        data-end={index === last} data-start={index === 0} dateTime={dates[index]}
        style={{ left: `${x(index)}%` }}>{interval ? dates[index].slice(11, 16) : dates[index].slice(5)}</time>)}
      <svg viewBox="0 0 100 100" preserveAspectRatio="none" aria-hidden="true">
        {series.map(({ row, changes }, i) => {
          const points = changes.map((value, index) => `${x(index)},${y(value)}`);
          return <g key={row.instrumentId} data-line={i} opacity={highlight === undefined || highlight === i ? 1 : .16}>
            <LineSegments points={points} gaps={gaps} />
          </g>;
        })}
      </svg>
      {reversals.map(({ index, line }) => <i key={line + ':' + index} className="reversal-marker" aria-hidden="true"
        hidden={highlight !== undefined && highlight !== line}
        style={{ left: `${x(index)}%`, top: `${y(series[line].changes[index])}%` }} />)}
      <div className="comparison-guide" aria-hidden="true" style={{ left: `${x(cursor)}%` }}>
        {series.map(({ row, changes }, i) => <span key={row.instrumentId} data-line={i}
          hidden={highlight !== undefined && highlight !== i} style={{ top: `${y(changes[cursor])}%` }} />)}
      </div>
    </div>
    <ReversalNote items={reversals} inspect={index => {
      setHighlight(undefined);
      locate(index);
    }} />
    {gaps.length > 0 && <p className="comparison-hint">虚线跨过 {gaps.length} 处缺少共同报价的区间，缺失时刻不参与计算。</p>}
  </>;
}
