import { useId } from 'react';
import './trend-line.css';

export function TrendLine({ bars, axes }: { bars: { close: number }[]; axes?: { x: (i: number) => number; y: (value: number) => number } }) {
  const id = useId();
  if (bars.length < 2) return null;
  const closes = bars.map(bar => bar.close);
  const low = Math.min(...closes);
  const range = Math.max(...closes) - low;
  const points = bars.map(({ close }, i) => {
    const x = axes ? axes.x(i) : i * 100 / (bars.length - 1);
    const y = axes ? axes.y(close) : range ? 92 - (close - low) / range * 84 : 50;
    return `${x},${y}`;
  }).join(' ');
  const start = axes?.x(0) ?? 0;
  const end = axes?.x(bars.length - 1) ?? 100;
  return <svg className="trend-line" viewBox="0 0 100 100" preserveAspectRatio="none" aria-hidden="true">
    <defs>
      <linearGradient id={id} x1="0" y1="0" x2="0" y2="1">
        <stop offset="0%" stopColor="currentColor" stopOpacity=".27" />
        <stop offset="65%" stopColor="currentColor" stopOpacity=".075" />
        <stop offset="100%" stopColor="currentColor" stopOpacity="0" />
      </linearGradient>
    </defs>
    <polygon points={`${start},100 ${points} ${end},100`} fill={`url(#${id})`} />
    <polyline points={points} fill="none" stroke="currentColor" strokeLinejoin="round" strokeLinecap="round" vectorEffect="non-scaling-stroke" />
  </svg>;
}
