import { amount, period } from '../claude/factFormat';
import { Original } from './Evidence';
import type { Mission } from './contract';

export function CompanionFacts({ row }: { row: Mission }) {
  if (!row.companions?.length) return null;
  return <section className="signal-companion" aria-label="同期对照">
    <div className="signal-split">
      <b>同期对照</b>
      <span className="signal-meta">同一批数据 · 不重复计为支持证据</span>
    </div>
    {row.companions.map(({ ref, baseline, current }) =>
      <div key={ref}>
        <div className="signal-split">
          <span>{ref} · {baseline.label}</span>
          <b>{amount(baseline)}{current && <> → {amount(current)}</>}</b>
        </div>
        <div className="signal-meta">
          {baseline.basis} · {period(baseline)} <Original url={baseline.url}>基准</Original>
          {current ? <> → {period(current)} <Original url={current.url}>新值</Original></>
            : row.checkpoint ? ' · 暂缺与跟踪值同批的可比数据' : ' · 等待下一期'}
        </div>
      </div>)}
  </section>;
}
