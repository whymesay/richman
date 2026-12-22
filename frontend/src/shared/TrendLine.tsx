import { useId } from 'react';
import './trend-line.css';

// Each index is the first real observation after a missing interval.
export function intervalGaps(times: number[], minutes: number) {
  return times.flatMap((time, i) => i && time - times[i - 1] > minutes * 60_000 ? [i] : []);
}

export function LineSegments({ points, gaps, area }: {
  points: string[]; gaps?: number[]; area?: { fill: string; x: (i: number) => number };
}) {
  if (!gaps?.length) return <polyline vectorEffect="non-scaling-stroke" points={points.join(' ')} />;
  // Close each shaded area independently. Isolated observations get a dot, never an area.
  const fills: string[] = [];
  const runs = [0, ...gaps].map((start, i) => {
    const end = gaps[i] ?? points.length;
    if (end === start + 1) return 'M' + points[start] + 'l0,0';
    const line = 'M' + points.slice(start, end).join(' ');
    if (area) fills.push(line + 'L' + area.x(end - 1) + ',100 ' + area.x(start) + ',100Z');
    return line;
  });
  const bridges = gaps.map(i => 'M' + points[i - 1] + 'L' + points[i]);
  return <>
    {area && fills.length > 0 && <path stroke="none" fill={area.fill} d={fills.join(' ')} />}
    <path vectorEffect="non-scaling-stroke" strokeDasharray="3 5" opacity=".5" d={bridges.join(' ')} />
    <path vectorEffect="non-scaling-stroke" d={runs.join(' ')} />
  </>;
}

export function TrendLine({ bars, axes, gaps }: {
  bars: { close: number }[]; gaps?: number[]; axes?: { x: (i: number) => number; y: (value: number) => number };
}) {
  const id = useId();
  if (bars.length < 2) return null;
  const closes = bars.map(bar => bar.close);
  const low = Math.min(...closes);
  const range = Math.max(...closes) - low;
  const x = axes?.x ?? ((i: number) => i * 100 / (bars.length - 1));
  const points = bars.map(({ close }, i) => {
    const y = axes ? axes.y(close) : range ? 92 - (close - low) / range * 84 : 50;
    return `${x(i)},${y}`;
  });
  const fill = `url(#${id})`;
  return <svg className="trend-line" viewBox="0 0 100 100" preserveAspectRatio="none" aria-hidden="true">
    <defs>
      <linearGradient id={id} x1="0" y1="0" x2="0" y2="1">
        <stop offset="0%" stopColor="currentColor" stopOpacity=".27" />
        <stop offset="65%" stopColor="currentColor" stopOpacity=".075" />
        <stop offset="100%" stopColor="currentColor" stopOpacity="0" />
      </linearGradient>
    </defs>
    {!gaps?.length && <polygon points={`${x(0)},100 ${points.join(' ')} ${x(bars.length - 1)},100`} fill={fill} />}
    <g fill="none" stroke="currentColor" strokeLinejoin="round" strokeLinecap="round">
      <LineSegments points={points} gaps={gaps} area={{ fill, x }} />
    </g>
  </svg>;
}
