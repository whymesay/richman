import { failureLabels } from './AgentPlan';
import { usd } from '../claude/usd';
import { ResearchDigest } from './ResearchDigest';
import { CompanionFacts } from './CompanionFacts';
import { Link, useSearchParams } from 'react-router';
import { ArrowRight, GitBranch } from 'lucide-react';
import { UtcTime } from '../../shared/display';
import { radarLink, radarPath, studyLink } from './api';
import { Original } from './Evidence';
import { OpportunityNote } from '../claude/OpportunityNote';
import { amount, period } from '../claude/factFormat';
import { assessmentLabels } from './AssessmentSummary';
import type { Dashboard, Mission, RadarEvent, ResearchPath } from './contract';
import { LocalImpact, useLocalImpact } from './LocalImpact';
import { sharedCitations } from './sharedCitations';
import { exportBrief } from './exportBrief';

function hypotheses(data: Dashboard) {
  const events = new Map(data.events.filter(e => !e.closedAt && Date.parse(e.validUntil) > Date.parse(data.now))
    .map(e => [e.id, e]));
  return (data.paths ?? []).flatMap(path => {
    const items = path.events.map(id => events.get(id)).filter((e): e is RadarEvent => !!e);
    if (!items.length) return [];
    const ideas = items.filter(e => e.result?.agent?.opportunity);
    const contrary = items.filter(e => e.assessment?.challenging);
    const changed = items.some(e => data.missions?.some(m => m.eventId === e.id && m.state === 'changed'));
    const latest = Math.max(...items.map(e => Date.parse(e.updatedAt)));
    const proxyOnly = items.every(e => e.lead.category === 'grid' || e.lead.category === 'headline');
    return [{ path, items, ideas, contrary, changed, latest, proxyOnly }];
  }).sort((a, b) => Number(b.changed) - Number(a.changed) || Number(!!b.ideas.length) - Number(!!a.ideas.length)
    || Number(a.proxyOnly) - Number(b.proxyOnly) || Number(!!b.contrary.length) - Number(!!a.contrary.length) || b.items.length - a.items.length
    || b.latest - a.latest);
}

function EvidenceChain({ path, items, demo }: { path: ResearchPath; items: RadarEvent[]; demo: boolean }) {
  const [query, setQuery] = useSearchParams();
  const expanded = query.get('step');
  const rows = (path.refs ?? []).flatMap(({ eventId, stage, ref }) => {
    const event = items.find(e => e.id === eventId);
    if (!event || !/^[EX][1-9]\d*$/.test(ref)) return [];
    const fact = ref.startsWith('E') ? event.lead.packet?.facts[Number(ref.slice(1)) - 1]
      : event.result?.agent?.evidence.find(e => e.ref === ref)?.fact;
    return fact ? [{ stage, event, ref, fact }] : [];
  });
  const toggle = (index: number) => {
    const next = new URLSearchParams(query);
    next.set('view', 'paths');
    next.set('path', path.key);
    if (expanded === String(index)) next.delete('step');
    else next.set('step', String(index));
    setQuery(next, { preventScrollReset: true });
  };
  const active = rows.filter(r => String(r.stage) === expanded);
  return <>
    <ol className="transmission-chain" aria-label="假设中的传导顺序">{path.stages.map((step, i) => {
      const matches = rows.filter(r => r.stage === i);
      return <li key={i}>
        {matches.length ? <button aria-expanded={expanded === String(i)} onClick={() => toggle(i)}>
          {step}<small>{expanded === String(i) ? '收起指标 −' : '核对 ' + matches.length + ' 项指标 ＋'}</small>
        </button> : <div>{step}<small>{demo ? '模拟环节' : '待补直接证据'}</small></div>}
        {i < path.stages.length - 1 && <ArrowRight size={15} aria-hidden />}
      </li>;
    })}</ol>
    {active.length > 0 && <div className="transmission-measures" role="region" aria-label="环节指标">
      <p className="signal-caption">本组已归档的指标，按观察期排列。各来源日期可能不同，不能据此确定因果顺序。</p>
      {active.map(({ event, fact, ref }) => <div key={event.id + ref}>
        <div className="signal-split"><b>{fact.label}</b><strong>{amount(fact)}</strong></div>
        <div className="signal-meta">{period(fact)} · {fact.basis}{fact.filed && ' · 披露于 ' + fact.filed}</div>
        <div className="signal-split">
          <Link className="signal-link" to={radarLink(event.id)}>{event.lead.title} · {ref}</Link>
          <Original url={fact.url}>{fact.source}</Original>
        </div>
      </div>)}
    </div>}
  </>;
}

function Overlap({ data, event, pathKey }: { data: Dashboard; event: RadarEvent; pathKey: string }) {
  const links = sharedCitations(data, event, pathKey);
  if (!links.length) return null;
  return <details className="transmission-overlap" key={event.id}>
    <summary>另有 {links.length} 份跨组研报引用相同指标 · 展开对照</summary>
    <p className="signal-caption">同一观测可能影响多个判断。以下仅列本页实际引用的相同读数，无法据此确认事件之间存在因果关系。</p>
    {links.map(({ path, other, overlap }) => <div key={other.id}>
      <Link className="signal-link" to={'?' + new URLSearchParams({ view: 'paths', path: path.key, focus: other.id })}>
        {path.label} · {other.lead.title} →
      </Link>
      {overlap.map(({ ref, otherRef, fact }) => <div className="signal-meta" key={ref}>
        {fact.label}　{amount(fact)} · {period(fact)} · 本篇 {ref} / 对方 {otherRef}
      </div>)}
    </div>)}
  </details>;
}

function Verification({ event, row }: { event: RadarEvent; row?: Mission }) {
  const { lead, assessment, result } = event;
  const trace = result?.agent;
  const watch = row?.watch ?? trace?.evidence.find(e => e.ref === trace.watchRef)?.fact;
  return <>
    <div className="transmission-check">
      <div>
        <h3>原预警的推演</h3>
        <p>{lead.opportunity}</p>
        <h3>其他解释</h3>
        <p>{lead.alternative}</p>
      </div>
      <div>
        <h3>原预警何时失效</h3>
        <p>{lead.invalidation}</p>
        <h3>下一步核查</h3>
        <p>{assessment?.nextCheck ?? result?.reading.nextCheck.text ?? lead.horizon}</p>
      </div>
    </div>
    {trace && <div className="transmission-evidence">
      <OpportunityNote idea={trace.opportunity} gap={trace.opportunityGap} label={watch?.label} unit={watch?.unit}
        range={row?.watchRange ?? trace.watchRange} direction={row?.checkpoint?.direction} current={row?.checkpoint?.fact.value} />
      {watch && <p className="signal-meta">{watch.label} · 基准 {period(watch)} · {amount(watch)}
        {row?.checkpoint && <> → {period(row.checkpoint.fact)} · {amount(row.checkpoint.fact)}</>}</p>}
      {row && <CompanionFacts row={row} />}
      {row?.nextCheck && <p className="signal-meta">最早检查 <UtcTime value={row.nextCheck} /> · {row.sourceName}</p>}
    </div>}
  </>;
}

function Detail({ path, items, data }: { path: ResearchPath; items: RadarEvent[]; data: Dashboard }) {
  const [query, setQuery] = useSearchParams();
  const impact = useLocalImpact(data.events, data.localImpactAvailable);
  const selected = query.get('focus');
  const event = selected ? items.find(e => e.id === selected) : items.find(e => e.result?.agent?.opportunity) ?? items[0];
  if (!event) return <p role="status">该事件已离开当前列表。<Link className="signal-link" to={'?view=paths&path=' + path.key}>返回本组</Link></p>;
  const row = data.missions?.find(m => m.eventId === event.id && m.reportId === event.result?.id);
  const review = data.tracking?.items.find(t => t.id === event.id);
  const attempt = data.missions?.find(m => m.eventId === event.id);
  const failed = attempt?.state === 'failed' && (!event.result || Date.parse(attempt.startedAt) > Date.parse(event.result.createdAt));
  const check = event.checks?.find(c => c.text !== event.assessment?.evidence && Date.parse(c.recordedAt) <= Date.parse(data.now));
  return <section className="signal-detail transmission-detail" aria-label="传导假设与证据">
    <div className="signal-split">
      <span className="signal-meta">{path.label} · {items.length} 条事件</span>
      <button className="signal-link" onClick={() => exportBrief(data, items, path.label)}>导出本组简报</button>
    </div>
    <h2>{path.question}</h2>
    <EvidenceChain path={path} items={items} demo={data.demo} />
    <p className="signal-caption">{path.alternative}</p>
    {path.sharedSources > 0 && <p className="signal-meta">这些事件有 {path.sharedSources} 个重复来源，不能按报告数量累加证据。</p>}
    {items.length > 1 && <div className="transmission-options" role="group" aria-label="切换核对事件">
      {items.map(e => <button key={e.id} aria-pressed={e.id === event.id}
        onClick={() => setQuery({ view: 'paths', path: path.key, focus: e.id }, { preventScrollReset: true })}>
        {e.lead.title}
        <small>{e.assessment ? assessmentLabels[e.assessment.status] : '待核对'}</small>
      </button>)}
    </div>}
    <div className="transmission-evidence">
      <div className="signal-split">
        <h3>已观察到的变化</h3>
        <Link className="signal-link" to={radarLink(event.id)}>查看原始证据 →</Link>
      </div>
      <p>{event.lead.observation}</p>
      <div className="signal-meta">{event.lead.sourceName} · <UtcTime value={event.lead.observedAt} /> · {event.lead.symbols.join(' · ') || '跨市场'}</div>
      {event.assessment && <p><b>{event.assessment.headline} · {assessmentLabels[event.assessment.status]}　</b>{event.assessment.evidence}</p>}
    </div>
    {failed && <div className="signal-note">
      <b>本轮未形成报告</b>　{failureLabels[attempt.failureStage ?? 'response']}。CLI 估算 {usd(attempt.estimatedUsd)}。
      {event.result && '保留原先的报告。'}相同证据不会重复提交。
    </div>}
    {check && <details className="transmission-overlap" key={event.id + check.kind} open={failed}>
      <summary>本机核查 · {check.title}</summary>
      <p>{check.text}</p>
      <div className="signal-meta">记录于 <UtcTime value={check.recordedAt} /> <Original url={check.sourceUrl}>{check.source}</Original></div>
    </details>}
    <Overlap data={data} event={event} pathKey={path.key} />
    <Verification event={event} row={row} />
    <div className="signal-meta transmission-links">
      {attempt && <Link className="signal-link" to={studyLink(event.id)}>Agent 研究过程 →</Link>}
      {!!review?.steps.length && <Link className="signal-link" to={radarPath + '?view=review&track=' + event.id}>跟踪后续验证 →</Link>}
      {event.result && <span>实际模型 {event.result.model}</span>}
    </div>
    <LocalImpact event={event} impact={impact} />
  </section>;
}

export function TransmissionDesk({ data }: { data: Dashboard }) {
  const [query, setQuery] = useSearchParams();
  const groups = hypotheses(data);
  const target = query.get('path');
  const selected = target ? groups.find(g => g.path.key === target) : groups[0];
  if (!selected) return <div className="signal-quiet" role="status">
    <h2>{target ? '这条研究路径已不在当前列表' : '等待新的事件证据'}</h2>
    <Link className="signal-link" to={target ? '?view=paths' : '?filter=history'}>{target ? '查看全部路径' : '查看已结束的预警'} →</Link>
  </div>;
  return <>
    <ResearchDigest data={data} />
    <div className="signal-work transmission-desk">
      <section className="signal-queue" aria-label="按传导问题分组">
        <div className="signal-split"><h2><GitBranch size={16} aria-hidden />研究路径</h2><span>{groups.length} 组</span></div>
        {groups.map(({ path, items, ideas, contrary, changed }) => <button type="button" key={path.key}
          className="signal-row" aria-pressed={path.key === selected.path.key}
          onClick={() => setQuery({ view: 'paths', path: path.key }, { preventScrollReset: true })}>
          <b>{path.label}</b><span>{path.question}</span>
          <span>{items.length} 条事件{changed && ' · 新证据待复核'}{ideas.length > 0 && ' · 有机会假设'}{contrary.length > 0 && ' · 有反证'}</span>
        </button>)}
        {data.nextBefore && <Link className="signal-link" to="?view=inbox">更多预警 →</Link>}
      </section>
      <Detail path={selected.path} items={selected.items} data={data} />
    </div>
  </>;
}
