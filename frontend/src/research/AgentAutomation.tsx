import { useContext, useEffect, useRef, useState } from 'react';
import { Activity, ArrowRight, Pause, Play } from 'lucide-react';
import { Link, useLocation } from 'react-router';
import { WebSources } from './AgentWebSources';
import { sourceLabel } from '../shared/sourceLabel';
import { UtcTime } from '../shared/display';
import { newsArchivePath } from '../shared/newsArchive';
import { Notice } from '../shared/surfaces';
import { taskAnswerPath } from './api';
import { probeAgent, updateAgentAutomation } from './agents/api';
import type {
  AgentAutomationPolicy, AgentAutomationStatus, AgentOutcomeWindow, AgentProbeResult, AgentSourceCheck,
  AgentFollowUp, AgentQualityIssue, AgentRunQuality, AgentTaskResult, AgentTopicFilter, AgentTopicPage,
} from './contract';
import { EvidenceNumbers, evidenceValue, modelIssueLabel, type EvidenceLinkFor } from './ui';
import { agentTopicLabel, conditionPeriod, conditionResults, directions, eventState, macroComparisonNote, macroRevision, metricBasis, metricState, quotePair, taskStatusLabel, toolName, verdictLabel, watchLabel } from './agentRecord';
import { reportPath } from './researchActions';
import { comparisonLabel, returnComparisons, signedReturn, type ReturnComparison } from './agentWindows';

const labels: Record<AgentAutomationStatus['state'], string> = {
  read_only: '归档只读', scheduler_off: '后台调度未开启', paused: '选题已暂停', model_required: '需要研究模型',
  acp_approval: '等待授权 ACP', waiting_report: '等待新报告', watching: '正在跟踪', no_evidence: '暂无有效线索',
  degraded: '调度异常，自动重试中', cooldown: '模型调用暂缓',
};

function WorkflowCheck({ status, token, disabled, clearToken, reload }: {
  status: AgentAutomationStatus; token: string; disabled: boolean; clearToken: () => void; reload: () => Promise<boolean>;
}) {
  const [result, setResult] = useState<AgentProbeResult>();
  const [problem, setProblem] = useState('');
  const [testing, setTesting] = useState(false);
  const request = useRef<AbortController | null>(null);
  useEffect(() => () => request.current?.abort(), []);
  async function start() {
    if (request.current) return;
    const controller = new AbortController();
    request.current = controller;
    setProblem('');
    setResult(undefined);
    setTesting(true);
    try {
      const report = await probeAgent(status, token, AbortSignal.any([controller.signal, AbortSignal.timeout(255_000)]));
      if (controller.signal.aborted) return;
      clearToken();
      setResult(report);
    } catch (error) {
      if (controller.signal.aborted) return;
      const code = error instanceof Error ? error.message : '';
      setProblem(code === 'agent_admin_required' ? '请核对管理员令牌。' :
        code === 'agent_probe_busy' ? '已有验收在进行。' :
        code === 'agent_probe_cooldown' ? '请等待模型服务恢复后再试。' :
        code === 'agent_automation_changed' ? '模型或授权已变化，请核对当前设置。' :
        code === 'research_local_only' ? '请通过本机地址打开终端再验收。' : '未收到完整结果，请检查后端和模型服务。');
      void reload();
    } finally {
      if (request.current === controller) request.current = null;
      if (!controller.signal.aborted) setTesting(false);
    }
  }
  function stop() {
    request.current?.abort();
    request.current = null;
    setTesting(false);
    setProblem('已停止等待，已经发出的模型请求仍可能计费。');
  }
  return <>
    <div className="research-actions agent-controls">
      <button type="button" disabled={!testing && (disabled || !!status.blockedUntil)} className="secondary-button"
        onClick={testing ? stop : () => void start()}>{testing ? '停止验收' : '验收多轮研究'}</button>
      <span className="research-muted">{testing ? '正在核对取证、引用与反证复核，最长约 4 分钟。' :
        '仅发送内置 MU 和 SPY 合成样例，最多向当前模型发起 6 次请求，可能产生费用。不会写入研究历史。'}</span>
    </div>
    {problem && <Notice tone="warning">{problem}</Notice>}
    {result && <div className="agent-trail" role="status" aria-label="多轮研究验收结果">
      <strong>{result.verified ? '流程验收通过' : '流程未通过'}</strong>
      <p className="research-meta">
        <span>模型请求 {result.calls.length} 次</span><span>工具调用 {result.toolCalls} 次</span>
        {status.reviewModel && <span>指定复核 {status.reviewModel}</span>}
        <span>返回模型 {result.calls.at(-1)?.reportedModel ?? '未报告'}</span>
      </p>
      <p className="research-meta">
        {([['标的收益与收益差引用', result.benchmarkCited], ['最大回撤引用', result.drawdownCited],
          ['反证复核', result.challengePassed]] as const).map(([name, ok]) =>
          <span className="research-tag" data-tone={ok ? undefined : 'warn'} key={name}>{name} · {ok ? '通过' : '未通过'}</span>)}
      </p>
      {result.detail}
    </div>}
  </>;
}

const qualityLabels: Record<AgentQualityIssue['reason'], string> = {
  waiting: '已登记补证', insufficient: '证据不足', invalid_reply: '回复未通过校验',
  service: '模型服务异常', review: '其他待复核', archive: '归档校验失败',
};
const countFormat = new Intl.NumberFormat('zh-CN');
const elapsed = (ms: number) => ms < 1000 ? ms + ' 毫秒' : (ms / 1000).toFixed(1) + ' 秒';

const movement = { higher: '上升', lower: '下降', unchanged: '持平' };
const sign = { higher: '为正', lower: '为负', unchanged: '为零' };
const volumeLevel = { higher: '高于均量', lower: '低于均量', unchanged: '等于均量' };

function FollowUpGroup({ items, retests }: { items: AgentFollowUp[]; retests?: boolean }) {
  if (!items.length) return null;
  const count = items.filter(row => row.result === (retests ? 'continued' : 'met')).length;
  const title = retests ? `指标复测 · ${count} 次延续，${items.length - count} 次改变`
    : `方向条件 · ${count} 次满足，${items.length - count} 次未满足`;
  return <details className="agent-follow-ups">
    <summary>{title}</summary>
    <p className="research-note">{retests
      ? '按登记时的窗口、基准与数据源复算，比较指标位于基准的哪一侧。方向延续时，幅度仍可能缩小。'
      : '将上次登记的方向条件与后续观测对照。仅统计可还原原基准的结果，排除中途更换基准的修订。'}</p>
    <ul aria-label={retests ? '近期指标复测' : '近期条件核查'}>{items.map(row => {
      const labels = !retests ? movement : row.referenceValue === 1 ? volumeLevel : sign;
      const before = labels[row.referenceDirection];
      const after = labels[row.observedDirection];
      return <li key={row.taskId}>
        <div>
          <Link className="text-link" to={taskAnswerPath(row.taskId)}>{agentTopicLabel(row.topic)} · {row.metric}</Link>
          <span className="research-meta"><UtcTime value={row.asOf} /></span>
        </div>
        <div>
          <strong data-tone={row.result === 'missed' || row.result === 'changed' ? 'warn' : undefined}>
            {row.result === 'met' || row.result === 'missed' ? conditionResults[row.result] : metricState[row.result]}
          </strong>
          <span>{retests ? `上期${before}，本期${after}` : `预期${before}，实际${after}`}</span>
        </div>
        <div>
          <Link className="text-link" to={taskAnswerPath(row.sourceTaskId) + '#evidence=' + encodeURIComponent(row.sourceEvidenceId)}>原始基准</Link>
          <Link className="text-link" to={taskAnswerPath(row.taskId) + '#evidence=' + encodeURIComponent(row.observedEvidenceId)}>本次计算</Link>
        </div>
      </li>;
    })}</ul>
  </details>;
}

const missingReason = {
  missing: '无同日读数', denied: '上游拒绝访问', rate_limit: '上游限流',
  timeout: '请求超时', invalid: '数据未通过校验', unsupported: '暂无可比渠道',
};

function feedName(source: string) {
  if (source.startsWith('web:')) return source.slice(4);
  return source.startsWith('fred:') ? 'FRED' : sourceLabel[source] ?? source;
}

const readingNumber = new Intl.NumberFormat('zh-CN', { maximumSignificantDigits: 10 });

function SourceChecks({ checks }: { checks: AgentSourceCheck[] }) {
  const matched = checks.filter(row => row.state === 'matched').length;
  const conflicts = checks.filter(row => row.state === 'conflict').length;
  const priority = { conflict: 0, unavailable: 1, unsupported: 2, matched: 3 };
  const rounded = checks.filter(row => row.state === 'unavailable' && row.search?.candidates.some(c => c.result === 'rounded')).length;
  return <details className="research-details">
    <summary>外部数据核对 · {matched} 项在容差内 · {conflicts} 项冲突 · {rounded > 0 && <>{rounded} 项仅舍入相符 · </>}{checks.length - matched - conflicts - rounded} 项仅单源</summary>
    <p className="research-note">按同日读数比较，超出容差时暂停发布并重查。补采窗口排除历史差异日。不同渠道可能共用上游，后补数据可能含修订。</p>
    <ul className="agent-source-checks" aria-label="各主题数据核对结果">
      {[...checks].sort((a, b) => priority[a.state] - priority[b.state]).map(row => (
        <li key={row.topic}>
          <div>
            <strong>{agentTopicLabel(row.topic)}</strong>
            <span className="research-tag" data-tone={row.state === 'conflict' ? 'warn' : undefined}
              data-state={row.state === 'matched' ? 'fresh' : undefined}>
              {row.state === 'matched' ? '在容差内' : row.state === 'conflict' ? '冲突'
                : row.search?.candidates.some(c => c.result === 'rounded') ? '仅舍入相符' : '仅单源'}
            </span>
          </div>
          <div>
            <span title={row.primary}>{row.sessionDate} · {feedName(row.primary)}</span>
            <b title={String(row.primaryValue)}>{readingNumber.format(row.primaryValue)} {row.unit}</b>
          </div>
          <div>
            {row.alternate && row.alternateValue != null ? <>
              <span>{feedName(row.alternate)}</span>
              <b title={String(row.alternateValue)}>{readingNumber.format(row.alternateValue)} {row.unit}</b>
            </> : <><span>{row.attempted.map(feedName).join(' / ') || '外部数据'}</span>
              <b>{row.reason && missingReason[row.reason]}</b></>}
          </div>
          <div>
            <span title={String(row.tolerance)}>容差 ±{Number(row.tolerance.toPrecision(5))} {row.unit === '%' ? '个百分点' : row.unit}</span>
            {row.comparedSessions > 0 && <span>逐日核对 {row.comparedSessions} 期 · {row.divergentDates.length} 期超差</span>}
            {!!row.divergentDates.length && <span>差异日 {row.divergentDates.join('、')}</span>}
            {row.gap === 'history' && <span>原历史不足 · 补采连续 {row.sessions} 期</span>}
          </div>
          <div><span>核对时间</span><UtcTime value={row.checkedAt} seconds /></div>
          {row.search && <WebSources search={row.search} unit={row.unit} />}
        </li>
      ))}
    </ul>
  </details>;
}

function RecentQuality({ quality }: { quality: AgentRunQuality }) {
  const { calls, challengeCalls, invalidReplies, issues, usageSamples, inputTokens, outputTokens } = quality;
  return <details className="research-details agent-quality">
    <summary>近期质量 · 最近 {quality.sampled} 项中 {quality.published} 项已发布</summary>
    <dl>
      <div><dt>修正后发布</dt><dd>{quality.revised} 项</dd></div>
      <div><dt>逐项核对方向</dt><dd>{quality.checkedDirections} 项</dd></div>
      <div><dt>模型调用</dt><dd>{calls} 次</dd></div>
      <div><dt>反证复核</dt><dd>{challengeCalls} 次</dd></div>
      <div><dt>回复不合规</dt><dd>{invalidReplies} 次</dd></div>
      <div><dt>自动重试</dt><dd>{quality.automaticRetries} 次</dd></div>
    </dl>
    <FollowUpGroup items={(quality.followUps ?? []).filter(row => row.result === 'met' || row.result === 'missed')} />
    <FollowUpGroup items={(quality.followUps ?? []).filter(row => row.result === 'continued' || row.result === 'changed')} retests />
    {quality.unverifiedFollowUps > 0 && <p className="research-note">另有 {quality.unverifiedFollowUps} 项无法与原登记核对，未计入以上结果。</p>}
    {!!issues.length && <ul aria-label="未发布原因">
      {issues.map(issue => <li key={issue.reason}>
        <span>{qualityLabels[issue.reason]}　{issue.count} 项</span>
        {issue.latestTaskId && <Link className="text-link" aria-label={'查看最近一次' + qualityLabels[issue.reason] + '的任务'}
          to={taskAnswerPath(issue.latestTaskId)}>查看最近一次 →</Link>}
      </li>)}
    </ul>}
    {quality.p50Ms != null && quality.p95Ms != null && <p className="research-meta">
      <span>单次调用耗时</span><span>P50　{elapsed(quality.p50Ms)}</span><span>P95　{elapsed(quality.p95Ms)}</span>
    </p>}
    {usageSamples > 0 && inputTokens != null && outputTokens != null
      ? <p className="research-meta">
        <span>{usageSamples} / {calls} 次调用报告用量</span><span>输入 {countFormat.format(inputTokens)} Token</span>
        <span>输出 {countFormat.format(outputTokens)} Token</span>
      </p>
      : calls > 0 && <p className="research-note">模型没有返回完整的输入与输出 Token 用量。</p>}
    <p className="research-note">按全局最近登记且已结束的自动研究统计，最多 24 项，排除取消和手动任务。
      只合计同时返回输入与输出用量的调用。发布表示通过程序校验和复核，不代表预测准确。</p>
  </details>;
}

export function AutomationPanel({ status, onSave, reload, quality }: {
  quality?: AgentRunQuality;
  status: AgentAutomationStatus; onSave: (next: AgentAutomationStatus) => void; reload: () => Promise<boolean>;
}) {
  const { search, hash } = useLocation();
  const [open, setOpen] = useState(hash === '#agent-automation' || status.state === 'acp_approval' || status.state === 'paused');
  useEffect(() => {
    if (hash === '#agent-automation') setOpen(true);
  }, [hash]);
  const [busy, setBusy] = useState(false);
  const [problem, setProblem] = useState('');
  const [token, setToken] = useState('');
  const request = useRef<AbortController | null>(null);
  useEffect(() => () => request.current?.abort(), []);
  const { state, policy, provider } = status;
  async function save(change: Partial<AgentAutomationPolicy>) {
    if (busy) return;
    const controller = new AbortController();
    request.current = controller;
    setBusy(true);
    setProblem('');
    try {
      const result = await updateAgentAutomation({ ...policy, ...change }, token,
        AbortSignal.any([controller.signal, AbortSignal.timeout(15_000)]));
      if (controller.signal.aborted) return;
      onSave(result);
      setToken('');
      void reload();
    } catch (error) {
      if (controller.signal.aborted) return;
      const code = error instanceof Error ? error.message : '';
      setProblem(code === 'agent_automation_changed' ? '设置已在其他页面修改，请核对最新状态。' :
        code === 'agent_admin_required' ? '请核对管理员令牌。' :
        code === 'research_local_only' ? '请通过本机地址打开终端再修改设置。' : '未确认保存结果，请刷新后核对。');
      void reload();
    } finally {
      if (!controller.signal.aborted) setBusy(false);
    }
  }
  const blocked = busy || (status.adminRequired && !token);
  return <section id="agent-automation" className="agent-automation" aria-label="持续自主研究">
    <div className="research-actions">
      <h2><Activity size={16} aria-hidden="true" />持续自主研究</h2>
      <span className="research-tag" role="status" data-state={state === 'watching' ? 'fresh' : undefined}
        data-tone={state === 'degraded' || state === 'cooldown' ? 'warn' : undefined}>{labels[state]}</span>
      {state === 'scheduler_off' && <Link className="text-link" to="/settings?section=features">开启后台自动研究 →</Link>}
      {!provider && <Link className="text-link" to="/settings?section=models">配置研究模型 →</Link>}
      {status.awaitingEvidence > 0 && <Link className="text-link" to={topicPath(search, 'waiting')}>{status.awaitingEvidence} 个主题等待补证</Link>}
      {status.needsAttention > 0 && <Link className="text-link" to={topicPath(search, 'attention')}>{status.needsAttention} 个主题需要关注</Link>}
    </div>
    {state === 'cooldown' && status.blockedReason && status.blockedUntil && <Notice tone="warning">
      {status.blockedPhase === 'challenge' && <span>指定的复核模型暂不可用。仅调用研究模型的报告可继续生成。</span>}
      {modelIssueLabel[status.blockedReason]}
      {status.blockedPhase === 'analysis' && <span>后台继续采集资料，定时报告暂用本地规则。</span>}
      自动研究最早可在 <UtcTime value={status.blockedUntil} seconds /> 后重试。
      <Link className="text-link" to="/settings?section=models">检查模型</Link>
    </Notice>}
    <p className="research-meta">
      <span>跟踪 {status.tracked} 个主题</span><span>{state === 'read_only' ? '归档时未完成' : '排队或执行'} {status.active}</span>
      {status.pending > 0 && <span>待筛选 {status.pending}</span>}<span>完成 {status.completed}</span>
      {state !== 'read_only' && status.model && <span>{status.model}</span>}
      {state !== 'read_only' && status.reviewModel && <span>复核模型 {status.reviewModel}</span>}
      {state === 'read_only' ? <span>仅展示备份时的状态，不会重新执行任务。</span>
        : <span>{status.tokenLimit == null ? '默认不设 Token 上限' : '单次上限 ' + status.tokenLimit + ' Token'}</span>}
    </p>
    {!!status.sourceChecks?.length && <SourceChecks checks={status.sourceChecks} />}
    {quality && <RecentQuality quality={quality} />}
    <details className="research-details" open={open} onToggle={event => setOpen(event.currentTarget.open)}>
      <summary>运行设置与检查记录</summary>
      <p className="research-note">后台从新报告中选择研究对象，核对历史数据和反例。只在证据变化时跟进，沿用触发时的归档。模型可多次调用，不读取个人账本或执行交易。</p>
      <div className="research-meta">
        {status.lastScanAt && <span>上次检查 <UtcTime value={status.lastScanAt} seconds /></span>}
        {status.newsEnabled && <span>跟进已归档的新闻正文</span>}
        {status.lastReportId && <Link className="text-link" to={reportPath(status.lastReportId)}>查看触发报告</Link>}
        {status.nextScanAt && <span>下次检查 <UtcTime value={status.nextScanAt} seconds /></span>}
      </div>
      {state !== 'read_only' && <>
        {status.adminRequired && <label className="research-field agent-admin-token"><span>自主研究管理员令牌</span>
          <input type="password" autoComplete="off" value={token} onChange={event => setToken(event.target.value)} />
        </label>}
        <div className="research-actions agent-controls">
          <button type="button" className="secondary-button" disabled={blocked} onClick={() => void save({ paused: !policy.paused })}>
            {policy.paused ? <Play size={14} aria-hidden="true" /> : <Pause size={14} aria-hidden="true" />}
            {policy.paused ? '恢复自主选题' : '暂停自主选题'}
          </button>
          <span className="research-muted">暂停后，执行中的任务会完成，排队任务等恢复后再运行。定时报告和手动分析不受影响。</span>
        </div>
        {(provider === 'acp' || policy.allowAcp) && <div className="research-actions agent-controls">
          <button type="button" disabled={blocked} className="secondary-button" onClick={() => void save({ allowAcp: !policy.allowAcp })}>
            {policy.allowAcp ? '撤销 ACP 自动调用授权' : '允许 ACP 自动分析'}
          </button>
          <span className="research-muted">未配置兼容模型时，将证据发给当前 ACP 适配器，可能产生费用。更换适配器、参数、模型或网关地址后须重新授权。撤销后停止下一轮请求，已发送的请求仍可能计费。</span>
        </div>}
        {status.model && (provider === 'local_model' || policy.allowAcp) &&
          <WorkflowCheck key={JSON.stringify([provider, status.model, status.reviewModel, policy])} status={status} token={token}
            disabled={blocked} clearToken={() => setToken('')} reload={reload} />}
      </>}
      {problem && <Notice tone="warning">{problem}</Notice>}
    </details>
  </section>;
}

function CheckedOutcomes({ record, prior = false }: { record?: AgentOutcomeWindow | null; prior?: boolean }) {
  if (!record?.items.length) return null;
  const met = record.items.filter(item => item.result === 'met').length;
  return <details className="research-details agent-outcomes">
    <summary>{prior ? '本次研究前的核查记录' : '近期方向条件'} · {met} 次满足，{record.items.length - met} 次未满足</summary>
    <p className="research-note">回看{prior ? '本次研究之前' : '该主题'}最近 {record.inspected} 项已完成研究。
      每对观测只计一次，排除同期修订、等待中和不可比的记录。条件满足次数不能代表交易胜率。</p>
    <ol>{record.items.map(item => <li key={item.taskId}>
      <Link className="text-link" to={taskAnswerPath(item.taskId)}>{item.metric} · <UtcTime value={item.asOf} /></Link>
      <span>{item.sessions && `第 ${item.sessions} 期 · `}预期{movement[item.expected]}　实际{movement[item.observed]}</span>
      <span className="research-tag" data-tone={item.result === 'missed' ? 'warn' : undefined}>{conditionResults[item.result]}</span>
    </li>)}</ol>
  </details>;
}

export function InvestigationTrail({ task, evidenceLink }: { task: AgentTaskResult; evidenceLink: EvidenceLinkFor }) {
  const { origin, tracking, comparison } = task;
  const reference = (id: string) => {
    const row = task.evidence.find(entry => entry.id === id);
    return row && <Link className="text-link" {...evidenceLink(id)} title={row.title}>
      {row.title} · {evidenceValue(row)}
    </Link>;
  };
  if (!origin) return null;
  const count = origin.newEvidenceIds.length || origin.evidenceIds.length;
  const pair = quotePair(task);
  const revision = macroRevision(task);
  const comparisonNote = macroComparisonNote(task);
  const recovered = origin.recovery ? [origin.recovery, ...(origin.recovery.additionalQueries ?? [])] : [];
  const recoveredCount = new Set(recovered.flatMap(query => query.evidenceIds)).size;
  const disclosures = new Map<string, AgentTaskResult['eventWindows']>();
  for (const event of task.eventWindows ?? []) {
    const rows = disclosures.get(event.sourceTaskId) ?? [];
    rows.push(event);
    disclosures.set(event.sourceTaskId, rows);
  }
  return <section className="agent-trail" aria-label="研究脉络">
    <div className="research-actions">
      <strong>{origin.reason}</strong>
      {tracking && <span className="research-tag" data-tone={tracking.verdict === 'challenged' ? 'warn' : undefined}>
        {verdictLabel[tracking.verdict]}</span>}
      <Link className="text-link" to={reportPath(origin.reportId)}>{origin.reportAsOf ? '行情报告' : '触发报告'} <ArrowRight aria-hidden="true" size={13} /></Link>
      <Link className="text-link" to={{ pathname: '/agents', ...topicPath('', 'all', 1, origin.topic) }}>主题历史</Link>
    </div>
    <p className="research-meta">
      {origin.reportAsOf && <span>行情报告截止 <UtcTime value={origin.reportAsOf} /></span>}
      <span>{origin.reportAsOf ? '新闻正文截止' : '证据截止'} <UtcTime value={origin.asOf} /></span>
      <span>{origin.recovery ? '补齐对照 ' + recoveredCount : '新增 ' + count} 条</span>
      {tracking && <span>继续跟踪{watchLabel[tracking.watch]}</span>}
    </p>
    {origin.articleVersions?.length > 0 && <div className="agent-history">
      <span>报告后补入的正文　</span>
      {origin.articleVersions.map(ref => <Link key={ref.id} className="text-link"
        to={newsArchivePath(ref)}>查看正文版本 {ref.version} </Link>)}
      <p>行情取自较早的报告，无法说明新闻发布后的市场反应。</p>
    </div>}
    {origin.recovery && <p className="agent-history">
      <Link className="text-link" to={taskAnswerPath(origin.recovery.taskId)}>查看上次缺少对照的任务</Link>
      <span> · 新报告已补齐 {recovered.length} 项原查询所需的对照，包括{[...new Set(recovered.map(row => toolName(row.tool)))].join('、')}。</span>
    </p>}
    {revision && <div className="agent-history agent-criteria" role="group" aria-label="宏观前值修订">
      <div className="research-actions">
        <strong>宏观前值修订 · {revision.points[0].row.title}</strong>
        <Link className="text-link" to={reportPath(revision.previousReportId)}>查看旧版报告</Link>
      </div>
      {revision.points.map(({ title, row, vintage }) => <span key={row.id}>
        {title}　<Link className="text-link" {...evidenceLink(row.id)}>{evidenceValue(row)}</Link>
        <small>　统计期 {row.eventDate} · 查询版本 {vintage}</small>
      </span>)}
      {revision.changes.map(({ title, row }) => <span key={row.id}>
        {title}　<Link className="text-link" {...evidenceLink(row.id)}>{evidenceValue(row)}</Link>
      </span>)}
      <p className="research-note">{revision.samePeriod ? '仅同一统计期的读数更新，尚无新增观测。'
        : '跨报告净变化等于前值修订加上同版相邻观测变化。'}旧版读数可能已经修订。</p>
    </div>}
    {pair && <div className="agent-history agent-criteria" role="group" aria-label={pair.title}>
      <strong>{pair.title} · {pair.current.title}</strong>
      <span>前次　<UtcTime value={pair.earlier.observedAt} seconds />　<Link className="text-link"
        {...evidenceLink(pair.earlier.id)}>{evidenceValue(pair.earlier)}</Link></span>
      <span>本次　<UtcTime value={pair.current.observedAt} seconds />　<Link className="text-link"
        {...evidenceLink(pair.current.id)}>{evidenceValue(pair.current)}</Link></span>
      <span>差额　<Link className="text-link" {...evidenceLink(pair.delta.id)}>{evidenceValue(pair.delta)}</Link></span>
      <p className="research-note">{pair.current.kind === 'probability'
        ? '两次判定规则与截止时间一致。盘口中点不代表实际发生概率或结算结果。'
        : '采集间隔可能不同，快照差额只说明两次读数的变化。'}</p>
    </div>}
    {task.waitingForEvidence && !task.retryBlocked && <p className="research-note">
      {task.steps.some(step => step.tool === 'quote_change')
        ? '已保存本次快照。下期同口径报价到达后，系统会重新核对两次快照。'
        : '下次报告发布后，系统会再次查询缺失的对照。找到新证据时将自动补充研究。'}
    </p>}
    {origin.previousTaskId && <div className="agent-history">
      <Link className="text-link" to={taskAnswerPath(origin.previousTaskId)}>上次判断 · {origin.previousHeadline}</Link>
      <p>上次核查项　{origin.previousCheck}</p>
      {comparison && <div className="agent-criteria">
        <strong>条件核对 · {conditionResults[comparison.result]}</strong>
        <span>基准条件　{conditionPeriod(comparison.condition, origin.topic, task)}{directions[comparison.condition.direction]} {reference(comparison.condition.evidenceId)}</span>
        {comparisonNote && <p className="research-note">{comparisonNote}</p>}
        {comparison.revisedInReportId && <Link className="text-link" to={reportPath(comparison.revisedInReportId)}>
          查看修订基准的报告</Link>}
        {comparison.observedId && <span>{comparison.observedInReportId ? '核查观测' : '本次观测'}　{reference(comparison.observedId)}</span>}
        {comparison.fromSeries && <p>目标日收盘价来自后续报告的历史日线，可能经过修订。</p>}
        {comparison.result === 'unobserved' && <p>没有用其他日期代替，本次不计入方向核查结果。</p>}
        {comparison.observedInReportId && <Link className="text-link" to={reportPath(comparison.observedInReportId)}>
          {comparison.fromSeries ? '查看补查日线的报告' : comparison.result === 'revision' ? '查看同一期修订' : '查看首次可比观测的报告'}</Link>}
        {comparison.deltaId && <span>变化量　{reference(comparison.deltaId)}</span>}
      </div>}
    </div>}
    {tracking?.condition && comparison?.result !== 'pending' && <p className="agent-criteria">
      <span>后续条件　{conditionPeriod(tracking.condition, origin.topic, task, true)}{directions[tracking.condition.direction]} {reference(tracking.condition.evidenceId)}</span>
    </p>}
    {!!task.metricChecks?.length && <details className="research-details agent-outcomes agent-event-windows"
      open={task.metricChecks.some(row => row.status !== 'pending')}>
      <summary>指标复测 · {task.metricChecks.map(row => metricState[row.status]).join('、')}</summary>
      <p className="research-note">按原参数复算，比较两次指标各自相对基准的方向。窗口可能重叠。</p>
      <ol>{task.metricChecks.map(check => {
        const original = evidenceValue({ kind: 'calculation', value: check.value, unit: check.unit });
        const source = taskAnswerPath(check.sourceTaskId) + '#evidence=' + encodeURIComponent(check.sourceEvidenceId);
        return <li key={check.sourceTaskId}>
          <div className="agent-event-origin">
            <strong>{check.title}</strong>
            <p>{metricBasis(check)}，核查方向是否{check.test === 'repeat' ? '延续' : '改变'}</p>
          </div>
          <div className="agent-criteria">
            <strong>{metricState[check.status]}</strong>
            <span>登记　{check.eventDate}　<Link className="text-link"
              {...(check.sourceTaskId === task.id ? evidenceLink(check.sourceEvidenceId) : { to: source })}>{original}</Link></span>
            {check.observedEvidenceId && <span>复测　{check.observedDate}　<Link className="text-link"
              {...evidenceLink(check.observedEvidenceId)}>{evidenceValue({ kind: 'calculation', value: check.observedValue, unit: check.unit })}</Link></span>}
          </div>
        </li>;
      })}</ol>
    </details>}
    {!!task.eventWindows?.length && <details className="research-details agent-outcomes agent-event-windows"
      open={task.eventWindows.some(event => event.status === 'observed')}>
      <summary>公告后复盘 · {task.eventWindows.filter(event => event.status === 'observed').length} 项已完成</summary>
      <p className="research-note">从材料可用后首个完整{origin.topic.startsWith('CRYPTO:') ? ' UTC 日' : '交易日'}的收盘价起算。
        不含此前的跳空和盘中变化。其他消息可能与观察期重叠，无法据此推断因果。</p>
      <ol>{Array.from(disclosures, ([source, rows]) => <li key={source}>
        <div className="agent-event-origin">
          {source === task.id ? reference(rows[0].sourceEvidenceId)
            : <Link className="text-link" to={taskAnswerPath(source)}>登记研究 · {rows[0].title}</Link>}
          <span className="research-meta">材料可用 <UtcTime value={rows[0].availableAt} /></span>
        </div>
        {rows.map(event => <div className="agent-criteria" key={event.sessions}>
          <strong>{event.sessions} 期 · {event.entryDate} 至 {event.endDate} · {eventState[event.status]}</strong>
          {event.returnEvidenceId && <span>{reference(event.returnEvidenceId)}</span>}
          {event.relativeEvidenceId ? <span>{reference(event.relativeEvidenceId)}</span>
            : event.status === 'observed' && <span className="research-note">无同口径基准，仅展示标的表现。</span>}
        </div>)}
      </li>)}</ol>
    </details>}
    <CheckedOutcomes record={task.priorOutcomes} prior />
  </section>;
}

const topicViews: [AgentTopicFilter, string][] = [
  ['all', '全部'], ['follow_up', '跟进复核'], ['challenged', '判断受挑战'], ['missed', '条件未满足'],
  ['events', '公告后复盘'], ['retests', '指标复测'], ['waiting', '等待补证'], ['attention', '需要关注'],
];

function topicPath(search: string, view: AgentTopicFilter, page = 1, history?: string | null, reportId?: string | null) {
  const query = new URLSearchParams(search);
  if (reportId) query.set('topicReport', reportId);
  else query.delete('topicReport');
  if (history) query.set('topicHistory', history);
  else query.delete('topicHistory');
  if (view === 'all') query.delete('topicFilter');
  else query.set('topicFilter', view);
  if (page === 1) query.delete('topicPage');
  else query.set('topicPage', String(page));
  return { search: query.toString(), hash: '#agent-topics' };
}

export function TopicDirectory({ topics }: { topics: AgentTopicPage }) {
  const { hash, search } = useLocation();
  const { filter, items, total, page, pages, history, reportId } = topics;
  const [open, setOpen] = useState(hash === '#agent-topics' || filter !== 'all' || page > 1 || !!history || !!reportId);
  useEffect(() => {
    if (hash === '#agent-topics') setOpen(true);
  }, [hash, filter, page, history, reportId]);
  if (!total && filter === 'all' && !history && !reportId) return null;
  const displayTopic = history && agentTopicLabel(history);
  const title = reportId ? `本期自主研究 · ${total} 项` : history ? `主题历史 · ${displayTopic} · ${total} 次研究` : `主题进展 · ${total} 个`;
  return <details className="agent-topics research-details" id="agent-topics" open={open}
    onToggle={event => setOpen(event.currentTarget.open)}>
    <summary>{title}{filter !== 'all' && '符合筛选'}{topics.unverifiedOnPage > 0 && ' · 有归档未通过核验'}</summary>
    {topics.unverifiedOnPage > 0 && <Notice tone="warning">
      本页有 {topics.unverifiedOnPage} 项归档无法核对原值或引用，已隐藏相关结论。请在自主分析队列核对原任务。
    </Notice>}
    {reportId && <p className="research-note">只列出这份报告触发的研究。报告发布后补入的正文按各任务的证据截止时间标注。
      <Link className="text-link" to={reportPath(reportId)}>查看原报告 →</Link></p>}
    {(history || reportId) && <Link className="text-link" to={topicPath(search, 'all')}>← 返回所有主题</Link>}
    {history && <CheckedOutcomes record={topics.outcomes} />}
    {history && displayTopic !== history && <details className="agent-full-topic">
      <summary>查看完整合约标识</summary><code>{history}</code>
    </details>}
    <nav className="agent-topic-views" aria-label="按主题进展筛选">{topicViews.map(([view, label]) =>
      <Link key={view} aria-current={filter === view ? 'page' : undefined}
        to={topicPath(search, view, 1, history, reportId)}>{label}</Link>)}</nav>
    {!total && <p className="research-muted">目前没有符合筛选的{history || reportId ? '研究记录' : '主题'}。</p>}
    <ul className="research-list agent-topic-list">{items.map(item => {
      const events = item.eventWindows ?? [];
      const pendingEvent = events.filter(event => event.status === 'pending')
        .sort((a, b) => a.endDate.localeCompare(b.endDate))[0];
      const warn = (item.issue && !item.waitingForEvidence) || item.tracking?.verdict === 'challenged' || item.checkResult === 'missed';
      return <li key={item.taskId} className="research-list-item">
        <div>
          <span className="research-tag" data-tone={warn ? 'warn' : undefined}>
            {item.tracking ? verdictLabel[item.tracking.verdict] :
              item.waitingForEvidence && (history || reportId) ? '当时缺少对照' : taskStatusLabel(item)}
          </span>
          <span className="research-meta">第 {item.updates} 次研究</span>
          {!history && item.updates > 1 && <Link className="agent-topic-previous" to={topicPath(search, 'all', 1, item.topic)}>
            查看主题历史</Link>}
        </div>
        <div>
          <Link className="text-link" to={taskAnswerPath(item.taskId)}>{item.headline || item.reason}</Link>
          {item.headline && <span className="research-meta">{item.reason}</span>}
          {item.issue && <p>{item.issue}</p>}
          {item.previousTaskId && <Link className="agent-topic-previous" to={taskAnswerPath(item.previousTaskId)}>
            上次判断 · {item.previousHeadline}</Link>}
        </div>
        <div>
          {item.checkResult && <strong>条件核对 · {conditionResults[item.checkResult]}</strong>}
          {item.waitingForEvidence && !item.issue && <span className="research-meta">本次缺少对照证据</span>}
          {!!item.metricChecks?.length && <strong>指标复测 · {item.metricChecks.map(row => metricState[row.status]).join('、')}</strong>}
          {item.nextCheck && <p>{item.nextCheck}</p>}
          {item.tracking?.condition?.targetDate && <p>核查日　{item.tracking.condition.targetDate}</p>}
          {!!events.length && <p>公告后复盘　{events.some(event => event.status === 'observed') && '已有结果　'}
            {pendingEvent && `下次 ${pendingEvent.endDate}`}
            {events.some(event => event.status === 'missing') && ' 部分样本缺失'}</p>}
          <span className="research-meta">{item.tracking && <span>跟踪{watchLabel[item.tracking.watch]}</span>}
            <UtcTime value={item.asOf} /></span>
        </div>
      </li>;
    })}</ul>
    {pages > 1 && <nav className="research-actions" aria-label="主题进展翻页">
      {page > 1 && <Link className="text-link" to={topicPath(search, filter, page - 1, history, reportId)}>上一页</Link>}
      <span className="research-muted">{page} / {pages}</span>
      {page < pages && <Link className="text-link" to={topicPath(search, filter, page + 1, history, reportId)}>下一页</Link>}
    </nav>}
  </details>;
}

function WindowComparison({ row, evidenceLink }: { row: ReturnComparison; evidenceLink: EvidenceLinkFor }) {
  const number = useContext(EvidenceNumbers)?.get(row.id);
  return <div className="agent-window-pair">
    <div className="agent-window-heading">
      <strong>{comparisonLabel(row)}</strong>
      <Link className="text-link" {...evidenceLink(row.id)}>查看{number ? ` E${number} ` : ''}逐日数据</Link>
    </div>
    <table aria-label={`${row.subject} 与 ${row.benchmark} 的区间对照`}>
      <thead><tr><th scope="col">区间</th><th scope="col">{row.subject}</th>
        <th scope="col">{row.benchmark}</th><th scope="col">收益差</th></tr></thead>
      <tbody>{[row.day, row.interval].map(([own, peer, spread], index) => <tr key={index}>
        <th scope="row">{index ? `近${row.sessions}期` : '单日'}</th>
        <td>{signedReturn(own)}%</td><td>{signedReturn(peer)}%</td><td>{signedReturn(spread)}</td>
      </tr>)}</tbody>
    </table>
    <small>{row.start} 至 {row.end} · 收益差按百分点计</small>
  </div>;
}

function WindowComparisons({ task, evidenceLink, compact }: {
  task: AgentTaskResult; evidenceLink: EvidenceLinkFor; compact: boolean;
}) {
  const [first, ...rest] = returnComparisons(task);
  if (!first) return null;
  if (compact) {
    const relative = first.spreadReversed;
    const value = (amount: number) => signedReturn(amount) + (relative ? ' 个百分点' : '%');
    const metric = relative ? `${first.subject} 相对 ${first.benchmark}` : `${first.subject} 收益`;
    return <Link className="agent-window-summary" {...evidenceLink(first.id)}>
      {metric} · 单日 {value(first.day[relative ? 2 : 0])}，近{first.sessions}期 {value(first.interval[relative ? 2 : 0])}
    </Link>;
  }
  return <section aria-label="收盘收益对照" className="agent-window-comparisons">
    <WindowComparison row={first} evidenceLink={evidenceLink} />
    {rest.length > 0 && <details className="research-details">
      <summary>另有 {rest.length} 组区间方向不同</summary>
      {rest.map(row => <WindowComparison row={row} key={row.id} evidenceLink={evidenceLink} />)}
    </details>}
  </section>;
}

export function CitedValues({ task, evidenceLink, compact = false }: {
  task: AgentTaskResult; evidenceLink: EvidenceLinkFor; compact?: boolean;
}) {
  const numbers = useContext(EvidenceNumbers);
  if (!task.reading) return null;
  const { summary, risks, nextChecks, pendingJudgments } = task.reading;
  const main = new Set(summary.flatMap(claim => claim.evidenceIds));
  const other = compact ? risks : [...risks, ...nextChecks, ...(pendingJudgments ?? [])];
  const refs = new Set([...main, ...other.flatMap(claim => claim.evidenceIds)]);
  const values = task.evidence.filter(row => row.value != null && refs.has(row.id));
  if (!values.length) return null;
  const byId = new Map(values.map(row => [row.id, row]));
  const contrasts = (task.crossChecks ?? []).filter(pair =>
    pair.evidenceIds.length > 1 && pair.evidenceIds.every(id => byId.has(id)));
  const checks = compact ? [] : contrasts;
  const paired = new Set(checks.flatMap(pair => pair.evidenceIds));
  const unpaired = values.filter(row => !paired.has(row.id));
  // In the preview keep a disagreement together. Otherwise prefer the
  // summary's calculated metrics over the raw inputs that preceded them.
  const metrics = values.filter(row => main.has(row.id) && row.kind === 'calculation');
  const preview = contrasts.length ? contrasts[0].evidenceIds.map(id => byId.get(id)!)
    : [...new Set([...metrics, ...values])].slice(0, 2);
  const items = compact ? preview : unpaired.slice(0, 6);
  const more = compact ? [] : unpaired.slice(6);
  function observation(row: AgentTaskResult['evidence'][number]) {
    const number = numbers?.get(row.id);
    const date = row.eventDate ?? row.observedAt?.slice(0, 10) ?? row.publishedAt?.slice(0, 10);
    return <Link key={row.id} {...evidenceLink(row.id)} title={row.title}>
      <span>{row.title}</span><strong>{evidenceValue(row)}</strong>
      <small>{[number && `E${number}`, date].filter(Boolean).join(' · ')}</small>
    </Link>;
  }
  return <>
    <WindowComparisons task={task} evidenceLink={evidenceLink} compact={compact} />
    {checks.length > 0 && <section className="agent-cross-checks" aria-label="方向分歧">
      <h3>方向分歧 · 程序复核</h3>
      {checks.map(pair => <div key={pair.kind}>
        <p>{pair.detail}</p>
        <div className="agent-observations">{pair.evidenceIds.map(id => observation(byId.get(id)!))}</div>
      </div>)}
    </section>}
    {compact && contrasts.length > 0 && <p className="research-note">{contrasts[0].detail}</p>}
    {items.length > 0 && <div className="agent-observations" role="group" aria-label="引用数据">
      {items.map(observation)}
    </div>}
    {more.length > 0 && <details className="research-details">
      <summary>其余 {more.length} 项引用数据</summary>
      <div className="agent-observations" role="group" aria-label="更多引用数据">{more.map(observation)}</div>
    </details>}
  </>;
}
