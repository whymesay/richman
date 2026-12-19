import { UtcTime } from '../../shared/display';
import { amount } from './factFormat';
import type { PublicFact, WatchRange } from './contract';

export function positionLabel(range: WatchRange, value: number) {
  return value > range.high ? '高于登记范围' : value < range.low ? '低于登记范围' : '在登记范围内';
}

export function WatchBounds({ range, fact, current, prior }: {
  range: WatchRange; fact: PublicFact; current?: PublicFact | null; prior?: boolean;
}) {
  const { low, high, points, registeredAt } = range;
  const show = (value: number) => amount({ ...fact, value });
  if (!points.length) return null;
  return <details className="agent-values">
    <summary>{prior ? '上轮' : ''}固定区间 · {points.length} 期 · {show(low)} 至 {show(high)}
      {current && ' · ' + positionLabel(range, current.value)}</summary>
    <p>{registeredAt ? <>本机于 <UtcTime value={registeredAt} /> 另行登记，未改写原研判。</> : '研判时留存。'}
      含当期基准，后续更新不移动边界。区间只描述样本，不代表置信区间或交易信号。</p>
    {current && <p>复核观测 · {current.date}　{show(current.value)} · {positionLabel(range, current.value)}</p>}
    <ul className="claude-citations">
      {points.map((p, i) => <li key={p.date}>{p.date}{i === 0 && ' · 基准'}<strong>{show(p.value)}</strong></li>)}
    </ul>
  </details>;
}
