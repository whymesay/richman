import { useEffect, useRef, useState } from 'react';
import { Link } from 'react-router';
import { UtcTime } from '../shared/display';
import { RefreshNotice, usePageRefresh } from '../shared/pageRefresh';
import { StatePanel } from '../shared/states';
import { Notice } from '../shared/surfaces';
import { agentTaskEventsPath, cancelAgentTask, loadAgentMonitor, readAgentTask, retryAgentTask, taskAnswerPath } from './api';
import type { AgentTaskMonitor, AgentTaskResult } from './contract';
import { Claims, EvidenceLinks, Panel } from './ui';
import { useWorkspaceEvidence } from './WorkspaceEvidence';

const statusLabel: Record<AgentTaskResult['status'], string> = {
  queued: '排队中', running: '执行中', completed: '已完成', failed: '执行失败', needs_review: '待人工复核', cancelled: '已取消',
};

function activeTask(task: AgentTaskResult) {
  return task.status === 'queued' || task.status === 'running';
}

function retryable(task: AgentTaskResult) {
  return task.status === 'failed' || task.status === 'needs_review' || task.status === 'cancelled';
}

export function AgentQueuePanel({ initial }: { initial: AgentTaskMonitor | null }) {
  const [adminToken, setAdminToken] = useState('');
  const [retrying, setRetrying] = useState<string | null>(null);
  const [retryError, setRetryError] = useState<string | null>(null);
  const [expanded, setExpanded] = useState(false);
  const [retried, setRetried] = useState<{ previous: AgentTaskMonitor; result: AgentTaskResult }>();
  const refresh = usePageRefresh(initial, (_, signal) => loadAgentMonitor(signal),
    data => data?.metrics.queued || data?.metrics.running ? 5000 : 30_000);
  const monitor = refresh.data;
  async function retry(id: string) {
    if (retrying || !monitor) return;
    setRetrying(id);
    setRetryError(null);
    try {
      const result = await retryAgentTask(id, adminToken);
      setRetried({ previous: monitor, result });
      setAdminToken('');
      refresh.retry();
    } catch (error) {
      const code = error instanceof Error ? error.message : '';
      setRetryError(code === 'agent_admin_required' ? '请核对管理员令牌。' :
        code === 'agent_task_not_retryable' ? '任务状态已变更，请核对最新队列。' : '重新排队失败，请稍后重试。');
      if (code === 'agent_task_not_retryable') refresh.retry();
    } finally {
      setRetrying(null);
    }
  }
  const metrics = monitor?.metrics;
  const tasks = (monitor?.tasks ?? []).map(row =>
    retried?.previous === monitor && row.id === retried.result.id ? retried.result : row);
  const visible = expanded ? tasks : tasks.slice(0, 8);
  return <section id="analysis-queue" tabIndex={-1} aria-label="自主分析队列">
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
          <span>排队 {metrics.queued}</span><span>失败 {metrics.failed}</span><span>待复核 {metrics.needsReview}</span>
          <span>完成 {metrics.completed}</span><span>已取消 {metrics.cancelled}</span><span>工作进程 {metrics.activeWorkers}</span>
          {metrics.oldestQueuedAt && <span>最早排队 <UtcTime value={metrics.oldestQueuedAt} /></span>}
          {metrics.nextRetryAt && <span>下次重试 <UtcTime value={metrics.nextRetryAt} /></span>}
          <span>更新 <UtcTime value={metrics.updatedAt} seconds /></span>
        </div>
        {retryError && <Notice tone="warning">{retryError}</Notice>}
        {visible.some(retryable) && <label className="research-field agent-admin-token"><span>管理员令牌（仅在已配置时填写）</span>
          <input type="password" autoComplete="off" value={adminToken} onChange={event => setAdminToken(event.currentTarget.value)} />
        </label>}
        {visible.length ? <ul className="research-list">{visible.map(task => <li className="research-list-item" key={task.id}>
          <div className="research-row-title">
            <Link className="text-link" to={taskAnswerPath(task.id)}>{task.question}</Link>
            <span className="research-tag">{statusLabel[task.status]}</span>
          </div>
          <p className="research-meta"><span>优先级 {task.priority}</span><span>尝试 {task.attempts}</span>
            <span>工具 {task.toolCalls}</span><span><UtcTime value={task.createdAt} /></span>
            {task.nextRetryAt && <span>下次重试 <UtcTime value={task.nextRetryAt} /></span>}
          </p>
          {retryable(task) && <button className="secondary-button" type="button" disabled={!!retrying || refresh.paused}
            onClick={() => void retry(task.id)}>{retrying === task.id ? '正在重新排队…' : '管理员重试'}</button>}
        </li>)}</ul> : <StatePanel layout="compact" title="暂无自主分析任务" />}
        {tasks.length > 8 && <button type="button" className="text-link" onClick={() => setExpanded(!expanded)}
          aria-expanded={expanded}>{expanded ? '收起队列' : `展开最近 ${tasks.length} 条任务`}</button>}
      </>}
    </Panel>
  </section>;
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
  return <>
    <Panel title={reading?.headline ?? '自主分析任务'} action={<span className="workspace-task-actions">
      <span className="research-tag" role="status">{statusLabel[task.status]}</span>
      {activeTask(task) && <button type="button" className="button-quiet" onClick={cancel} disabled={cancelling}>
        {cancelling ? '正在取消…' : '取消任务'}
      </button>}
    </span>}>
      <div className="research-origin"><p>{task.question}</p>
        <p className="research-meta"><span>模型 {task.model ?? '—'}</span><span>轮次 {task.rounds}</span><span>工具调用 {task.toolCalls}</span>
          <span>保存于 <UtcTime value={task.createdAt} /></span>
          {task.nextRetryAt && <span>下次重试 <UtcTime value={task.nextRetryAt} /></span>}
        </p>
      </div>
      {poll && !refresh.failed && <p className="research-muted">任务推送中断，正在定时读取进度。</p>}
      <RefreshNotice subject="任务进度" refresh={refresh} />
      {cancelError && activeTask(task) && <Notice tone="warning">取消结果未确认，请核对最新状态后重试。</Notice>}
      {reading && <>
        {([['核心判断', reading.summary], ['风险与反例', reading.risks],
          ['下一步核查', reading.nextChecks], ['待验证判断', reading.pendingJudgments]] as const)
          .map(([title, items]) => items && items.length > 0 && <section className="research-subsection" key={title}>
            <h3>{title}</h3><Claims items={items} evidence={task.evidence} evidenceLink={evidenceLink} />
          </section>)}
      </>}
      <section className="research-subsection"><h3>工具轨迹</h3>
        {task.steps.length ? <ol className="research-list">{task.steps.map((step, index) =>
          <li className="research-list-item" key={`${step.round}-${step.tool}-${index}`}>
            <strong>第 {step.round} 轮 · {step.tool}</strong>
            <p className="research-muted">{step.status === 'ok' ? '成功' : `失败 · ${step.error ?? '未知错误'}`} · {step.durationMs} ms
              <EvidenceLinks ids={step.evidenceIds} evidence={task.evidence} evidenceLink={evidenceLink} /></p>
          </li>)}</ol> : <p className="research-muted">暂无工具调用。</p>}
      </section>
      {task.evidence.length > 0 && <section className="research-subsection"><h3>证据目录</h3><ul className="research-list">
        {task.evidence.map(item => <li className="research-list-item" key={item.id}>
          <Link className="text-link" {...evidenceLink(item.id)}>{item.title}</Link>
          <span className="research-meta">{item.source} · {item.eventDate ?? item.observedAt?.slice(0, 10) ?? '日期未收录'}</span>
        </li>)}
      </ul></section>}
      {task.limitations.map((item, index) => <p className="research-note" key={index}>{item}</p>)}
      {retryable(task) && <Link className="text-link" to="/agents#analysis-queue">查看队列与重试选项 →</Link>}
    </Panel>
    {dialog}
  </>;
}
