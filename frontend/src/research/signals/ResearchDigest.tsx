import { Link, useSearchParams } from 'react-router';
import { UtcTime } from '../../shared/display';
import { amount, period } from '../claude/factFormat';
import { caveats, confirmation } from '../claude/opportunityGap';
import { studyLink } from './api';
import type { Dashboard, Mission, RadarEvent } from './contract';
import { exportBrief } from './exportBrief';

const labels = { ideas: '机会假设', contrary: '原判断有反证', changed: '新证据待复核' };

function TestLine({ event, mission }: { event: RadarEvent; mission?: Mission }) {
  const trace = event.result?.agent;
  const idea = trace?.opportunity;
  const fact = mission?.watch ?? trace?.evidence.find(r => r.ref === trace.watchRef)?.fact;
  if (!idea || !fact) return null;
  const next = mission?.checkpoint;
  const test = confirmation(idea.confirmation, idea.expected, mission?.watchRange ?? trace?.watchRange, next?.fact.value);
  const target = test ? test.label + (idea.confirmation === 'outsideRange' ? fact.unit : '') :
    idea.expected === 'increase' ? '高于基准' : '低于基准';
  return <>
    <p>{idea.hypothesis}</p>
    <div className="digest-test">
      <b>跟踪条件　{fact.label}{target}</b>
      {fact.source === 'treasury_tic' && fact.label.endsWith('境外净买入') && !fact.start &&
        <span>单月方向　{(next?.fact.value ?? fact.value) > 0 ? '净买入' :
          (next?.fact.value ?? fact.value) < 0 ? '净卖出' : '净额为零'}</span>}
      <span>基准 {period(fact)} · {amount(fact)}</span>
      {next ? <span>新值 {period(next.fact)} · {amount(next.fact)} · {
        next.direction === 'unchanged' ? '持平' : next.direction !== idea.expected ? '方向相反' :
          test?.met === false ? '同向但未过线' : '符合指标条件'}</span> :
        <span>{mission?.state === 'ended' ? '跟踪已结束' : '尚无新一期观测'}</span>}
    </div>
    {caveats(idea).map(note => <p className="signal-caption" key={note}>{note}</p>)}
    <p className="signal-caption">另一种解释　{idea.alternative}</p>
  </>;
}

export function ResearchDigest({ data }: { data: Dashboard }) {
  const [query, setQuery] = useSearchParams();
  const mission = (e: RadarEvent) => data.missions?.find(m => m.eventId === e.id && m.reportId === e.result?.id);
  const active = data.events.filter(e => !e.closedAt && Date.parse(e.openedAt) <= Date.parse(data.now) &&
    Date.parse(data.now) < Date.parse(e.validUntil)).sort((a, b) => Date.parse(b.updatedAt) - Date.parse(a.updatedAt));
  const sets = {
    ideas: active.filter(e => e.result?.agent?.opportunity),
    contrary: active.filter(e => e.assessment?.challenging),
    changed: active.filter(e => mission(e)?.state === 'changed'),
  };
  const keys = Object.keys(labels) as (keyof typeof labels)[];
  const selected = keys.find(k => k === query.get('brief'));
  if (data.demo || (!selected && !keys.some(k => sets[k].length))) return null;
  const filtered = selected ? sets[selected] : [];
  const toggle = (key: keyof typeof labels) => {
    const params = new URLSearchParams(query);
    params.set('view', 'paths');
    if (selected === key) params.delete('brief');
    else params.set('brief', key);
    setQuery(params, { preventScrollReset: true });
  };
  return <section className="path-digest" aria-label="主动研究摘要">
    <div className="signal-split">
      <div className="digest-options">
        <h3>研究摘要</h3>
        {keys.map(k => <button key={k} aria-expanded={selected === k} onClick={() => toggle(k)}>
          {labels[k]} <b>{sets[k].length}</b> {selected === k ? '−' : '＋'}
        </button>)}
      </div>
      {selected && filtered.length > 0
        ? <button className="signal-link" onClick={() => exportBrief(data, filtered, labels[selected])}>导出这 {filtered.length} 条</button>
        : <span className="signal-meta">本页 {active.length} 条有效事件 · 各组可重叠</span>}
    </div>
    {selected && (!filtered.length ? <p role="status">当前页暂无此类更新。</p> : <>
      {selected === 'ideas' && <p className="signal-caption">按最近更新时间排列。主指标变化会触发复核，其他条件须分别核实。</p>}
      <div className="digest-list">
        {filtered.map(event => {
          const row = mission(event);
          const path = data.paths?.find(p => p.events.includes(event.id));
          return <article key={event.id}>
            <div className="signal-meta">{path?.label} · <UtcTime value={event.updatedAt} /></div>
            <h3>{event.lead.title}</h3>
            {selected === 'ideas' && <TestLine event={event} mission={row} />}
            {selected === 'contrary' && <>
              <p>{event.assessment?.evidence}</p>
              <p className="signal-caption">失效条件　{event.lead.invalidation}</p>
            </>}
            {selected === 'changed' && row && <>
              <p>{row.comparison}</p>
              <p className="signal-caption">以上为上轮判断，等待 Agent 核对新证据。</p>
            </>}
            {selected !== 'contrary' && !!event.assessment?.challenging &&
              <p><b>原判断有反证</b>　{event.assessment.evidence}</p>}
            <div className="signal-split">
              {path && <Link className="signal-link" to={'?' + new URLSearchParams({ view: 'paths', path: path.key,
                focus: event.id })}>查看传导路径 →</Link>}
              {row && <Link className="signal-link" to={studyLink(event.id)}>跟踪计划 →</Link>}
            </div>
          </article>;
        })}
      </div>
    </>)}
  </section>;
}
