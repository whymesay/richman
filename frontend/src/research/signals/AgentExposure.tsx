import { useMemo } from 'react';
import { Link } from 'react-router';
import { LockKeyhole } from 'lucide-react';
import { UtcTime } from '../../shared/display';
import { radarLink, themeLink } from './api';
import type { Dashboard } from './contract';
import { reviewExposure } from './exposure';
import { useLocalImpact } from './LocalImpact';

const percentage = (n: number) => (n * 100).toFixed(2) + '%';

export function AgentExposure({ data }: { data: Dashboard }) {
  const events = useMemo(() => data.events.filter(e => !e.closedAt &&
    Date.parse(e.validUntil) > Date.parse(data.now) && e.lead.symbols.length), [data.events, data.now]);
  const local = useLocalImpact(events, data.localImpactAvailable);
  if (!local.paired || local.hidden || !events.length) return null;
  if (local.failed) return <p className="signal-caption">本机持仓暂不可用，公开研究任务仍可查看。</p>;
  if (!local.data) return null;
  const { snapshot, asOf } = local.data;
  const { ranked, totals, questioned } = reviewExposure(snapshot, events, data.now);
  if (!ranked.length) return null;
  return <section className="agent-exposure" aria-label="持仓关联复核">
    <div className="signal-split">
      <h3><LockKeyhole size={15} aria-hidden /> 持仓关联复核 · 仅本机</h3>
      <Link className="signal-link" to={themeLink('risk')}>试算组合冲击 →</Link>
    </div>
    {totals.map(w => {
      const focus = questioned.find(q => q.currency === w.currency);
      return <p key={w.currency}><b>{w.currency}</b> · 关联持仓占 {percentage(w.weight)}，杠杆调整后敞口 {percentage(w.exposure)}。
        {focus && <>其中涉及反证或方向分歧的敞口为 <b>{percentage(focus.exposure)}</b>。</>}</p>;
    })}
    {ranked.map(row => <details key={row.symbol}>
      <summary><strong>{row.symbol}</strong> · {row.related.length} 条预警
        {row.challenged.length > 0 && ' · 有反证'}{row.conflict && ' · 方向分歧'}
        {!row.weights.length && ' · 无有效报价'}</summary>
      {row.weights.map(w => <p key={w.currency}>{w.currency} · 市值占比 {percentage(w.weight)} · 杠杆调整后 {percentage(w.exposure)}
        {' · 收盘日 ' + w.firstDate}{w.lastDate !== w.firstDate && ' 至 ' + w.lastDate}</p>)}
      {row.related.map(e => <Link key={e.id} className="signal-link" to={radarLink(e.id)}>
        {row.challenged.includes(e) && '有反证 · '}{e.lead.title} ↗</Link>)}
    </details>)}
    <p className="signal-caption">按币种以有效报价总市值为分母，同一持仓只计一次。反证针对研究假设，无法据此判定盈亏。
      {snapshot.unavailable > 0 && <>有 {snapshot.unavailable} 项未计价。</>}
      {data.nextBefore && '仅含当前页预警。'}核对时间 <UtcTime value={asOf} /></p>
  </section>;
}
