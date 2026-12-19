import { useState } from 'react';
import type { GridReplay, Policy } from './contract';
import { earlyStudy, intervals } from './cadence';

export function EarlyStudy({ replay, cadence }: { replay: GridReplay; cadence: Policy['gridHours'] }) {
  const [delay, setDelay] = useState(0);
  const [interval, setIntervalHours] = useState<Policy['gridHours']>(cadence);
  const [direction, setDirection] = useState('all');
  if (!replay.episodes.length) return null;
  const episodes = replay.episodes.filter(e => direction === 'all' || direction === e.direction);
  const s = earlyStudy({ ...replay, episodes }, interval, delay);
  return <details className="signal-early">
    <summary>早期观察能提前多久？</summary>
    <div className="early-options">
      <label>偏离方向
        <select value={direction} onChange={e => setDirection(e.target.value)}>
          <option value="all">全部</option><option value="low">偏低</option><option value="high">偏高</option>
        </select>
      </label>
      <label>模拟间隔
        <select value={interval} onChange={e => setIntervalHours(Number(e.target.value) as Policy['gridHours'])}>
          {intervals.map(h => <option value={h} key={h}>{h} 小时</option>)}
        </select>
      </label>
      <label>假设数据延迟
        <select value={delay} onChange={e => setDelay(Number(e.target.value))}>
          {[0, 1, 2, 3, 4, 5].map(h => <option value={h} key={h}>{h} 小时</option>)}
        </select>
      </label>
    </div>
    {!episodes.length ? <p>回放期内没有这个方向的异常，无法估算提前量。</p> : <>
      <p>共 {episodes.length} 段，其中 {s.upgraded} 段先观察再升级，{s.direct} 段首次触发即为重点，{s.unconfirmed} 段未见升级。</p>
      {s.median !== null && <>
        <div className="early-result">
          <span>升级前的时间中位数<strong>{s.median} 小时</strong></span>
          <span>升级前可发现<strong>{s.minimum === s.maximum ? s.minimum : s.minimum + '–' + s.maximum} / {s.upgraded} 段</strong></span>
          <span>模拟电力请求<strong>{24 / interval} 次/日</strong></span>
        </div>
        <p>只统计同一段内从 3 小时观察升级到 6 小时重点的样本。按不同 UTC 整点开始采集，计入假设的固定延迟。数据须在升级对应的观测时刻之前到达才计入。</p>
      </>}
      <p>{s.paired ? <>首次触发 24 小时后有 {s.paired} 段可核对，其中 {s.normal} 段回到阈值内，{s.continued} 段同向，{s.reversed} 段反向。</> : '暂无 24 小时后的有效对照。'}
        {episodes.length > s.paired && <>另有 {episodes.length - s.paired} 段未到期或缺数。</>}</p>
    </>}
    <p>只回放当前版本的负荷数据，缺数会分段，边界可能截断异常。未模拟限流和实际发布时间。样本量有限，无法据此推算交易收益。调整这里的参数不改变后台频率或费用。</p>
  </details>;
}
