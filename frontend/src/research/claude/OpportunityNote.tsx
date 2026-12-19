import { caveats, confirmation, gapLabels } from './opportunityGap';
import type { Opportunity, OpportunityGap, WatchRange } from './contract';

export function OpportunityNote({ idea, gap, label, direction, range, current, unit }: {
  idea?: Opportunity | null;
  gap?: OpportunityGap | null;
  label?: string | null;
  range?: WatchRange | null;
  current?: number;
  unit?: string;
  direction?: 'increase' | 'decrease' | 'unchanged';
}) {
  if (!idea && gap && gapLabels[gap]) return <p className="research-note">
    <b>暂未列为机会</b>　{gapLabels[gap]}
  </p>;
  if (!idea || !label) return null;
  const selected = confirmation(idea.confirmation, idea.expected, range, current);
  const state = !direction || direction === 'unchanged' ? '尚待验证' :
    direction !== idea.expected ? '指标方向与预期相反' :
    selected ? selected.met ? '指标达到验证门槛' : '同向但未过线' : '指标方向符合预期';
  return <div className="research-note">
    <strong>机会假设 · {state}</strong>
    <p>{idea.hypothesis}</p>
    <p><b>验证条件</b>　{label}{idea.expected === 'increase' ? '上升' : '下降'}{selected && '，且须' + selected.label + (idea.confirmation === 'outsideRange' ? unit ?? '' : '')}。指标变化不能验证投资收益。</p>
    {selected && <p>仅同向变化时继续跟踪。达到门槛或方向相反时，列入复核队列。</p>}
    {caveats(idea).map(note => <p key={note}><b>仍需核对</b>　{note}</p>)}
    <p><b>其他解释</b>　{idea.alternative}</p>
  </div>;
}
