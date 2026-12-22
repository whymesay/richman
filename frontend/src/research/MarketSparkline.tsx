import { memo, useEffect, useMemo, useRef, useState } from 'react';
import { ChartNoAxesCombined } from 'lucide-react';
import { intervalGaps, TrendLine } from '../shared/TrendLine';
import { marketDate } from '../stocks/latestQuote';
import { phases } from '../stocks/sessionSeries';
import type { Phase } from '../stocks/sessionSeries';
import { useSessionSeries } from '../stocks/useSessionSeries';
import type { ScreenerRow } from './contract';

function sessionTrend(points: { asOf: string; price: number }[], interval: number) {
  if (points.length < 2) return null;
  const bars = points.map(point => ({ close: point.price }));
  const times = points.map(point => Date.parse(point.asOf));
  const low = Math.min(...bars.map(bar => bar.close));
  const range = Math.max(...bars.map(bar => bar.close)) - low;
  const axes = {
    x: (i: number) => 100 * (times[i] - times[0]) / (times.at(-1)! - times[0]),
    y: (value: number) => range ? 92 - (value - low) / range * 84 : 50,
  };
  return { bars, axes, gaps: intervalGaps(times, interval) };
}

export const MarketSparkline = memo(function MarketSparkline({ id, name, phase, history, selected, showChart }: {
  id: string; name: string; phase?: Phase; history?: ScreenerRow['closeHistory'];
  selected: boolean; showChart: (id: string) => void;
}) {
  const caption = useRef<HTMLElement>(null);
  const [visible, setVisible] = useState(false);
  const preview = !!phase;
  useEffect(() => {
    if (!caption.current || !preview) {
      setVisible(false);
      return;
    }
    // Narrow cards keep just the chart shortcut. Observe the caption so hidden charts
    // and offscreen cards don't start a minute feed.
    const observer = new IntersectionObserver(entries => {
      const entry = entries.at(-1)!;
      setVisible(entry.isIntersecting && entry.boundingClientRect.width > 0);
    }, { rootMargin: '100px 0px' });
    observer.observe(caption.current);
    return () => observer.disconnect();
  }, [preview]);
  const { series, failed } = useSessionSeries(phase && visible ? id : undefined);
  const intraday = useMemo(() => series && phase &&
    sessionTrend(series.points.filter(point => point.phase === phase), series.intervalMinutes), [series, phase]);
  const daily = useMemo(() => history && history.length > 1 ? history.slice(-31) : undefined, [history]);
  const bars = intraday?.bars ?? daily;
  const today = phase === 'utc' ? new Date().toISOString().slice(0, 10) : marketDate(Date.now());
  const period = phase && (phases[phase] + (failed ? ' · 保留' : ''));
  const label = period && intraday && series
    ? (series.sessionDate === today ? '' : series.sessionDate.slice(5) + ' ') + period
    : daily ? '近 ' + (daily.length - 1) + ' 日' : '看分时';
  const info = intraday && series ? series.sessionDate + ' ' + period + ' · ' + intraday.bars.length + ' 个收盘点' +
    (intraday.gaps.length ? ' · ' + intraday.gaps.length + ' 处缺口' : '') : label;
  return <button type="button" className="tile-trend" data-down={bars && bars.at(-1)!.close < bars[0].close}
    aria-label={'主图查看 ' + name} aria-description={info} title={'在主图查看 ' + name + ' 走势 · ' + info}
    aria-pressed={selected} onClick={() => showChart(id)}>
    <ChartNoAxesCombined className="tile-chart-shortcut" size={15} aria-hidden="true" />
    {bars ? <TrendLine bars={bars} axes={intraday?.axes} gaps={intraday?.gaps} /> : <ChartNoAxesCombined size={21} aria-hidden="true" />}
    <small ref={caption}>{label}</small>
  </button>;
});
