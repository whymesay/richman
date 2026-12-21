import { useEffect, useRef, useState } from 'react';
import { Link, useLoaderData, useRevalidator, useSearchParams } from 'react-router';
import { GitBranch, CheckCheck, Pause, Play, Radio } from 'lucide-react';
import { FixtureBadge, UtcTime } from '../../shared/display';
import { PageHeading } from '../../shared/page-heading';
import { usd } from '../claude/CostLedger';
import { boardPath } from '../claude/api';
import { strengthLabel, strengthStage } from './StrengthPlan';
import { filters, markSeen, queueFilter, setPolicy } from './api';
import type { Dashboard, Policy, RadarEvent } from './contract';
import { DesktopPermission, inboxChanged } from './RadarInbox';
import { Evidence, names, status } from './Evidence';
import { useScanUpdates } from './useScanUpdates';
import { ActivityBar, overdue } from './ActivityBar';
import { coverage, dailyCapacity, intervals } from './cadence';
import { useLocalImpact } from './LocalImpact';
import { FeedStatus, GridMonitor } from './GridMonitor';
import { TransmissionDesk } from './TransmissionDesk';
import { Themes } from './Themes';
import { exportBrief } from './exportBrief';
import { assessmentLabels } from './AssessmentSummary';
import { AgentDesk } from './AgentDesk';
import { ReviewDesk } from './ReviewDesk';
import './signals.css';

type Save = (value: Policy | RadarEvent[]) => void;
const views = { paths: '事件传导', inbox: '预警收件箱', agent: '持续研究', themes: '交叉研判', review: '复核进度', feeds: '信源动态', controls: '自动化与预算' };

function Controls({ data, save, busy }: { data: Dashboard; save: Save; busy: boolean }) {
  const [policy, set] = useState(data.policy);
  const usage = data.usage;
  const disabled = !data.enabled || busy;
  const capacity = dailyCapacity(policy, usage?.sharedLimit);
  const desktop = data.desktopStatus;
  const availableCalls = usage?.gatewayReady && data.enabled && !data.policy.paused
    ? Math.max(0, Math.min(data.policy.dailyCalls == null ? Infinity : data.policy.dailyCalls - usage.calls,
      usage.modelRoom ?? Infinity)) : 0;
  const periodOnly = usage && usage.perCallUsd == null && (usage.sharedLimitUsd != null || usage.sharedMonthLimitUsd != null);
  const native = desktop?.available && data.policy.desktop !== 'off' && desktop.state !== 'failed';
  const unchanged = policy.dailyRequests === data.policy.dailyRequests && policy.desktop === data.policy.desktop
    && policy.dailyCalls === data.policy.dailyCalls && policy.gridHours === data.policy.gridHours
    && policy.reviewHours === data.policy.reviewHours && policy.webMode === data.policy.webMode;
  return <div className="signal-controls">
    <section>
      <h2>自动分析规则</h2>
      <p>每分钟检查本地队列，按各信源的更新周期错开采集。从财报、市场价格、资金流向与宏观发布中发现变化，先核对多条证据指向的事件。Agent 还可根据已引用的公开指标，提议另查同期的财报、实际利率、期货仓位、跨境资金或 ETF 异动。相同异常合并，同一期失败不重试。</p>
      <form onSubmit={e => { e.preventDefault(); save(policy); }}>
        <label>每日新 AI 研判上限
          <select disabled={disabled} value={policy.dailyCalls ?? ''} onChange={e =>
            set({ ...policy, dailyCalls: e.target.value === '' ? null : Number(e.target.value) })}>
            <option value="">不限次数</option><option value={0}>仅本地分析</option>
            {Array.from(new Set([1, 2, 3, 5, 10, 20, 50, 100, ...(policy.dailyCalls ? [policy.dailyCalls] : [])]))
              .sort((a, b) => a - b).map(n => <option key={n} value={n}>{n} 次</option>)}
          </select>
        </label>
        <label>持续研究最短复核间隔
          <select disabled={disabled} value={policy.reviewHours ?? 0} onChange={e =>
            set({ ...policy, reviewHours: Number(e.target.value) as Policy['reviewHours'] })}>
            <option value={0}>依据新证据立即排队</option>
            {[1, 4, 12, 24].map(n => <option key={n} value={n}>距上一轮至少 {n} 小时</option>)}
          </select>
        </label>
        <label>每日自动数据请求上限
          <select disabled={disabled} value={policy.dailyRequests} onChange={e => set({ ...policy, dailyRequests: Number(e.target.value) })}>
            {Array.from({ length: 25 }, (_, i) => <option key={i} value={i}>{i ? i + ' 次' : '只读缓存'}</option>)}
          </select>
        </label>
        <label>原生 WebFetch
          <select disabled={disabled} value={policy.webMode ?? 'shared'} onChange={e =>
            set({ ...policy, webMode: e.target.value as Policy['webMode'] })}>
            <option value="shared">使用已释放额度</option>
            <option value="priority">可提前使用机动额度</option>
            <option value="off">关闭</option>
          </select>
        </label>
        <p className="signal-caption">{policy.webMode === 'off'
          ? '关闭原生网页核对，保留本地取证与常规采集。'
          : '仅在研判时按需核对官网原文，每个 UTC 日最多计入一次数据请求。保留定期发布所需的额度。'}</p>
        <details><summary>单项信源设置</summary>
          <label>PJM 最短采集间隔
          <select disabled={disabled} value={policy.gridHours} onChange={e =>
            set({ ...policy, gridHours: Number(e.target.value) as Policy['gridHours'] })}>
            {intervals.map(hours => <option key={hours} value={hours}>{hours} 小时 · 不单独预留请求</option>)}
          </select>
          </label>
          {data.replay && <SamplingStudy replay={data.replay} chosen={policy.gridHours} />}
        </details>
        <div className="signal-plan" role="status">
          {policy.reviewHours ? '同类新预警和持续复核均使用此间隔，等待期间照常记录指标变化。' :
            '新一期跟踪值变化或申请的资料补齐后即可排队。同一份证据不会定时重复提交。'}
          {capacity.effective < policy.dailyRequests && <>
            共享日限额为 {usage?.sharedLimit} 次，{capacity.reserve > 0 && <>为手动操作保留 {capacity.reserve} 次，</>}
            全天自动最多 {capacity.effective} 次。
          </>}
          {policy.dailyRequests === 0 ? '已选只读缓存，全部自动采集将暂停。' :
            capacity.effective === 0 ? '共享额度不足，暂不能自动下载。' : <>
              财报、宏观、资金与行业数据共享额度，按发布日和研究任务分批采集。
              {capacity.effective < 4 && '少于 4 次时，不单独为定期发布留出额度。'}
              {capacity.effective === 1 && '需要连续两次请求的信源可能无法更新。'}
            </>}
        </div>
        {desktop && (desktop.available || data.policy.desktop !== 'off') && <>
          <label>macOS 后台通知
            <select disabled={disabled} value={policy.desktop} onChange={e =>
              set({ ...policy, desktop: e.target.value as Policy['desktop'] })}>
              <option value="off">关闭</option>
              <option disabled={!desktop.available} value="private">私密 · 仅提示有新预警</option>
              <option disabled={!desktop.available} value="summary">摘要 · 主题和方向</option>
            </select>
          </label>
          <div className="signal-plan">
            {desktop.available ? '本机服务运行时可关闭浏览器。仅提醒新增的重点预警及复核，5 分钟内合并发送。系统通知设置和专注模式会影响显示。' :
              '当前服务不支持后台通知。仍可使用浏览器通知。'}
            {policy.desktop === 'summary' && ' 摘要可能在锁定屏幕上显示。'}
            {desktop.attemptedAt && <div role="status">上次尝试 <UtcTime value={desktop.attemptedAt} /> · {
              desktop.state === 'submitted' ? '已提交系统' : desktop.state === 'failed' ? '提交失败，保留站内提醒' : '正在提交'
            }</div>}
          </div>
        </>}
        <button type="submit" className="secondary-button" disabled={disabled || unchanged}>保存设置</button>
      </form>
      <p>只向本机 Claude Code 网关发送固定问题和公开数值。不发送标题、正文、持仓或个人笔记。自动分析不执行交易。</p>
      {!data.demo && (native ? <p>已选择 macOS 后台通知。为避免重复，浏览器不再另发系统通知。站内提醒照常保留。</p> :
        <><DesktopPermission /><p>浏览器通知需页面保持打开并授权。服务运行期间，关闭页面也会继续写入本地收件箱。</p></>)}
    </section>
    {usage && <section>
      <h2>今日用量 · UTC</h2>
      <div className="signal-plan">
        <b>{usage.gatewayReachable === false ? '数据监测与本地复核可独立运行。' :
          availableCalls === Infinity && periodOnly ? '按实际使用扣减模型预算，剩余次数不固定。' :
          availableCalls === Infinity ? '自动研判不限次数。' : '按已保存设置，今日最多还能自动生成 ' + availableCalls + ' 份新研判。'}</b>
        {!data.enabled || data.policy.paused ? '自动化未运行。' :
          usage.gatewayReachable === false ? '本机网关未连接。新研判排队等候，不计入调用次数。' :
          !usage.gatewayReady ? '网关尚未就绪。' :
          data.policy.dailyCalls === 0 ? '已选择仅本地分析。' : data.policy.dailyCalls != null && usage.calls >= data.policy.dailyCalls ?
          '今日自动次数已用完，仍会在本地筛选并复用符合条件的研判。' :
          !availableCalls ? '共享模型预算不足。' :
          '先复用缓存，优先核对关联多份证据的研判。相同证据只处理一次。若已设置复核间隔，同类新预警也会等待。'}
      </div>
      <dl>
        <div><dt>网关配置模型</dt><dd>{usage.configuredModel ?? '未就绪'}</dd></div>
        {usage.perCallUsd != null && usage.reservedUsd > 0 && <div><dt>自动模型预留</dt><dd>${usage.reservedUsd.toFixed(2)}</dd></div>}
        <div><dt>自动账本估算</dt><dd>${usage.estimatedUsd.toFixed(6)}{usage.unpriced ? ' · ' + usage.unpriced + ' 次待定' : ''}</dd></div>
        <div><dt>单次模型上限</dt><dd>{usage.perCallUsd == null ? '不限' : '$' + usage.perCallUsd}</dd></div>
        <div><dt>手动与自动合计估算</dt><dd>${usage.sharedEstimatedUsd?.toFixed(6) ?? '—'}{usage.sharedUnpriced ? ' · 另有 ' + usage.sharedUnpriced + ' 次待定' : ''}</dd></div>
        <div><dt>每日模型预算</dt><dd>{usage.sharedLimitUsd == null ? '不限' :
          '$' + usage.sharedReservedUsd.toFixed(6) + ' / $' + usage.sharedLimitUsd}</dd></div>
        <div><dt>本月模型估算 / 上限</dt><dd>{usage.sharedMonthUsd == null ? '—' : '$' + usage.sharedMonthUsd.toFixed(6)} / {usage.sharedMonthLimitUsd == null ? '不限' : '$' + usage.sharedMonthLimitUsd}</dd></div>
        <div><dt>共享数据请求</dt><dd>{usage.sharedRequests} / {usage.sharedLimit}</dd></div>
        <div><dt>剩余自动数据请求</dt><dd>{usage.remainingRequests}</dd></div>
      </dl>
      {usage.plan && <p>所有信源共享剩余 {usage.plan.flexibleLeft} 次请求，
        当前已开放 {usage.plan.released} 次。{usage.plan.nextRelease && <>下批额度于 <UtcTime value={usage.plan.nextRelease} /> 开放。</>}
        {usage.plan.weeklyFor && <>其中留出 1 次给{data.feeds.find(f => f.key === usage.plan.weeklyFor)?.name ?? usage.plan.weeklyFor}。</>}
        Agent 可以优先补齐已有研判所需的公开数据。</p>}
      <p>手动和自动请求共用日、月限额。共享日额度达到 12 次时，为手动查询保留最后 2 次。模型费用默认不限。设置单次上限后才预留。账本将每笔 CLI 估算向上取整到百万分之一美元，原始估算见研报回执。实际费用以服务账单为准。<Link className="text-link" to="/workspace/claude#claude-costs">模型费用设置与明细</Link></p>
      <Link className="signal-link" to={boardPath}>查看共享用量与限额 ↗</Link>
    </section>}
  </div>;
}

function SamplingStudy({ replay, chosen }: { replay: NonNullable<Dashboard['replay']>; chosen: Policy['gridHours'] }) {
  const count = replay.episodes.length;
  if (!count) return null;
  return <details className="signal-cadence">
    <summary>采集间隔对发现时机的影响</summary>
    <p>本机回放共 {count} 段异常。对每种间隔，逐一尝试所有整点起点，计算在异常尚未结束时能发现的段数。</p>
    <table>
      <thead><tr><th>间隔</th><th>请求/日</th><th>及时发现</th><th>平均滞后</th></tr></thead>
      <tbody>{intervals.map(hours => {
        const r = coverage(replay, hours);
        return <tr key={hours} aria-current={chosen === hours ? 'true' : undefined}>
          <th>{hours} 小时</th><td>{r.requests}</td>
          <td>{r.minimum === r.maximum ? r.maximum : r.minimum + '–' + r.maximum} / {count}</td>
          <td>{r.meanWait == null ? '—' : r.meanWait.toFixed(1) + ' h'}</td>
        </tr>;
      })}</tbody>
    </table>
    <p>滞后从首次触发起算，只统计及时发现的样本。按已发布数据模拟，未计入发布延迟、缺数、预算暂停和间隔内补录。此表只读本地数据。</p>
  </details>;
}

function Queue({ data, save, busy }: { data: Dashboard; save: Save; busy: boolean }) {
  const [query, setQuery] = useSearchParams();
  const impact = useLocalImpact(data.events, data.localImpactAvailable);
  const filter = queueFilter(query);
  const before = query.get('before');
  const target = query.get('eventId');
  const events = data.events.filter(item => {
    const open = !item.closedAt && Date.parse(item.validUntil) > Date.parse(data.now);
    const stage = strengthStage(item);
    if (filter === 'opportunity') return open && (item.lead.direction === filter || !!item.result?.agent?.opportunity
      || stage === 'waiting' || stage === 'strength');
    if (filter === 'risk') return open && (item.lead.direction === filter || stage === 'weakness');
    if (filter === 'reports') return !!item.result;
    if (filter === 'checked') return !!item.checks?.length;
    if (filter === 'history') return !open;
    if (filter === 'unread') return !item.seen;
    if (filter === 'priority') return open && item.lead.level === 'priority';
    return filter === 'all' || open;
  }).sort((a, b) => Number(b.lead.level === 'priority') - Number(a.lead.level === 'priority')
    || Number(!!b.assessment?.challenging) - Number(!!a.assessment?.challenging)
    || Number(b.modelState === 'ready') - Number(a.modelState === 'ready')
    || Number(!!b.result) - Number(!!a.result) || b.openedAt.localeCompare(a.openedAt));
  const selected = target ? events.find(e => e.id === target) : events[0];
  const unread = events.filter(e => !e.seen);
  return <div className="signal-work">
    <section className="signal-queue">
      <div className="signal-split">
        <select aria-label="预警状态" value={filter} onChange={e => setQuery({ filter: e.target.value }, { preventScrollReset: true })}>
          {Object.entries(filters).map(([key, label]) => <option key={key} value={key}>{label}</option>)}
        </select>
        <button type="button" className="signal-link" disabled={!events.length}
          onClick={() => exportBrief(data, events, filters[filter as keyof typeof filters])}>导出本页简报</button>
        {!data.demo && <button type="button" className="signal-link" disabled={busy || !unread.length} onClick={() => save(unread)}>
          <CheckCheck size={15} aria-hidden />本页已读
        </button>}
      </div>
      {events.map(event => <button key={event.id} type="button" className="signal-row"
        aria-pressed={event.id === selected?.id} onClick={() => {
          setQuery({ eventId: event.id, filter, ...(before ? { before } : {}) }, { preventScrollReset: true });
          if (window.innerWidth < 800) document.getElementById('signal-detail')?.scrollIntoView({ block: 'start' });
        }}>
        <span><span>{!event.seen && <i aria-label="未读" />} {names[event.lead.category]}</span>
          {impact.data?.byEvent.get(event.id)?.matched.length ? <span>持仓相关</span> : null}
          <span data-priority={event.lead.level === 'priority'}>{status[event.reason ?? event.modelState]}</span>
        </span>
        <strong>{event.lead.title}</strong>
        {event.strengthPlan && <span>本机条件 · {strengthLabel(event)}</span>}
        {event.result?.agent?.opportunity && <span>Agent 机会假设 · 待验证</span>}
        {event.assessment && <span className="signal-verdict" data-caution={!!event.assessment.challenging}>
          {assessmentLabels[event.assessment.status]} · {event.assessment.headline}</span>}
        {!event.assessment && !!event.checks?.length && <span>已复核 {event.checks.length} 项 · {event.checks[0].title}</span>}
        <span>{event.lead.symbols.join(' · ')} <time dateTime={event.openedAt}>{event.openedAt.slice(5, 16).replace('T', ' ')} UTC</time></span>
      </button>)}
      {!events.length && <p className="signal-empty">此筛选下暂无预警</p>}
      {(before || data.nextBefore) && <div className="signal-split">
        {before && <button type="button" className="signal-link" onClick={() => setQuery({ filter })}>回到最新</button>}
        {data.nextBefore && <button type="button" className="signal-link"
          onClick={() => setQuery({ filter, before: data.nextBefore! })}>更早的预警 →</button>}
      </div>}
    </section>
    {selected ? <Evidence impact={impact} funding={data.funding} event={selected} demo={data.demo} now={data.now} acknowledge={() => save([selected])} busy={busy} /> :
      target ? <div className="signal-quiet" role="status">
        <h2>当前筛选中找不到该预警</h2>
        <p>原预警可能已结束、被隔离或不在当前结果中。请选择左侧记录，或清除筛选后重新查找。</p>
        <button type="button" className="signal-link" onClick={() => setQuery({ filter: 'all' })}>查看全部记录 →</button>
      </div> :
      <div className="signal-quiet"><Radio size={28} aria-hidden /><h2>{data.enabled && !data.policy.paused ? '当前没有匹配的预警' : '自动扫描未运行'}</h2>
        <p>可在信源动态中核对最近的采集时间和结果。数据缺失或过期时，系统会暂缓研判。</p>
        <button className="signal-link" onClick={() => setQuery({ view: 'feeds' })}>查看信源动态 →</button>
      </div>}
  </div>;
}


export function SignalPage() {
  const data = useLoaderData() as Dashboard;
  const [query, setQuery] = useSearchParams();
  const { revalidate } = useRevalidator();
  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState('');
  const active = useRef<AbortController | null>(null);
  const { policy, usage, grid } = data;
  const enabled = data.enabled && !policy.paused;
  const view = query.get('view');
  const selected = view && (Object.hasOwn(views, view) || view === 'grid') ? view :
    query.has('eventId') || query.has('filter') || query.has('before') ? 'inbox' : 'paths';
  const activeEvents = data.events.filter(e => !e.closedAt && Date.parse(e.validUntil) > Date.parse(data.now));
  useEffect(() => () => active.current?.abort(), []);
  const disconnected = useScanUpdates(data, busy);
  const priorScan = useRef(data);
  useEffect(() => {
    const last = priorScan.current;
    priorScan.current = data;
    if (!enabled || busy || data.running) return;
    if (last.running || last.unread !== data.unread ||
      (last.lastScan !== data.lastScan && data.activity?.recent[0]?.model === 'ready'
        && data.activity.recent[0].completed === data.lastScan)) {
      window.dispatchEvent(new Event(inboxChanged));
    }
  }, [data, enabled, busy]);
  const save: Save = async change => {
    if (active.current) return;
    const controller = new AbortController();
    active.current = controller;
    setBusy(true);
    setMessage('');
    try {
      if (Array.isArray(change)) await markSeen(change, controller.signal);
      else await setPolicy(change, controller.signal);
      if (!controller.signal.aborted) {
        setMessage(Array.isArray(change) ? '已更新已读状态' : '已保存自动化设置');
        window.dispatchEvent(new Event(inboxChanged));
        await revalidate();
      }
    } catch (e) {
      if (!controller.signal.aborted) {
        setMessage(e instanceof Response && e.status === 409 ? '设置已变更，请核对最新状态。' : '操作未完成，请检查本机连接。');
        void revalidate();
      }
    } finally {
      if (!controller.signal.aborted) setBusy(false);
      active.current = null;
    }
  };

  return <div className="signal-desk">
    <PageHeading title="主动预警" description="跟踪公开事件，核对机会与风险的传导条件。">
      {data.demo && <FixtureBadge />}
      <Link className="research-ghost-link" to={boardPath}>投研速览</Link>
      <Link className="research-ghost-link" to="/alerts">提醒中心</Link>
      {data.enabled && <button className="secondary-button" type="button" disabled={busy}
        onClick={() => save({ ...policy, paused: !policy.paused })}>
        {enabled ? <Pause size={14} aria-hidden /> : <Play size={14} aria-hidden />}{enabled ? '暂停自动化' : '恢复自动化'}
      </button>}
    </PageHeading>
    {!data.enabled && <p className="signal-note">{data.demo ? '模拟事件与传导假设。未连接外部数据或模型。' :
      <>自动化未启用。请打开<Link className="text-link" to="/settings?section=features">系统设置 → 功能开关</Link>启用主动预警。</>}</p>}
    {data.enabled && policy.paused && <p className="signal-note">已暂停新采集和新研判，进行中的请求会完成。</p>}
    {data.issue && <p role="alert" className="signal-note">{data.issue === 'archive'
      ? '部分历史记录未通过校验，已从列表中隔离。原文仍保存在本机归档，其他信号照常处理。'
      : '最近一次检查不完整，请核对信源与归档状态。'}</p>}
    {message && <p className="signal-feedback" role="status">{message}</p>}
    <div className="signal-stats">
      <div><span><Radio size={15} aria-hidden />{enabled ? data.running ? '扫描中' : overdue(data) ? '扫描延迟' : '监测中' : data.demo ? '示例' : '未运行'}</span>
        <strong>{data.unread} <small>条未读</small></strong></div>
      <button onClick={() => setQuery({ view: 'agent' })}><span><GitBranch size={15} aria-hidden />Agent 跟踪中</span>
        <strong>{data.missions?.filter(m => ['waiting', 'changed', 'running'].includes(m.state)).length ?? 0}
          <small> 项 · 当前页 {activeEvents.filter(e => e.assessment?.challenging).length} 条有反证</small></strong></button>
      <button onClick={() => setQuery({ view: 'controls' })}><span>今日自动 AI{usage && ' · ' + usd(usage.estimatedUsd)}{usage?.unpriced ? ' + 待定' : ''}</span><strong>{usage?.calls ?? 0} <small>{policy.dailyCalls == null ? '次 · 不限' : '/ ' + policy.dailyCalls + ' 次'}</small></strong></button>
      <button onClick={() => setQuery({ view: 'feeds' })}><span>今日自动采集</span><strong>{usage?.requests ?? 0} <small>/ {policy.dailyRequests} 次</small></strong></button>
    </div>
    {disconnected && <p role="status" className="signal-note">暂时无法读取本机进度，保留上次结果。连接恢复后会自动更新。</p>}
    {data.activity && <ActivityBar data={data} log={data.activity} />}
    <nav aria-label="主动预警视图" className="signal-tabs">
      {Object.entries(views).map(([key, name]) => <button key={key} aria-pressed={selected === key}
        onClick={() => setQuery({ view: key }, { preventScrollReset: true })}>{name}</button>)}
      {!data.demo && !data.activity && <span>上次扫描 <UtcTime value={data.lastScan} /></span>}
    </nav>
    {selected === 'paths' ? <TransmissionDesk data={data} /> : selected === 'grid' ? <GridMonitor quality={data.gridQuality}
      pairs={data.events.find(e => e.partialForecast && e.partialForecast.through === data.demand?.through)?.partialForecast}
      sensitivity={data.events.find(e => e.sensitivity && e.sensitivity.through === data.demand?.through)?.sensitivity}
      demand={data.demand} regional={data.regional} outlook={data.outlook ?? []} cadence={policy.gridHours} grid={grid} demo={data.demo} replay={data.replay} weather={data.weather} /> :
      selected === 'agent' ? <AgentDesk data={data} /> :
      selected === 'review' ? <ReviewDesk data={data} /> :
      selected === 'themes' ? <Themes data={data} /> :
      selected === 'feeds' ? <FeedStatus data={data} /> :
        selected === 'controls' ? <Controls key={policy.revision} data={data} save={save} busy={busy} /> :
          <Queue data={data} save={save} busy={busy} />}
    <p className="signal-caption">仅供核查的研究线索。关联标的用于追踪产业影响，未评估预期收益，不构成交易建议。</p>
  </div>;
}
