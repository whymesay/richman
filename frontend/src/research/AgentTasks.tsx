import { useEffect, useRef, useState } from 'react';
import { Link, useLocation } from 'react-router';
import { FixtureBadge, UtcTime } from '../shared/display';
import { RefreshNotice, usePageRefresh } from '../shared/pageRefresh';
import { StatePanel } from '../shared/states';
import { Notice } from '../shared/surfaces';
import { loadAgentMonitor, readAgentTask, taskAnswerPath } from './api';
import { agentTaskEventsPath, cancelAgentTask, retryAgentTask } from './agents/api';
import type { AgentModelCall, AgentTaskMonitor, AgentTaskResult, Claim, Reading, Report } from './contract';
import { reportPath } from './researchActions';
import { Claims, EvidenceLinks, EvidenceNumbers, MethodLabel, Panel, evidenceValue, periodLabel, type EvidenceLinkFor } from './ui';
import { useWorkspaceEvidence } from './WorkspaceEvidence';
import { StepWebSources } from './AgentWebSources';
import { AutomationPanel, CitedValues, InvestigationTrail, TopicDirectory } from './AgentAutomation';
import { agentTopicLabel, callLabel, canExportTask, citedRetest, directions, evidenceNumbers, exportTask, retestQuestion, statusLabel, taskStatusLabel, toolName, toolStatus, verdictLabel } from './agentRecord';

function activeTask(task: AgentTaskResult) {
  return task.status === 'queued' || task.status === 'running';
}

function retryable(task: AgentTaskResult) {
  return !task.retryBlocked && (task.status === 'failed' || task.status === 'needs_review' || task.status === 'cancelled');
}

function RetryNotice({ task }: { task: AgentTaskResult }) {
  if (!task.retryBlocked) return null;
  if (task.retryBlocked === 'expired') return <p className="research-note">
    原报告已超过 48 小时，无法重试。自动研究会根据新报告重新筛选这个主题。
  </p>;
  return <p className="research-note">{task.retryBlocked === 'superseded'
    ? '该主题已有后续任务，请在主题进展中查看最新记录。'
    : '归档内容与任务记录不符。已保留原始数据并隔离此任务，请检查本机归档。'}</p>;
}

const tokenCount = new Intl.NumberFormat('zh-CN');
const usd = new Intl.NumberFormat('zh-CN', { style: 'currency', currency: 'USD', maximumFractionDigits: 6 });

function ModelReceipts({ calls }: { calls: AgentModelCall[] }) {
  if (!calls?.length) return null;
  const reported = calls.filter(row => row.inputTokens != null && row.outputTokens != null).length;
  const elapsed = calls.reduce((sum, row) => sum + row.durationMs, 0);
  const tokens = (n: number | null) => n == null ? '未报告' : tokenCount.format(n);
  return <details className="research-details">
    <summary>模型调用 · {calls.length} 次 · 共 {(elapsed / 1000).toFixed(1)} 秒</summary>
    <p className="research-muted">含重试记录。{reported} 次报告了输入和输出 Token，用量和费用按服务回执展示。</p>
    <ol className="research-list agent-model-calls">{calls.map(row => <li key={row.attempt + '-' + row.round}
      className="research-list-item">
      <strong>尝试 {row.attempt} · 第 {row.round} 轮 · {row.phase === 'challenge' ? '反证复核' : '调查'}</strong>
      <span>{callLabel[row.outcome]}{row.httpStatus ? ' · HTTP ' + row.httpStatus : ''}</span>
      <p className="research-meta"><UtcTime value={row.startedAt} seconds /><span>{row.durationMs} ms</span>
        {row.requestedModel && <span>请求模型 {row.requestedModel}</span>}
        <span>返回模型 {row.reportedModel ?? '未报告'}</span></p>
      <p className="research-meta"><span>输入 {tokens(row.inputTokens)}</span><span>输出 {tokens(row.outputTokens)}</span>
        {row.cacheReadTokens != null && <span>缓存读取 {tokens(row.cacheReadTokens)}</span>}
        {row.cacheWriteTokens != null && <span>缓存写入 {tokens(row.cacheWriteTokens)}</span>}
        {row.estimatedUsd != null && <span>估算 {usd.format(row.estimatedUsd)}</span>}</p>
    </li>)}</ol>
  </details>;
}

function ToolTrace({ task, evidenceLink }: { task: AgentTaskResult; evidenceLink: EvidenceLinkFor }) {
  const byId = new Map(task.evidence.map(row => [row.id, row]));
  const links = (ids: string[]) => <EvidenceLinks ids={ids} evidence={task.evidence} evidenceLink={evidenceLink} />;
  return <details className="research-details" open={activeTask(task) || task.waitingForEvidence}>
    <summary>工具轨迹 · {task.rounds} 轮 · {task.toolCalls} 次调用</summary>
    {task.steps.length ? <ol className="research-list">{task.steps.map((step, index) => {
      const inputs = new Set(step.evidenceIds.flatMap(id => byId.get(id)?.calculation?.inputEvidenceIds ?? []));
      const raw = step.evidenceIds.filter(id => inputs.has(id));
      const split = raw.length > 5;
      const source = task.origin?.recovery?.tool === step.tool ? '自动补证' : '程序核对';
      return <li className="research-list-item" key={`${step.round}-${step.tool}-${index}`}>
        <strong title={step.tool}>第 {step.round} 轮 · {toolName(step.tool)}
          {step.requestedBy === 'system' && ' · ' + source}</strong>
        {step.arguments && Object.keys(step.arguments).length > 0 && <p className="research-muted">
          {Object.entries(step.arguments).map(([name, value]) => name + ' = ' + JSON.stringify(value)).join(' · ')}
        </p>}
        <p className="research-muted" title={step.error ?? undefined}>{toolStatus(step)} · {step.durationMs} ms
          {links(split ? step.evidenceIds.filter(id => !inputs.has(id)) : step.evidenceIds)}</p>
        <StepWebSources step={step} />
        {split && <details className="research-details">
          <summary>查看计算输入 · {raw.length} 条</summary>{links(raw)}
        </details>}
      </li>;
    })}</ol> : <p className="research-muted">暂无工具调用。</p>}
  </details>;
}

type ReportPreview = { report: Report | null; reportId?: string; reportName: string };

function retestNote(task: AgentTaskResult, claim: Claim, evidenceLink: EvidenceLinkFor) {
  const check = citedRetest(task, claim);
  if (!check?.observedEvidenceId) return null;
  const source = taskAnswerPath(check.sourceTaskId) + '#evidence=' + encodeURIComponent(check.sourceEvidenceId);
  const format = (value: number | null) => evidenceValue({ kind: 'calculation', value, unit: check.unit });
  return <span className="agent-retest-note" role="group" aria-label="同口径复测">
    <span>{check.title} · <span className="agent-retest-answer">{retestQuestion(check)}</span></span>
    <Link className="text-link" to={source}>登记 {check.eventDate}　{format(check.value)}</Link>
    <Link className="text-link" {...evidenceLink(check.observedEvidenceId)}>本次 {check.observedDate}　{format(check.observedValue)}</Link>
  </span>;
}

function Highlights({ reading, task, report }: { reading: Reading; task?: AgentTaskResult; report?: Report }) {
  const evidenceLink = task && ((id: string) => ({ to: taskAnswerPath(task.id) + '#evidence=' + encodeURIComponent(id) }));
  const points = [
    ['关键依据', reading.summary.slice(0, 2)], ['主要风险', reading.risks.slice(0, 1)],
    ['下一步', reading.nextChecks.slice(0, 1)],
  ] as const;
  const long = points.flatMap(([, items]) => items).reduce((size, item) => size + item.text.length, 0) > 260;
  const details = (
    <dl className="agent-highlights">
      {points.map(([label, items]) => items.length > 0 &&
        <div key={label}><dt>{label}</dt><dd><Claims items={items} evidence={task?.evidence ?? report?.evidence ?? []}
          reportId={report?.id} evidenceLink={evidenceLink}
          annotation={task && evidenceLink && (row => retestNote(task, row, evidenceLink))} /></dd></div>)}
    </dl>
  );
  return <EvidenceNumbers.Provider value={task ? evidenceNumbers(task) : null}>
    <h3>{reading.headline}</h3>
    {task?.origin && evidenceLink && <CitedValues task={task} compact evidenceLink={evidenceLink} />}
    {!reading.summary.length && <p className="research-muted">这份报告没有可引用的判断依据。</p>}
    {long ? <details className="research-details"><summary>展开研究要点与引用</summary>{details}</details> : details}
  </EvidenceNumbers.Provider>;
}

function LatestFindings({ task, report, reportId, reportName }: ReportPreview & { task?: AgentTaskResult }) {
  return <section id="latest-findings" tabIndex={-1} className="research-panel agent-results" aria-label="最新研究结论">
    <div className="research-panel-heading">
      <h2>最新研究结论</h2>
      <div className="research-actions">
        <Link className="text-link" to="/history">研究历史</Link>
        <Link className="text-link" to="#monitor-settings">管理任务 ↓</Link>
      </div>
    </div>
    <div className="agent-findings">
      {task?.reading && <article key={task.id}>
        <div className="research-meta"><strong>{task.origin ? '持续自主研究' : '自主分析'}</strong>
          {task.tracking && <span>{verdictLabel[task.tracking.verdict]}</span>}<span>{task.model}</span>
          {task.evidence.some(item => item.source === 'demo') && <FixtureBadge />}
          <UtcTime value={task.createdAt} /></div>
        {!task.origin && <p className="agent-question">{task.question}</p>}
        <Highlights reading={task.reading} task={task} />
        <Link className="text-link" to={taskAnswerPath(task.id)}>查看完整分析与证据 →</Link>
      </article>}
      {report && <article key={report.id}>
        <div className="research-meta"><strong>{periodLabel[report.period]}报告</strong><span>{reportName}</span>
          <MethodLabel method={report.method} />
          {(report.marks.some(mark => mark.source === 'demo') || report.evidence.some(item => item.source === 'demo')) && <FixtureBadge />}
          <UtcTime value={report.createdAt} /></div>
        <Highlights reading={report.reading} report={report} />
        <Link className="text-link" to={reportPath(report.id)}>查看完整报告 →</Link>
      </article>}
      {!report && reportId && <Notice tone="warning">暂时无法读取报告摘要。<Link className="text-link" to={reportPath(reportId)}>打开原报告</Link></Notice>}
      {!task && !reportId && <p className="research-muted">暂无可展示的研究结论。可在下方设置并运行任务，或到
        <Link className="text-link" to="/workspace">研究工作台</Link>发起自主分析。</p>}
    </div>
  </section>;
}

function useTaskRetry(onChange: (task: AgentTaskResult) => void) {
  const [adminToken, setAdminToken] = useState('');
  const [retrying, setRetrying] = useState<string | null>(null);
  const [retryError, setRetryError] = useState<string | null>(null);
  const pending = useRef<AbortController | null>(null);
  useEffect(() => () => pending.current?.abort(), []);
  async function retry(id: string) {
    if (pending.current) return;
    const controller = new AbortController();
    pending.current = controller;
    const signal = AbortSignal.any([controller.signal, AbortSignal.timeout(15_000)]);
    setRetrying(id);
    setRetryError(null);
    try {
      const result = await retryAgentTask(id, adminToken, signal);
      if (controller.signal.aborted) return;
      setAdminToken('');
      onChange(result);
    } catch (error) {
      if (controller.signal.aborted) return;
      const code = error instanceof Error ? error.message : '';
      setRetryError(code === 'agent_admin_required' ? '请核对管理员令牌。' :
        code === 'agent_task_not_retryable' ? '任务状态已变更，请核对最新记录。' : '未能确认重新排队结果，请刷新后核对。');
      if (code === 'agent_task_not_retryable') {
        const current = await readAgentTask(id, signal).catch(() => null);
        if (current && !controller.signal.aborted) onChange(current);
      }
    } finally {
      pending.current = null;
      if (!controller.signal.aborted) setRetrying(null);
    }
  }
  const controls = <>
    {retryError && <Notice tone="warning">{retryError}</Notice>}
    <label className="research-field agent-admin-token"><span>管理员令牌（仅在已配置时填写）</span>
      <input type="password" autoComplete="off" value={adminToken} onChange={event => setAdminToken(event.target.value)} />
    </label>
  </>;
  return { retry, retrying, controls };
}

export function AgentQueuePanel({ initial, showResults, ...preview }: ReportPreview & { initial: AgentTaskMonitor | null; showResults: boolean }) {
  const { hash, search } = useLocation();
  const [expanded, setExpanded] = useState(false);
  const [retried, setRetried] = useState<{ previous: AgentTaskMonitor; result: AgentTaskResult }>();
  const refresh = usePageRefresh(initial, (_, signal) => loadAgentMonitor(signal, search),
    data => data?.metrics.queued || data?.metrics.running ? 5000 : 30_000);
  const monitor = refresh.data;
  const { retry, retrying, controls } = useTaskRetry(result => {
    if (monitor) setRetried({ previous: monitor, result });
    void refresh.retry();
  });
  const metrics = monitor?.metrics;
  const tasks = (monitor?.tasks ?? []).map(row =>
    retried?.previous === monitor && row.id === retried.result.id ? retried.result : row);
  const visible = expanded ? tasks : tasks.slice(0, 8);
  const reportScope = monitor?.topics?.reportId;
  const latest = monitor?.compact
    ? monitor.latestFinding ?? undefined
    : tasks.find(task => task.status === 'completed' && task.reading?.summary.length);
  const [queueOpen, setQueueOpen] = useState(hash === '#analysis-queue' || !initial);
  useEffect(() => {
    if (hash === '#analysis-queue' || refresh.failed) setQueueOpen(true);
  }, [hash, refresh.failed]);
  return <>
    {showResults && !reportScope && <LatestFindings task={latest} {...preview} />}
    {showResults && reportScope && monitor?.topics && <TopicDirectory topics={monitor.topics} />}
    {showResults && monitor?.automation && <AutomationPanel status={monitor.automation} quality={monitor.quality} reload={refresh.retry}
      onSave={automation => refresh.update(current => current && { ...current, automation })} />}
    {showResults && !reportScope && monitor?.topics && <TopicDirectory topics={monitor.topics} />}
    <section id="analysis-queue" tabIndex={-1} aria-label="自主分析队列">
      <details className="research-details agent-queue" open={queueOpen} onToggle={event => setQueueOpen(event.currentTarget.open)}>
        <summary>自主分析队列{metrics && <span>执行中 {metrics.running} · 排队 {metrics.queued} · 已完成 {metrics.completed}
          {!!metrics.needsReview && ` · 未发布（复核或补证） ${metrics.needsReview}`}{!!metrics.failed && ` · 失败 ${metrics.failed}`}</span>}</summary>
        <Panel title="自主分析队列" action={<div className="research-actions">
          {metrics && <span className="research-tag" data-tone={metrics.running ? undefined : 'quiet'}>
            {metrics.running} / {metrics.concurrency} 执行中
          </span>}
          <button type="button" className="text-link" disabled={refresh.paused || refresh.retrying || !!retrying}
            onClick={refresh.retry}>{refresh.retrying ? '刷新中…' : '刷新队列'}</button>
          <Link className="text-link" to="/workspace">研究工作台 →</Link>
        </div>}>
          <RefreshNotice subject="自主分析队列" refresh={refresh} />
          {!metrics ? <Notice tone="warning">暂时无法读取分析队列，可重新刷新队列。</Notice> : <>
            <div className="research-meta agent-queue-metrics">
              <span>排队 {metrics.queued}</span><span>失败 {metrics.failed}</span><span>未发布（复核或补证） {metrics.needsReview}</span>
              <span>完成 {metrics.completed}</span><span>已取消 {metrics.cancelled}</span><span>工作进程 {metrics.activeWorkers}</span>
              {metrics.oldestQueuedAt && <span>最早排队 <UtcTime value={metrics.oldestQueuedAt} /></span>}
              {metrics.nextRetryAt && <span>下次重试 <UtcTime value={metrics.nextRetryAt} /></span>}
              <span>更新 <UtcTime value={metrics.updatedAt} seconds /></span>
            </div>
            {visible.some(retryable) && controls}
            {visible.length ? <ul className="research-list">{visible.map(task => <li className="research-list-item" key={task.id}>
              <div className="research-row-title">
                <Link className="text-link" to={taskAnswerPath(task.id)}>{task.question}</Link>
                <span className="research-tag">{taskStatusLabel(task)}</span>
              </div>
              {task.status === 'completed' && <p className="agent-queue-result">
                {task.reading?.summary.length ? task.reading.headline : '本次未形成有引用的结论。'}
              </p>}
              <p className="research-meta">
                {task.origin && <span title={task.origin.topic}>{task.origin.previousTaskId ? '自动复核' : '自主选题'} · {agentTopicLabel(task.origin.topic)}</span>}
                {task.tracking && <span>{verdictLabel[task.tracking.verdict]}</span>}
                <span>优先级 {task.priority}</span><span>尝试 {task.attempts}</span>
                <span>工具 {task.toolCalls}</span><span><UtcTime value={task.createdAt} /></span>
                {task.nextRetryAt && <span>下次重试 <UtcTime value={task.nextRetryAt} /></span>}
              </p>
              <RetryNotice task={task} />
              {retryable(task) && <button className="secondary-button" type="button" disabled={!!retrying || refresh.paused}
                onClick={() => void retry(task.id)}>{retrying === task.id ? '正在重新排队…' : '管理员重试'}</button>}
            </li>)}</ul> : <StatePanel layout="compact" title="暂无自主分析任务" />}
            {tasks.length > 8 && <button type="button" className="text-link" onClick={() => setExpanded(!expanded)}
              aria-expanded={expanded}>{expanded ? '收起队列' : `展开最近 ${tasks.length} 条任务`}</button>}
          </>}
        </Panel>
      </details>
    </section>
  </>;
}

function useTaskUpdates(result: AgentTaskResult) {
  const [snapshot, setSnapshot] = useState(result);
  const [poll, setPoll] = useState(false);
  const refresh = usePageRefresh(snapshot, (current, signal) => readAgentTask(current.id, signal),
    task => !activeTask(task) ? 0 : poll ? 5000 : null, poll ? result.id : undefined);
  const active = activeTask(refresh.data);
  useEffect(() => {
    setSnapshot(result);
    setPoll(false);
  }, [result]);
  useEffect(() => {
    if (!active || poll) return;
    let stream: EventSource | undefined;
    let timer: number | undefined;
    function close() {
      window.clearTimeout(timer);
      stream?.close();
      stream = undefined;
    }
    function fallback() {
      close();
      setPoll(true);
    }
    function connect() {
      close();
      if (document.hidden) return;
      if (typeof EventSource === 'undefined') return fallback();
      const source = new EventSource(agentTaskEventsPath(result.id));
      stream = source;
      timer = window.setTimeout(fallback, 15_000);
      source.onerror = () => { if (source === stream) fallback(); };
      // The server names every SSE event after its task status.
      for (const status of Object.keys(statusLabel)) {
        source.addEventListener(status, event => {
          if (source !== stream) return;
          try {
            const next = JSON.parse((event as MessageEvent).data) as AgentTaskResult;
            if (next.id !== result.id || next.status !== status || !Array.isArray(next.steps)
              || !Array.isArray(next.evidence) || !Array.isArray(next.limitations)) return fallback();
            window.clearTimeout(timer);
            setSnapshot(current => activeTask(current) ? next : current);
            if (!activeTask(next)) close();
            else timer = window.setTimeout(fallback, 45_000);
          } catch { fallback(); }
        });
      }
    }
    connect();
    document.addEventListener('visibilitychange', connect);
    return () => {
      close();
      document.removeEventListener('visibilitychange', connect);
    };
  }, [result.id, active, poll]);
  return { refresh, poll: active && poll, setSnapshot };
}

export function AgentTaskAnswer({ result }: { result: AgentTaskResult }) {
  const { refresh, poll, setSnapshot } = useTaskUpdates(result);
  const task = refresh.data;
  const { reading } = task;
  const { retry, retrying, controls } = useTaskRetry(setSnapshot);
  const { evidenceLink, dialog } = useWorkspaceEvidence(task, true);
  const [cancelError, setCancelError] = useState(false);
  const [cancelling, setCancelling] = useState(false);
  const request = useRef<AbortController | null>(null);
  useEffect(() => () => request.current?.abort(), []);
  async function cancel() {
    const controller = new AbortController();
    request.current = controller;
    setCancelling(true);
    setCancelError(false);
    try {
      const next = await cancelAgentTask(task.id, AbortSignal.any([controller.signal, AbortSignal.timeout(15_000)]));
      if (next.id !== task.id || activeTask(next)) throw new Error('cancel_not_confirmed');
      if (!controller.signal.aborted) setSnapshot(next);
    } catch {
      if (!controller.signal.aborted) setCancelError(true);
    } finally {
      if (!controller.signal.aborted) setCancelling(false);
    }
  }
  const numbers = evidenceNumbers(task);
  return <EvidenceNumbers.Provider value={numbers}>
    <Panel title={task.status === 'completed' ? '研究结论' : '自主分析任务'} action={<span className="workspace-task-actions">
      {task.evidence.some(item => item.source === 'demo') && <FixtureBadge />}
      <span className="research-tag" role="status">{taskStatusLabel(task)}</span>
      {canExportTask(task) && <button type="button" className="button-quiet"
        onClick={() => exportTask(task)}>导出研究记录</button>}
      {activeTask(task) && <button type="button" className="button-quiet" onClick={cancel} disabled={cancelling}>
        {cancelling ? '正在取消…' : '取消任务'}
      </button>}
    </span>}>
      <div className="agent-answer"><p className="agent-question">{task.question}</p>
        {task.status === 'completed' && <h3>{reading?.summary.length ? reading.headline : '本次未形成有引用的结论。'}</h3>}
        <p className="research-meta"><span>模型 {task.model ?? '—'}</span>
          <span>保存于 <UtcTime value={task.createdAt} /></span>
          {task.attempts > 1 && <span>累计尝试 {task.attempts} 次</span>}
          {!!task.automaticRetries && <span>本轮自动重试 {task.automaticRetries} 次</span>}
          {task.nextRetryAt && <span>下次重试 <UtcTime value={task.nextRetryAt} /></span>}
        </p>
      </div>
      {!!task.archiveCorrections?.length && <section className="research-subsection" aria-label="归档复算">
        <h3>按原始证据复算</h3>
        <p className="research-muted">以下仅核对所引收盘数据。原文中的报道和其他判断仍需单独核实。</p>
        <ul className="research-claims">{task.archiveCorrections.map((row, index) => <li key={index}>
          <span className="research-meta">{row.locations.join('、')} · {{
            drawdown: '可行的核查条件', price_window: '价格对照', insufficient: '对照不足',
          }[row.kind]}</span>
          <span className="research-claim-copy">{row.text}
            <EvidenceLinks ids={row.evidenceIds} evidence={task.evidence} evidenceLink={evidenceLink} />
          </span>
        </li>)}</ul>
      </section>}
      {!!task.archiveWarnings?.length && <Notice tone="warning">
        <strong>按现行规则复查 · 保留原文</strong>
        {task.archiveWarnings.map(note => <p key={note}>{note}</p>)}
      </Notice>}
      <InvestigationTrail task={task} evidenceLink={evidenceLink} />
      {task.origin && <CitedValues task={task} evidenceLink={evidenceLink} />}
      {poll && !refresh.failed && <p className="research-muted">任务推送中断，正在定时读取进度。</p>}
      <RefreshNotice subject="任务进度" refresh={refresh} />
      {cancelError && activeTask(task) && <Notice tone="warning">取消结果未确认，请核对最新状态后重试。</Notice>}
      {reading && <>
        {([['关键依据', reading.summary], ['风险与反例', reading.risks],
          ['下一步核查', reading.nextChecks], ['待验证判断', reading.pendingJudgments]] as const)
          .map(([title, items]) => items && items.length > 0 && <section className="research-subsection" key={title}>
            <h3>{title}</h3><Claims items={items} evidence={task.evidence} evidenceLink={evidenceLink}
              annotation={row => retestNote(task, row, evidenceLink)} />
          </section>)}
      </>}
      {task.limitations.map((item, index) => <p className="research-note" key={index}>{item}</p>)}
      {!!task.reviews?.length && <details className="research-details" open={task.status === 'needs_review' || activeTask(task)}>
        <summary>质量检查 · {task.reviews.length} 次</summary>
        <ol className="research-list agent-checks">{task.reviews.map((check, index) => <li key={index}>
          <span className="research-meta">第 {check.round} 轮</span>
          <span className="research-tag" data-tone={check.outcome === 'revise' || check.outcome === 'insufficient' ? 'warn' : undefined}>
            {{ revise: '要求修正', draft: '形成初稿', verified: '校验通过', insufficient: '未通过' }[check.outcome]}
          </span><span>{check.detail}
            {!!check.directionChecks?.length && <span className="agent-direction-checks">
              {check.directionChecks.map(row => {
                const item = task.evidence.find(evidence => evidence.id === row.evidenceId);
                return item && <Link key={item.id} className="text-link" {...evidenceLink(item.id)}>
                  <span>E{numbers.get(item.id)} · {item.title}</span>
                  <span>{evidenceValue(item)} {directions[row.direction]} {row.referenceValue}{item.unit === '倍' ? ' 倍' : ''}</span>
                </Link>;
              })}
            </span>}
          </span>
        </li>)}</ol>
      </details>}
      <ModelReceipts calls={task.modelCalls} />
      <ToolTrace task={task} evidenceLink={evidenceLink} />
      {task.evidence.length > 0 && <details className="research-details"><summary>证据目录 · {task.evidence.length} 条</summary><ul className="research-list">
        {task.evidence.map(item => <li className="research-list-item" key={item.id}>
          <Link className="text-link" {...evidenceLink(item.id)}>E{numbers.get(item.id)} · {item.title}</Link>
          <span className="research-meta">{item.source} · {item.eventDate ?? item.observedAt?.slice(0, 10) ?? '日期未收录'}</span>
        </li>)}
      </ul></details>}
      <RetryNotice task={task} />
      {retryable(task) && <div className="research-subsection">
        {controls}
        <div className="research-actions">
          <button className="secondary-button" type="button" disabled={!!retrying} onClick={() => void retry(task.id)}>
            {retrying ? '正在重新排队…' : '管理员重试'}
          </button>
          <Link className="text-link" to="/agents#analysis-queue">查看队列</Link>
        </div>
      </div>}
    </Panel>
    {dialog}
  </EvidenceNumbers.Provider>;
}
