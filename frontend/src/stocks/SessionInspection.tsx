import { useMemo, useState } from 'react';
import { formatChange, formatPrice } from '../shared/price';
import { sessionWindows } from './sessionWindow';
import type { Reversal } from './sessionWindow';
import './session-inspection.css';

export function useSessionWindow(dates: string[], interval: number, key: string) {
  const choices = useMemo(() => sessionWindows(dates, interval), [dates, interval]);
  const [selection, setSelection] = useState<{ key: string; minutes: number }>();
  const active = choices.find(c => selection?.key === key && selection.minutes === c.minutes) ?? choices[0];
  const control = choices.length > 1 && <select className="session-window field-control" aria-label="分时显示范围"
    title="从最后一个分时点向前计算，按实际时长缩放" value={active.minutes}
    onChange={event => setSelection({ key, minutes: Number(event.target.value) })}>
    {choices.map(({ minutes }) => <option key={minutes} value={minutes}>
      {minutes ? minutes >= 60 ? '近 ' + minutes / 60 + ' 小时' : '近 ' + minutes + ' 分钟' : '完整时段'}
    </option>)}
  </select>;
  return { ...active, control };
}

function stamp(date: string) {
  return new Date(date).toISOString().slice(11, 16);
}

export function ReversalNote({ items, inspect }: { items: Reversal[]; inspect: (index: number) => void }) {
  if (!items.length) return null;
  const first = items[0];
  const move = (first.current.price / first.before.price - 1) * 100;
  return <details className="session-reversal">
    <summary>{items.length === 1
      ? `${first.symbol} ${stamp(first.current.asOf)} UTC 短时波动，较前一点 ${formatChange(move)}`
      : `分时中有 ${items.length} 处短时波动`} · 核对读数</summary>
    <p>该点与前、后两个读数各相差至少 3%，前后读数相差不超过 0.5%。相邻读数最多间隔两个采样周期。图表和统计保留原始价格。</p>
    <ul>{items.map(({ symbol, currency, index, before, current, after }) =>
      <li key={symbol + current.asOf}>
        <strong>{symbol} · {currency}</strong>
        <div>{[before, current, after].map(point => <span key={point.asOf}>
          <time dateTime={point.asOf}>{stamp(point.asOf)} UTC</time>
          <b>{formatPrice(point.price)}</b>
        </span>)}</div>
        <button className="text-link" type="button" aria-label={`定位 ${symbol} ${stamp(current.asOf)} UTC`}
          onClick={() => inspect(index)}>定位到图表</button>
      </li>)}</ul>
  </details>;
}
