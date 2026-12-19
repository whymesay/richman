import { CompanionFacts } from './CompanionFacts';
import { Link, useSearchParams } from 'react-router';
import { ArrowRight, GitBranch, Radar } from 'lucide-react';
import { ReportLinks } from './ReportLinks';
import { UtcTime } from '../../shared/display';
import { amount, period, triggers } from '../claude/factFormat';
import { historyPath } from '../claude/api';
import { sourceState, tools, verdicts } from '../claude/AgentEvidence';
import { WatchBounds, positionLabel } from '../claude/WatchBounds';
import { OpportunityNote } from '../claude/OpportunityNote';
import { studyTopic } from '../claude/topics';
import { usd } from '../claude/CostLedger';
import { radarLink, studyLink } from './api';
import type { Checkpoint, Dashboard, Mission, RadarEvent } from './contract';
import { CollectionComparison, CollectionPlan, ConversionSummary, QuarterComparison } from './BalancePanel';
import { AgentExposure } from './AgentExposure';
import { TreasuryDemand } from './TreasuryDemand';
import { AgentPlan, failureLabels } from './AgentPlan';
import { EarlyWindow } from './EarlyWindow';
import { PositionBackdrop } from './PositionReview';
import { WeeklyBrief } from './WeeklyBrief';
import { StudyLinks } from './StudyLinks';
import { AgentSeries } from './AgentSeries';
import './agent.css';

const labels = {
  running: '正在查证', waiting: '跟踪中', changed: '新证据待复核', resumed: '已继续研究',
  failed: '未形成报告', ended: '跟踪已结束',
};

function changeLabel(step: Checkpoint) {
  if (step.direction === 'unchanged') return '与基准持平';
  return step.matched ? '符合关注条件' : '与关注方向相反';
}

const bp = new Intl.NumberFormat('zh-CN', { signDisplay: 'exceptZero', maximumFractionDigits: 2 });

const mwh = new Intl.NumberFormat('zh-CN', { maximumFractionDigits: 2 });
const gridColumns = [['demand', '实测'], ['forecast', '预测'], ['dominion', '分区']] as const;

function GridProgress({ slots }: { slots: Mission['gridSlots'] }) {
  if (slots?.length !== 6) return null;
  const missing = slots.filter(s => s.forecast == null);
  return <details className="agent-grid signal-market">
    <summary>原窗口 · 当前覆盖
      {gridColumns.map(([key, label]) => <span key={key}>{label} {slots.filter(s => s[key] != null).length}/6</span>)}
      {missing.length === 1 && <span>缺 {missing[0].hour.slice(11, 16)} UTC 预测</span>}
    </summary>
    <table>
      <caption>PJM · 六小时用电量（MWh）</caption>
      <thead><tr><th scope="col">UTC</th>{gridColumns.map(([key, label]) =>
        <th key={key} scope="col">{key === 'dominion' ? 'Dominion' : label}</th>)}</tr></thead>
      <tbody>{slots.map(slot => <tr key={slot.hour}>
        <th scope="row">{slot.hour.slice(5, 16).replace('T', ' ')}</th>
        {gridColumns.map(([key]) => <td key={key}>{slot[key] == null ? '缺' : mwh.format(slot[key])}</td>)}
      </tr>)}</tbody>
    </table>
    <p>数据来自当前本机缓存，缺值未补零。分区属于全网的一部分。凑齐六小时后还需核验历史对照，原报告使用首次归档数据。</p>
  </details>;
}

function SharedEvidence({ active }: { active: Mission[] }) {
  const sets = new Map<string, Mission[]>();
  for (const row of active) {
    const f = row.watch;
    if (!f || !row.watchTopic || !row.trigger || row.state === 'running') continue;
    const key = row.sharedBaselineId ?? JSON.stringify([row.watchTopic, f.source, f.label, f.unit, f.basis, f.start, f.date, f.value, f.filed, f.url]);
    const rows = sets.get(key) ?? [];
    if (!rows.some(m => m.eventId === row.eventId)) rows.push(row);
    sets.set(key, rows);
  }
  const groups = [...sets.values()].filter(rows => rows.length > 1);
  if (!groups.length) return null;
  return <section className="agent-shared" aria-label="共用跟踪指标">
    <h3>共用跟踪指标</h3>
    <p>同一项数据可能触发多份研究。采集结果共用，各自核查不同假设，不能把报告数量当作独立证据数量。</p>
    {groups.map(rows => {
      const fact = rows[0].watch!;
      return <div className="shared-measure" key={rows[0].reportId}>
        <div>
          <strong>{fact.label} · {amount(fact)}</strong>
          <small>{period(fact)} · {rows.length} 项研究共用 1 条观测</small>
          {new Set(rows.map(r => r.watchTopic)).size > 1 &&
            <small>收益率曲线与实际利率分解使用同一条名义收益率。</small>}
          {new Set(rows.map(r => r.trigger)).size > 1 &&
            <small>关注方向有差异，指标变化后分别复核。</small>}
        </div>
        <ul>{rows.map(r => <li key={r.reportId}>
          <span>关注{triggers[r.trigger!]}</span>
          <Link className="signal-link" to={studyLink(r.eventId)}>{r.title} →</Link>
        </li>)}</ul>
      </div>;
    })}
  </section>;
}

function OriginalWindow({ event }: { event: RadarEvent }) {
  const { chipRates, reserveFunding } = event;
  if (!chipRates && !reserveFunding) return null;
  return <div className="signal-note">
    <b>本机核查 · 原观察窗口</b>
    {chipRates && <p>截至 {chipRates.end.day}，十年期实际收益率单日 {bp.format(chipRates.dayBp)} bp，
      五个交易日 {bp.format(chipRates.weekBp)} bp。
      {chipRates.dayBp * chipRates.weekBp < 0 && '两个窗口方向相反。'}</p>}
    {reserveFunding && <p>{reserveFunding.start.day} 至 {reserveFunding.end.day} 两个周三，
      SOFR {bp.format(100 * (reserveFunding.end.sofr - reserveFunding.start.sofr))} bp，
      IORB {bp.format(100 * (reserveFunding.end.iorb - reserveFunding.start.iorb))} bp，
      利差 {bp.format(reserveFunding.end.spreadBp - reserveFunding.start.spreadBp)} bp。</p>}
    <Link to={radarLink(event.id)} className="signal-link">核对日期与来源 →</Link>
  </div>;
}

function Study({ row, paused, now, event, successor }: { successor?: Mission; event?: RadarEvent; row: Mission; paused: boolean; now: string }) {
  const recovered = row.state === 'failed' && successor;
  const sensitivity = event?.sensitivity;
  const cross = row.crossWatch;
  const balance = event?.balances?.find(b =>
    (b.symbol + '.balance' === row.watchTopic || b.symbol + '.conversion' === row.watchTopic) && b.end === row.watch?.date);
  const { watch, trigger, checkpoint, verdict, studyCost, firstObservation: first } = row;
  const revised = first && checkpoint && first.fact.date === checkpoint.fact.date && first.fact.value !== checkpoint.fact.value;
  return <article className="agent-study">
    <header>
      <div className="signal-meta">
        <span>{row.mode === 'manual' ? '手动启动' : row.recoveryOf ? '补证后接续' : row.previousId ? '自动复核' : row.proposedBy ? '关联研究' : '自动立项'}</span>
        <UtcTime value={row.startedAt} />
      </div>
      <span className="research-tag">{recovered ? '已补证并接续' : paused && ['waiting', 'changed'].includes(row.state) ? '已暂停' : labels[row.state]}</span>
    </header>
    <h3><Link className="signal-link" to={radarLink(row.eventId)}>{row.title} ↗</Link></h3>
    {row.recoveryOf && <p>上次网关调用未产生报告，回执显示用量为零。补入同一持仓区间的市场数据后接续。</p>}
    {event?.positionContext && row.state !== 'failed' && <PositionBackdrop event={event} />}
    {event?.lead.linkedResearch && <StudyLinks links={event.lead.linkedResearch} />}
    {!!row.gridSlots?.length && event?.earlyDemand && <EarlyWindow data={event.earlyDemand} />}
    <GridProgress slots={row.gridSlots} />
    {event?.checks?.filter(c => c.reportPair?.original === row.reportId).map(c =>
      <section className="signal-note" key={c.kind}>
        <strong>{c.title}</strong><p>{c.text}</p><ReportLinks pair={c.reportPair} />
      </section>)}
    {row.comparison && verdict && <p><b>{row.recoveredTopic === 'muCash' ? '现金覆盖对单项调整敏感' : verdicts[verdict]}　</b>{row.comparison}</p>}
    {event && <OriginalWindow event={event} />}
    {sensitivity && sensitivity.retained < 4 && <p className="agent-source">
      本地核查 · 逐周排除后仅 {sensitivity.retained} / 4 次仍符合原预警规则。判断受对照周影响。
    </p>}
    <OpportunityNote idea={row.opportunity} gap={row.opportunityGap} label={watch?.label} unit={watch?.unit} direction={checkpoint?.direction} range={row.watchRange} current={checkpoint?.fact.value} />
    {event?.collectionPlan?.reportId === row.reportId && <CollectionPlan event={event} />}
    {event?.treasuryPlan?.reportId === row.reportId && <TreasuryDemand event={event} />}
    {row.pursueEvent && <p>Agent 建议另行核查 · <Link className="signal-link"
      to={radarLink(row.pursueEvent)}>{studyTopic(row.pursueTopic)} ↗</Link></p>}
    {row.proposedBy && <p><Link className="signal-link" to={historyPath(row.proposedBy)}>查看立项依据 ↗</Link></p>}
    {row.state === 'running' && <p role="status">{!row.progress?.length ? '会话已启动，等待首次取证。' :
      row.progress.some(step => step.outcome === 'pending') ? '正在查询公开来源。' : '已取得工具回执，等待下一步或最终研判。'}</p>}
    {!!row.progress?.length && <details className="agent-values" open={row.state === 'running' || row.state === 'failed'}>
      <summary>执行记录 · {row.progress.length} 次工具调用</summary>
      <ol>{row.progress.map((step, i) => <li key={i}>
        <UtcTime value={step.at} seconds /> · {tools[step.tool]} · {studyTopic(step.topic)} · {
          step.outcome === 'pending' ? row.state === 'running' ? '查询中' : '未收到回执' : sourceState[step.outcome]}
        {step.observations > 0 && ' · ' + step.observations + ' 项观测'}
      </li>)}</ol>
    </details>}
    {row.tools.length > 0 && <ol className="agent-actions">
      {[...row.tools.map(name => tools[name] ?? name), '交叉研判', '设定复核条件'].map((value, i) =>
        <li key={i}>{i > 0 && <ArrowRight size={14} aria-hidden />}{value}</li>)}
    </ol>}
    {cross && <div className="agent-watch">
      <GitBranch size={16} aria-hidden />
      <div><strong>第二跟踪条件 · {studyTopic(cross.topic)}</strong>
        <p>{cross.baseline.label} · {period(cross.baseline)} 为 {amount(cross.baseline)}。
          新一期较此值{triggers[cross.trigger]}时，即使主指标未变也可进入复核。</p>
        {cross.latest && <p>{period(cross.latest.fact)} 为 {amount(cross.latest.fact)} · {changeLabel(cross.latest)}</p>}
        {cross.consumed ? <p>这项条件已触发过复核，同一报告不会再次触发该条件。</p> :
          cross.receivedAt ? <p>第二项已触发 · <UtcTime value={cross.receivedAt} /></p> :
          !paused && cross.dueAt && <p>信源最早可查 · <UtcTime value={cross.dueAt} /></p>}
      </div>
    </div>}
    {[row.sourceRequest, ...(row.alsoWaiting ?? [])].map(request => request && <div key={request.topic} className="signal-note">
      <strong>{request.topic === 'muCash' ? '同一公告复核' : request.topic === 'pjmEarly' || request.topic.startsWith('pjmAfter') ? '新时段观察' : request.topic.startsWith('pjm') ? '原窗口补证' : 'Agent 申请补采'} · {studyTopic(request.topic)}</strong>
      {request.topic === 'pjmWindow' && !request.receivedAt &&
        row.state === 'waiting' && <p>哪项先到就先核对哪项，两项同时到齐则合并复核。</p>}
      <p>{request.sourceName} · {request.receivedAt ?
        <>已核验 <UtcTime value={request.receivedAt} /></> :
        row.state === 'resumed' ? '本轮未采用，见后续研判' :
        row.state === 'ended' ? '本轮结束，未补齐' :
        request.dueAt && Date.parse(request.dueAt) > Date.parse(now) ?
          <>最早可查 <UtcTime value={request.dueAt} /></> : '等待信源窗口或数据额度'}</p>
    </div>)}
    {watch && trigger && <div className="agent-watch">
      <Radar size={18} aria-hidden />
      <div><strong>{studyTopic(row.watchTopic)} · {watch.label}</strong>
        <p>{period(watch)} 的基准为 {amount(watch)}，重点关注后续{triggers[trigger]}。</p>
        {first && checkpoint && (revised || first.fact.date !== checkpoint.fact.date) &&
          <p>首次记录 · {period(first.fact)} 为 {amount(first.fact)}，{changeLabel(first)}。
            {revised && '同一期数据已修订。'}</p>}
        {checkpoint && <p>{changeLabel(checkpoint)} · {period(checkpoint.fact)} 更新至 {amount(checkpoint.fact)}</p>}
        {row.watchRange && <WatchBounds range={row.watchRange} fact={watch} current={checkpoint?.fact} />}
        <CompanionFacts row={row} />
        {row.failedThrough && <p>截至 {row.failedThrough} 的复核未完成，保留上次报告。同一份证据不重试，
          {row.state === 'changed' ? '已有新观测或独立补充资料。' : '继续跟踪后续数据。'}</p>}
        {row.reviewAfter && !paused && <p>{Date.parse(row.reviewAfter) > Date.parse(now)
          ? <>最早可复核 <UtcTime value={row.reviewAfter} />，届时再核对最新观测。</>
          : '已到复核时间，等待下一次可用的研判机会。'}</p>}
        {row.state === 'waiting' && row.detectedAt && checkpoint?.direction === 'unchanged' &&
          <p>本轮偏离已消失，取消待复核任务，继续跟踪。</p>}
        {row.changes?.length > 0 && <details className="agent-values">
          <summary>变化记录 · 最近 {row.changes.length} 次</summary>
          <ol>{row.changes.map(step => <li key={step.detectedAt}>
            <UtcTime value={step.detectedAt} /> · {period(step.fact)} · {amount(step.fact)} · {changeLabel(step)}
            {row.watchRange && ' · ' + positionLabel(row.watchRange, step.fact.value)}
          </li>)}</ol>
        </details>}
      </div>
    </div>}
    {watch && <AgentSeries row={row} />}
    {balance && <><ConversionSummary row={balance} />
      {balance.symbol === 'MU' && event?.micronTiming ? <QuarterComparison data={event.micronTiming} /> :
        <CollectionComparison row={balance} />}</>}
    {recovered ? <p>本次未形成报告，后续已补入新证据并于 <UtcTime value={recovered.startedAt} /> 生成
      <Link className="signal-link" to={historyPath(recovered.reportId)}>接续报告 →</Link></p> :
      row.state === 'failed' && <p>{failureLabels[row.failureStage ?? 'response']}，已保留用量记录。相同证据不会再次自动提交。</p>}
    {!recovered && studyCost?.calls > 1 && row.state !== 'resumed' && <p className="signal-caption">
      本预警累计 · {studyCost.calls} 次会话 · {studyCost.published} 份报告 · 已知费用 {usd(studyCost.estimatedUsd)}
      {studyCost.unpriced > 0 && <> · 另有 {studyCost.unpriced} 次费用待定</>}
    </p>}
    <footer>
      <div className="signal-meta">
        {row.model && <span>{row.model}</span>}
        {row.turns && <span>{row.turns} 轮</span>}
        {row.inputTokens != null && <span>输入 {row.inputTokens.toLocaleString('zh-CN')} · 输出 {row.outputTokens ?? '—'} Token</span>}
        <span>{row.state === 'running' ? '等待费用回执' : 'CLI 估算 ' + usd(row.estimatedUsd)}</span>
      </div>
      <div className="signal-meta">
        {row.previousId && <Link className="signal-link" to={historyPath(row.previousId)}>上次报告</Link>}
        {row.model && row.state !== 'failed' && <Link className="signal-link" to={historyPath(row.reportId)}>查阅证据与回执 →</Link>}
      </div>
    </footer>
  </article>;
}

const webWindows = {
  disabled: '配置已关闭', used: '今日已占用一次', reserved: '额度留给定期采集',
  staggered: '等待数据额度', exhausted: '自动采集额度已用完', open: '有可用数据额度',
};

function ToolActivity({ data }: { data: Dashboard }) {
  if (!data.toolActivity) return null;
  const { steps, webWindow } = data.toolActivity;
  const release = webWindow === 'staggered' && data.usage?.plan.nextRelease;
  const total = steps.reduce((n, s) => n + s.calls, 0);
  const local = steps.reduce((n, s) => n + (s.outcome === 'snapshot' ? s.calls : 0), 0);
  return <details className="agent-grid signal-market">
    <summary>今日工具记录 · {total} 步<span>复用本地数据 {local} 次</span>
      <span>原生 WebFetch · {webWindows[webWindow]}</span>
    </summary>
    {release && <p className="signal-note">下一份灵活额度预计于 <UtcTime value={release} /> 释放，由自动采集与工具共用。</p>}
    {steps.length > 0 && <table>
      <caption>按 UTC 统计，包含未形成报告的步骤。返回条数可能包含重复指标。</caption>
      <thead><tr><th>工具</th><th>结果</th><th>次数</th><th>返回条数</th></tr></thead>
      <tbody>{steps.map(s => <tr key={s.tool + s.outcome}>
        <th scope="row">{tools[s.tool]}</th>
        <td>{s.outcome === 'pending' ? '尚无回执' : sourceState[s.outcome]}</td>
        <td>{s.calls}</td><td>{s.observations || '—'}</td>
      </tr>)}</tbody>
    </table>}
    <p className="signal-caption">原生 WebFetch 每个 UTC 日最多占用一次公开数据请求。仅在研究运行时可选用已核准的官网页面，摘要只作线索。模型费用按整轮计入上方估算。</p>
  </details>;
}

export function AgentDesk({ data }: { data: Dashboard }) {
  const { usage } = data;
  const [params] = useSearchParams();
  const target = params.get('study');
  const rows = data.missions ?? [];
  const successors = new Map(rows.filter(m => m.recoveryOf && m.verdict && m.watch)
    .map(m => [m.eventId + '/' + m.recoveryOf, m]));
  const successor = (m: Mission) => successors.get(m.eventId + '/' + m.reportId);
  if (target) {
    const event = data.events.find(e => e.id === target);
    const studies = rows.filter(r => r.eventId === target);
    return <div className="agent-desk">
      <div className="agent-heading">
        <h2><GitBranch size={18} aria-hidden />研究记录 · {studies.length} 轮</h2>
        <Link to="?view=agent" className="signal-link">全部持续研究 →</Link>
      </div>
      {studies.map(row => <Study key={row.reportId} successor={successor(row)} row={row} now={data.now}
        paused={!data.agentEnabled || data.policy.paused}
        event={['waiting', 'changed', 'running'].includes(row.state) ? event : undefined} />)}
      {!studies.length && <p className="signal-note">当前列表中没有这项研究。历史报告可从原预警查看。</p>}
      {event && <Link className="signal-link" to={radarLink(event.id)}>查看原预警与证据 →</Link>}
    </div>;
  }
  const active = rows.filter(row => ['waiting', 'changed', 'running'].includes(row.state));
  const weekly = data.events.find(e => e.lead.weeklyReports &&
    ((!e.closedAt && Date.parse(e.validUntil) > Date.parse(data.now)) ||
     active.some(row => row.eventId === e.id && row.reportId === e.result?.id)));
  active.sort((a, b) => Number(b.state === 'changed') - Number(a.state === 'changed')
    || Number(b.verdict === 'challenges') - Number(a.verdict === 'challenges'));
  const other = rows.filter(row => !active.includes(row));
  const paused = !data.agentEnabled || data.policy.paused;
  const localOnly = data.policy.dailyCalls === 0 || (usage && (!usage.gatewayReady || usage.modelRoom === 0 ||
    (data.policy.dailyCalls != null && usage.calls >= data.policy.dailyCalls)));
  return <div className="agent-desk">
    <div className="agent-heading">
      <div><h2><GitBranch size={18} aria-hidden />持续研究</h2>
        <p>{data.demo ? '演示库不调用外部模型。' : paused ? '自动推进已暂停，历史任务可继续查阅。' :
          usage?.gatewayReachable === false ? '本机网关未连接。继续筛选公开数据，待连接恢复后复核仍有效的排队任务。' :
          localOnly ? '继续核对公开数据，当前模型或额度不可用，暂不发起自动研判。' :
          '每分钟核对已收集的数据。新一期指标变化后，对照原假设复核，正反两种方向都会提醒。'}</p></div>
      <Link to="?view=controls" className="signal-link">自动化与预算 →</Link>
    </div>
    <dl className="agent-summary">
      <div><dt>跟踪任务</dt><dd>{active.length}</dd></div>
      <div><dt>新证据待复核</dt><dd>{active.filter(r => r.state === 'changed').length}</dd></div>
      {usage && <>
        <div><dt>今日模型估算 · {usage.sharedCalls} 次</dt><dd>{usd(usage.sharedEstimatedUsd)}</dd></div>
        <div><dt>其中自动研判 · {usage.calls} 次</dt><dd>{usd(usage.estimatedUsd)}</dd></div>
        <div><dt>本月模型估算</dt><dd>{usd(usage.sharedMonthUsd)}</dd></div>
        <div><dt>今日 Token · 输入 / 输出</dt><dd>
          {usage.sharedInputTokens?.toLocaleString('zh-CN') ?? '—'} / {usage.sharedOutputTokens?.toLocaleString('zh-CN') ?? '—'}
        </dd></div>
      </>}
    </dl>
    {usage && <div className="signal-meta">
      {usage.gatewayReachable != null && <span>网关端口 · {usage.gatewayReachable ? '可连接' : '未连接'}</span>}
      <span>{usage.perCallUsd === null ? '单次不限额' : '单次上限 ' + usd(usage.perCallUsd)}</span>
      <span>{usage.sharedLimitUsd === null ? '每日不限额' : '每日上限 ' + usd(usage.sharedLimitUsd)}</span>
      <span>{usage.sharedMonthLimitUsd == null ? '每月不限额' : '每月上限 ' + usd(usage.sharedMonthLimitUsd)}</span>
      {usage.sharedUnpriced > 0 && <span>今日另有 {usage.sharedUnpriced} 次费用未知</span>}
      {usage.incompleteTokens > 0 && <span>有 {usage.incompleteTokens} 次 Token 记录不完整</span>}
      <Link className="signal-link" to="/workspace/claude#claude-costs">费用明细与可选上限 →</Link>
    </div>}
    {weekly && <WeeklyBrief event={weekly} overview active={active.find(m => m.reportId === weekly.result?.id)} />}
    <ToolActivity data={data} />
    <SharedEvidence active={active} />
    <AgentExposure data={data} />
    <AgentPlan data={data} active={active} paused={paused} localOnly={!!localOnly} />
    {active.map(row => <Study key={row.reportId} row={row} paused={paused} now={data.now}
      event={data.events.find(e => e.id === row.eventId)} />)}
    {!active.length && <p className="signal-quiet">暂无跟踪中的研究任务。出现可交叉核对的重点预警时，Claude Code 会按设置自动取证并选择下次复核指标。</p>}
    {other.length > 0 && <details className="agent-history"><summary>研究历史 · {other.length} 轮</summary>
      {other.map(row => <Study key={row.reportId} successor={successor(row)} row={row} paused={paused} now={data.now} />)}
    </details>}
    <p className="signal-caption">显示最近一百轮及此前仍在跟踪的任务。跟踪条件由模型选定，指标变化只触发复核。结果仍需核对公开原文。费用按 UTC 汇总。累计账本将每次估算向上取整至百万分之一美元，原始估算见研报回执。实际费用以网关账单为准。</p>
  </div>;
}
