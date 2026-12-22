import { useEffect, useRef, useState } from 'react';
import { Link, useLoaderData, useRevalidator, useSearchParams } from 'react-router';
import { ArrowLeft, RefreshCw, Sparkles } from 'lucide-react';
import { safeSourceUrl, UtcTime } from '../../shared/display';
import { stockPath } from '../../stocks/contract';
import { PageHeading } from '../../shared/page-heading';
import { Notice } from '../../shared/surfaces';
import { DataTable, Panel } from '../ui';
import { radarLink } from '../signals/api';
import { boardPath, historyPath, issuerReports, isCompany, path, radarMonitor, reviewPath, runResearch } from './api';
import type { loadClaude } from './api';
import type { ArchivedReading, ClaudeBudget, ClaudeRecord, ClaudeResult, Focus, Packet, PublicFact, ResearchPreview } from './contract';
import { EvidenceChanges } from './EvidenceChanges';
import { QuarterHistory } from './QuarterHistory';
import { PublicTool } from './PublicTool';
import { ClaimEvidence, RelatedClaims } from './ClaimEvidence';
import { CostLedger, usd } from './CostLedger';
import { exportEvidence, exportReading, labels } from './exportReading';
import { EtfFlows } from './EtfFlows';
import { Flows } from './Flows';
import { MonthlyHistory } from './MonthlyHistory';
import { MacroBrief } from './MacroBrief';
import { Meetings } from './Meetings';
import { Positions } from './Positions';
import { PositionRates } from './PositionRates';
import { TicDivergence } from './TicDivergence';
import { WorkingCapital } from './WorkingCapital';
import { PerShare } from './PerShare';
import { ProfitBridge } from './ProfitBridge';
import { Highlights } from './Highlights';
import { RealRates } from './RealRates';
import { RateHistory } from './RateHistory';
import { BalanceSheet } from './BalanceSheet';
import { AppleCashPanel } from './AppleCashPanel';
import { Statements } from './Statements';
import { AgentEvidence } from './AgentEvidence';
import { Receipt } from './Receipt';
import { SourceCatalog, requestCount } from './SourceCatalog';
import { micros, modelRoom } from './limitValues';
import { ArchiveBudget } from './ArchiveBudget';
import { PolicyPath } from './PolicyPath';
import { Reserves } from './Reserves';
import { directions, topics } from './topics';
import './claude.css';

const compactNames: Partial<Record<Focus, string>> = {
  reserves: '银行准备金', curve: '美债曲线', realRates: '实际利率', policy: '议息窗口', policyPath: '议息分解', positions: '期货持仓', cash: '现金流', balance: '资产负债', profitBridge: '利润分解', perShare: '每股收益', workingCapital: '营运资金',
};
const narrowNames: Partial<Record<Focus, string>> = {
  reserves: '准备金', inflation: '通胀就业', etf: 'ETF', positionRates: '利率净仓',
};
const problems: Record<string, string> = {
  research_local_only: '请通过本机 Richman 页面发起操作。',
  claude_archive_invalid: '本地留档与证据无法核对，已暂停重复付费。',
  claude_disabled: '当前后端未启用 Claude Code，或模型配置不可用。',
  claude_packet_changed: '数据、网关、模型或预算已变化，或已有其他调用。请重新核对预览。本次未发起新调用。',
  claude_source_changed: '来源、快照或可用请求次数已变化，本次没有发起下载。请核对更新后的预览。',
  claude_statement_unavailable: '这次会议已不在可核对的范围，请重读本地数据。',
  claude_busy: '已有研判正在生成，请稍后刷新本地结果。',
  claude_daily_limit: '今日预算不足，明天 UTC 零点后可重新使用。',
  claude_monthly_limit: '本月剩余额度不足。下月首日 UTC 零点重置。',
  claude_call_limit: '已达到单次估算限额，本次没有完整研判。',
  claude_login_required: 'Claude Code 尚未登录。请检查登录状态或本机网关配置。',
  claude_timeout: '模型响应超时，本次不会自动重试。',
  claude_invalid_response: '模型未返回完整的结构化研判，已丢弃结果。',
  claude_invalid_citations: '研判引用与本次证据不匹配，已丢弃结果。',
  claude_ineligible: '本次数据不符合发送条件，请核对数据来源和大小。',
};
const publishers: Record<string, string> = {
  fed_z1_etf: '美联储 Z.1 · ETF', h41_residual: '本机计算 · 其余负债与资本', sec_edgar: 'SEC EDGAR', treasury: '美国财政部', treasury_tic: '美国财政部 TIC', microsoft_ir: '微软投资者关系', apple_ir: '苹果合并财报 PDF',
  micron_ir: '美光 · GlobeNewswire', nvidia_ir: '英伟达 · NVIDIA Newsroom',
  treasury_tips: '美国财政部 · TIPS', treasury_spread: '本机计算 · 名义减实际',
  treasury_fomc: '美国财政部 · 收益率', federal_reserve: '美联储决议',
};
const refreshLabels: Record<ResearchPreview['provider'], string> = {
  etf: '同步 ETF 交易表', h41: '同步联储周报', local: '本地计算', tips: '同步实际利率',
  tic: '同步 TIC 资金', cftc: '同步 CFTC 持仓', sec: '同步 SEC 财报', nvidia_ir: '同步英伟达公告',
  fomc: '同步美联储日历',
  microsoft_ir: '同步微软公告', apple_ir: '同步苹果财报', micron_ir: '同步美光公告', fred: '同步月度数据', treasury: '同步财政部数据',
};
const number = new Intl.NumberFormat('zh-CN', { maximumFractionDigits: 4 });

function Curve({ facts }: { facts: PublicFact[] }) {
  const points = facts.filter(fact => fact.unit === '%' && fact.source === 'treasury');
  if (points.length !== 5) return null;
  const values = points.map(fact => fact.value);
  const min = Math.min(...values);
  const range = Math.max(...values) - min;
  const positions = points.map((point, i) => ({
    x: 38 + i * 115, y: range ? 112 - (point.value - min) * 78 / range : 75, point,
  }));
  const line = positions.map(({ x, y }) => x + ',' + y).join(' ');
  return <figure className="claude-curve">
    <figcaption>美国国债收益率 · {points[0].date}<span>按期限等距排列</span></figcaption>
    <svg viewBox="0 0 536 150" role="img" aria-label="五个期限的国债收益率曲线，详细数值见公开证据表">
      {[34, 73, 112].map(y => <line x1="14" x2="522" y1={y} y2={y} key={y} stroke="var(--border)" strokeDasharray="4 5" />)}
      <polygon fill="var(--accent-soft)" points={`38,121 ${line} 498,121`} />
      <polyline points={line} fill="none" stroke="var(--accent)" strokeWidth="2.5" />
      {positions.map(({ x, y, point }, i) => <g key={point.label} textAnchor="middle">
        <circle cx={x} cy={y} r="4" fill="var(--accent)" />
        <text x={x} y={y - 11} fill="var(--ink)" fontWeight="600">{point.value.toFixed(2)}%</text>
        <text x={x} y="143" fill="var(--secondary)">{['3 个月', '2 年', '5 年', '10 年', '30 年'][i]}</text>
      </g>)}
    </svg>
  </figure>;
}

function Facts({ packet, prompt, result }: { packet: Packet; prompt?: string; result?: ClaudeResult | null }) {
  return <Panel title="公开证据" headingId="claude-evidence" action={<div className="research-meta">{packet.facts.length} 项
    <button type="button" className="button-quiet" onClick={() => exportEvidence(packet)}>导出证据 CSV</button>
  </div>}>
    {prompt && <PublicTool key={prompt} packet={packet} prompt={prompt} result={result} />}
    <DataTable labels={['引用', '指标', '数值', '观测期间', '口径与来源']} numericColumns={[2]} caption="本次公开证据" stickyFirst>
      {packet.facts.map((fact, i) => {
        const url = safeSourceUrl(fact.url);
        const source = publishers[fact.source] ?? (fact.source.startsWith('cftc:') ? 'CFTC · ' + fact.source.slice(5) : fact.source);
        return <tr key={i} id={`fact-E${i + 1}`} tabIndex={-1}>
          <th scope="row">E{i + 1}</th>
          <td>{fact.label}</td>
          <td className="table-number">{number.format(fact.value)} {fact.unit}</td>
          <td>{fact.start && <>{fact.start} 至 </>}{fact.date}
            {fact.filed && <div className="research-muted">{fact.source === 'fed_z1_etf' ? '表格更新' : packet.focus === 'policyPath' || fact.source === 'treasury_fomc' ? '声明' :
              fact.source.endsWith('_ir') ? '公告' : '申报'} {fact.filed}</div>}</td>
          <td>{fact.basis}<br />{url ? <a className="text-link" target="_blank" rel="noreferrer" href={url}>{source} ↗</a> : source}</td>
        </tr>;
      })}
    </DataTable>
  </Panel>;
}

function Reading({ result, packet, archived, gatewayModel }: Pick<ArchivedReading, 'packet' | 'result'> & {
  archived?: boolean; gatewayModel?: string;
}) {
  return <Panel title="研判结果" headingId="claude-reading" action={<span className="research-tag">{archived ? '原始归档' : result.cached ? '已复用 · 无新调用' : '本次生成'}</span>}>
    <div className="research-meta"><strong>CLI 返回模型 · {result.model}</strong><UtcTime value={result.createdAt} /></div>
    {gatewayModel && gatewayModel !== result.model && <Notice tone="warning">
      网关配置与 CLI 回执的模型标识不同。配置为 {gatewayModel}，回执为 {result.model}。
      可能涉及别名、版本或多模型调用，请在下次付费前核对网关路由与账单。
    </Notice>}
    {(Object.keys(labels) as (keyof typeof labels)[]).map(key => {
      const section = result.reading[key];
      return <section className="claude-claim" key={key}>
        <h3>{labels[key]}</h3><p>{section.text}</p>
        <ClaimEvidence packet={packet} refs={section.refs} />
      </section>;
    })}
    {result.agent && <AgentEvidence trace={result.agent} packet={packet} />}
    <div className="research-meta">
      <span>CLI 估算 {usd(result.estimatedUsd)}</span>
      <span>输入 {result.inputTokens ?? '—'} · 输出 {result.outputTokens ?? '—'} tokens</span>
      <button type="button" className="button-quiet" onClick={() => exportReading({ result, packet }, topics[packet.focus])}>导出研判 TXT</button>
      {!archived && <Link className="text-link" to={historyPath(result.id)}>打开留档</Link>}
    </div>
  </Panel>;
}

function Budget({ budget, usage, demo, waiting }: {
  budget: ClaudeBudget; usage: ResearchPreview['publicUsage']; demo: boolean; waiting: boolean;
}) {
  const remaining = modelRoom(budget, budget.dailyLimitUsd == null ? null : micros(budget.dailyLimitUsd),
    budget.month?.limitUsd == null ? null : micros(budget.month.limitUsd));
  return <Panel title="模型与预算" headingId="claude-costs" action={<span className="research-tag">{budget.profile === 'local_gateway' ? '本机网关' : '直接登录'}</span>}>
    <p className="claude-model">Claude Code 配置模型 · {budget.configured ? budget.model : '未配置'}</p>
    {budget.gatewayReachable === false && <p className="research-note">本机网关未连接。仍可查看证据、费用和历史报告。</p>}
    <dl className="claude-budget">
      <div><dt>单次估算上限</dt><dd>{budget.callLimitUsd == null ? '不限' : usd(budget.callLimitUsd)}</dd></div>
      {budget.ledgerValid ? <>
        {budget.dailyLimitUsd == null ? <div><dt>每日模型预算</dt><dd>不限</dd></div> :
          <div><dt>今日预算占用</dt><dd>{usd(budget.reservedUsd)} / {usd(budget.dailyLimitUsd)}</dd></div>}
        {remaining !== null && remaining !== Infinity &&
          <div><dt>按预留额度今日最多还可调用</dt><dd>{remaining} 次</dd></div>}
        <div><dt>今日请求 {budget.callsToday} 次</dt><dd>成功 {budget.successesToday} · 失败 {budget.failedToday} · 进行中 {budget.pendingToday}</dd></div>
        <div><dt>今日 CLI 估算</dt><dd>{usd(budget.estimatedTodayUsd)}{budget.unpricedToday > 0 && ` · 另有 ${budget.unpricedToday} 次费用未知`}</dd></div>
      </> : <div><dt>模型费用</dt><dd>记录异常 · 已暂停新研判</dd></div>}
      {usage.ledgerValid ? <>
        <div><dt>今日公开数据请求</dt><dd>{usage.requestsToday} / {usage.dailyLimit} 次</dd></div>
        <div><dt>本月公开数据请求</dt><dd>{usage.requestsThisMonth}
          {usage.monthlyLimit !== null && ' / ' + usage.monthlyLimit} 次</dd></div>
        {usage.pendingThisMonth > usage.pendingRequests &&
          <div><dt>跨日在途公告另预留</dt><dd>{usage.pendingThisMonth - usage.pendingRequests} 次</dd></div>}
        {!!usage.pendingRequests && <div><dt>在途公告另预留</dt><dd>{usage.pendingRequests} 次</dd></div>}
        <div><dt>当前来源请求</dt><dd>{usage.sourceRequestsToday} 次</dd></div>
        <div><dt>已读取响应正文</dt><dd>{(usage.bodyBytesToday / 1024).toLocaleString('zh-CN', { maximumFractionDigits: 1 })} KiB</dd></div>
      </> : <div><dt>公开数据用量</dt><dd>记录异常 · 已暂停同步</dd></div>}
    </dl>
    {!demo && <ArchiveBudget disabled={waiting} budget={budget} publicUsage={usage} />}
    {usage.ledgerValid && budget.month && <CostLedger usage={budget.month} />}
    <p className="research-muted">仅统计本库公开研判，数据按实际 HTTP 请求计次。未设单次额度时按 CLI 已报告费用累计。设置单次额度后按预留和估算中的较高值占用预算，失败也保留预留。按 UTC 自然日和自然月重置。CLI 估算可能偏离实际账单，网关计费以服务商为准。</p>
  </Panel>;
}

function ArchiveList({ history, view }: { history: readonly ClaudeRecord[]; view: ResearchPreview }) {
  const [query] = useSearchParams();
  const scoped = query.get('archive') === 'topic';
  const before = query.get('before');
  const { packet } = view;
  if (!history.length && !scoped && !before) return null;
  function link(topic: boolean, cursor?: string, compare?: string) {
    const search = new URLSearchParams(query);
    search.delete('compare');
    search.delete('before');
    search.delete('archive');
    if (topic) search.set('archive', 'topic');
    if (cursor) search.set('before', cursor);
    if (compare) search.set('compare', compare);
    return path + '?' + search + (compare ? '#claude-comparison' : '#claude-history');
  }
  return <div id="claude-history">
    <Panel title={scoped ? '当前主题留档' : '研判留档'} action={<div className="research-actions">
      <Link className="text-link" to={link(!scoped)}>{scoped ? '全部主题' : '只看当前主题'}</Link>
      {before && <Link className="text-link" to={link(scoped)}>回到最新</Link>}
    </div>}>
      {!history.length && <p className="research-muted">{before ? '没有更早的留档。' : '当前主题暂无研判。'}</p>}
      <div className="claude-history">{history.map(row => <div key={row.id}>
        <Link to={historyPath(row.id)}>
          <strong>{row.subject} · {topics[row.focus]}</strong>
          <span>{row.model}</span><span>估算 {usd(row.estimatedUsd)}</span><UtcTime value={row.createdAt} />
        </Link>
        {packet.facts.length > 0 && row.subject === packet.subject && row.focus === packet.focus && row.id !== view.cached?.id &&
          <Link className="text-link" to={link(scoped, before ?? undefined, row.id)}>对照当前证据</Link>}
      </div>)}</div>
      {history.length === 30 && <Link className="text-link" to={link(scoped, history[29].id)}>查找更早留档</Link>}
    </Panel>
  </div>;
}

function Desk({ view, history, prior, selected }: {
  selected: boolean;
  view: ResearchPreview; history: readonly ClaudeRecord[]; prior: ArchivedReading | null;
}) {
  const { packet, budget, companies } = view;
  const [, setQuery] = useSearchParams();
  const revalidator = useRevalidator();
  const [consentId, setConsentId] = useState('');
  const confirmed = consentId === view.packetId;
  const [problem, setProblem] = useState('');
  const [generated, setGenerated] = useState('');
  const [busy, setBusy] = useState<'refresh' | 'analyze' | 'decision' | null>(null);
  const pending = useRef<AbortController | null>(null);
  useEffect(() => () => pending.current?.abort(), []);
  const company = isCompany(packet.focus);
  const issuers = companies.filter(key => issuerReports.includes(key));
  const waiting = !!busy || revalidator.state !== 'idle';
  const minimum = budget.callLimitUsd == null ? 1 : micros(budget.callLimitUsd);
  const exhausted = budget.dailyLimitUsd != null && micros(budget.reservedUsd) + minimum > micros(budget.dailyLimitUsd);
  const monthlyLimit = budget.month?.limitUsd != null &&
    micros(budget.month.reservedUsd) + minimum > micros(budget.month.limitUsd);
  function choose(focus: Focus, instrument?: string) {
    const available = focus === 'balance' ? issuers : companies;
    const preferred = company && available.includes(packet.subject) ? packet.subject : available[0];
    setQuery(isCompany(focus) ? { focus, instrument: instrument ?? preferred } : { focus });
  }
  async function run(action: 'refresh' | 'analyze' | 'decision', statementDate?: string) {
    if (waiting || pending.current || (action === 'analyze' && !confirmed)) return;
    const controller = new AbortController();
    pending.current = controller;
    setBusy(action);
    setProblem('');
    setConsentId('');
    try {
      const response = await runResearch(action, view, controller.signal, statementDate);
      if (!controller.signal.aborted && 'id' in response && !response.cached) setGenerated(response.id);
    } catch (error) {
      if (!controller.signal.aborted) setProblem(problems[error instanceof Error ? error.message : ''] ??
        (action === 'analyze' ? '服务暂不可用，请检查 Claude Code 登录与本机网关。不会自动重试。'
          : '本次同步未完成，请重读本地数据检查状态。不会自动重试。'));
    } finally {
      if (!controller.signal.aborted) {
        await revalidator.revalidate();
        if (controller.signal.aborted) return;
        pending.current = null;
        setBusy(null);
      }
    }
  }
  return <div className="research-stack claude-desk">
    <div className="claude-directions claude-topics" role="group" aria-label="研究方向">
      {directions.map(([title, keys]) => <div className="claude-direction" role="group" key={title} aria-label={title}>
        <span>{title}</span>
        {keys.map(key => <button key={key} type="button" className="secondary-button"
        aria-label={topics[key]} title={topics[key]} aria-pressed={key === packet.focus} disabled={waiting || (key === 'balance' ? !issuers.length : isCompany(key) && !companies.length)}
        onClick={() => choose(key)}>{narrowNames[key] ? <>
          <span className="wide-title">{compactNames[key] ?? topics[key]}</span>
          <span className="narrow-title">{narrowNames[key]}</span>
        </> : compactNames[key] ?? topics[key]}</button>)}
      </div>)}
    </div>
    {!packet.demo && <SourceCatalog view={view} />}
    <div className="research-grid research-grid-wide">
      <div className="research-stack">
        <Panel title={company ? topics[packet.focus] : packet.subject} action={company ?
          <label className="research-field"><span className="sr-only">财报标的</span>
            <select value={packet.subject} disabled={waiting} onChange={event => choose(packet.focus, event.currentTarget.value)}>
              {companies.map(id => <option key={id} value={id}>{id}</option>)}
            </select>
          </label> : view.fetchedAt && <span className="research-muted">采集于 <UtcTime value={view.fetchedAt} /></span>}>
          {company && view.fetchedAt && <p className="research-meta">采集于 <UtcTime value={view.fetchedAt} /></p>}
          <Highlights packet={packet} />
          {!!packet.facts.length && <nav aria-label="本页研判导航" className="research-actions claude-jumps">
            <a href="#claude-evidence" className="text-link">证据表 · {packet.facts.length} 项</a>
            <a href="#claude-costs" className="text-link">模型费用</a>
            {view.cached ? <a href="#claude-reading" className="text-link">查看研判</a>
              : <a href="#claude-input" className="text-link">核对输入</a>}
          </nav>}
          {packet.facts.length ? <details className="research-details">
            <summary>研究问题</summary><p className="research-note">{view.question}</p>
          </details> : <p className="research-note">{view.question}</p>}
          {packet.focus === 'curve' && <Curve facts={packet.facts} />}
          {view.notices.map(note => <p key={note} className="research-note">{note}</p>)}
          {view.checkedAt && view.checkedAt !== view.fetchedAt && <p className="research-note">
            <UtcTime value={view.checkedAt} /> 已核验公告未更新，复用原采集数据。
          </p>}
          <div className="research-actions">
            {!packet.demo && view.provider !== 'local' && <button type="button" className="secondary-button"
              disabled={waiting || !view.refreshable || !view.refreshId} onClick={() => void run('refresh')}>
              <RefreshCw size={15} aria-hidden="true" />{busy === 'refresh' ? '同步中…' : refreshLabels[view.provider]}
            </button>}
            {company && <>
              <Link className="text-link" to={stockPath(packet.subject)}>查看行情</Link>
              <Link className="text-link" to={'/earnings?' + new URLSearchParams({ instrument: packet.subject })}>财报日历</Link>
              {view.provider === 'sec' && <Link className="text-link" to="/settings?section=news">设置 SEC 披露</Link>}
            </>}
            {['curve', 'policy', 'inflation', 'reserves'].includes(packet.focus) && <Link className="text-link" to="/macro">宏观经济</Link>}
            {['policy', 'policyPath', 'positionRates', 'realRates'].includes(packet.focus) && <Link className="text-link" to={path}>查看或同步美债曲线</Link>}
            {packet.focus === 'policyPath' && <>
              <Link className="text-link" to={path + '?focus=policy'}>核对议息日历</Link>
              <Link className="text-link" to={path + '?focus=realRates'}>核对实际利率</Link>
            </>}
            {packet.focus === 'positionRates' && <Link className="text-link" to={path + '?focus=positions'}>查看期货持仓水平</Link>}
            {['etf', 'positions', 'flows'].includes(packet.focus) && <Link className="text-link" to="/risk">风险与资金</Link>}
            <button type="button" className="button-quiet" disabled={waiting}
              onClick={() => { setConsentId(''); setProblem(''); void revalidator.revalidate(); }}>重读本地数据</button>
          </div>
          {!packet.demo && view.publicUsage.minRequests > 0 && <p className="research-meta">
            完成同步预计 {requestCount(view.publicUsage)} 次数据请求 · 不调用模型
          </p>}
          {view.nextAttempt && !view.refreshable && <p className="research-meta">冷却结束 <UtcTime value={view.nextAttempt} /></p>}
        </Panel>
        {view.cached && <Reading packet={packet} result={generated === view.cached.id ? { ...view.cached, cached: false } : view.cached}
          gatewayModel={budget.profile === 'local_gateway' && budget.configured ? budget.model : undefined} />}
        {!view.cached && <RelatedClaims key={view.packetId} packet={packet} reports={view.related} />}
        <EvidenceChanges key={selected ? prior?.result.id : 'auto'} packet={packet} prior={prior}
          selected={selected} sync={view.previousSync} />
        <Reserves packet={packet} history={view.reserveHistory} />
        {view.monthlyHistory && <MonthlyHistory rows={view.monthlyHistory} />}
        <PolicyPath packet={packet} />
        <MacroBrief packet={packet} />
        {view.realRateHistory && <RealRates rows={view.realRateHistory} fetchedAt={view.rateFetchedAt} />}
        {view.rateHistory && <RateHistory history={view.rateHistory} />}
        {packet.focus === 'policy' && <Meetings events={view.meetingWindows} fetchedAt={view.rateFetchedAt}
          disabled={waiting} readDecision={stamp => void run('decision', stamp)} />}
        <EtfFlows packet={packet} history={view.etfHistory} />
        {view.flowHistory && <Flows history={view.flowHistory} />}
        {view.positionHistory && <Positions series={view.positionHistory} />}
        {view.positionWindows && <PositionRates key={view.positionWindows[0]?.end} windows={view.positionWindows} fetchedAt={view.rateFetchedAt} />}
        {view.appleCash && <AppleCashPanel study={view.appleCash} />}
        {company && <Statements packet={packet} />}
        {!packet.demo && packet.focus === 'quality' && packet.facts.length > 0 &&
          ['nvidia_ir', 'microsoft_ir', 'apple_ir', 'micron_ir'].includes(view.provider) &&
          <QuarterHistory packet={packet} disabled={waiting} key={view.packetId} />}
        <BalanceSheet packet={packet} />
        <ProfitBridge packet={packet} />
        <PerShare packet={packet} />
        <WorkingCapital packet={packet} />
      </div>
      <div className="research-stack">
        <Budget budget={budget} usage={view.publicUsage} demo={packet.demo} waiting={waiting} />
        <Panel title="发送前核对" headingId="claude-input" action={<span className="research-muted">{view.promptBytes.toLocaleString()} 字节</span>}>
          <p className="research-note">仅发送本页公开数值、口径及固定研究问题。持仓、个人备注、新闻正文、密钥和来源链接不进入研究提示词。CLI 可附带会话标识和临时工作目录名。</p>
          <details className="research-details"><summary>查看完整研究提示词</summary>
            <pre className="claude-prompt">{view.instructions}{'\n\n'}{view.prompt}</pre>
          </details>
          {problem && <Notice tone="warning" announce="assertive">{problem}</Notice>}
          {view.cached ? <p className="research-note">已找到同一配置、问题和证据的留档。实际模型为 {view.cached.model}，查看不计新调用。</p> :
            !budget.ledgerValid ? <Notice tone="warning">请先核对本地费用记录。</Notice> :
            budget.callLimitUsd === 0 ? <Notice tone="warning">单次模型上限为零，已暂停新研判。可在模型与预算里查看设置。</Notice> :
            !budget.installed || !budget.enabled || !budget.configured ? <p className="research-note">
              {!budget.installed ? '服务端未安装 Claude Code。' : !budget.configured ? '本机网关配置不完整。' : '当前仅预览。需在后端启动时启用 Claude Code。'}
            </p> : budget.gatewayReachable === false ?
            <Notice tone="warning">本机网关未连接，恢复后刷新预览即可研判。</Notice> :
            budget.dailyLimitUsd === 0 || budget.month?.limitUsd === 0 ? <Notice tone="warning">已暂停新研判。可查看本库限额。</Notice> :
            monthlyLimit ? <Notice tone="warning">{problems.claude_monthly_limit}</Notice> :
            exhausted ? <Notice tone="warning">今日剩余额度不足，仍可查看归档。</Notice> :
            view.eligible && <>
              <label className="claude-consent"><input type="checkbox" checked={confirmed} disabled={waiting}
                onChange={event => setConsentId(event.currentTarget.checked ? view.packetId : '')} />
                允许本次将以上公开数据交给 {budget.model} 分析，{budget.callLimitUsd == null ? '未设单次上限' : '预留 ' + usd(budget.callLimitUsd)}。实际模型以 CLI 返回为准。</label>
              <button className="research-primary" type="button" disabled={waiting || !confirmed} aria-busy={busy === 'analyze'}
                onClick={() => void run('analyze')}>
                <Sparkles size={15} aria-hidden="true" />{busy === 'analyze' ? '正在研判…' : '生成一次研判'}
              </button>
            </>}
        </Panel>
      </div>
    </div>
    {!!packet.facts.length && <>
      <Facts packet={packet} prompt={view.eligible ? view.prompt : undefined} result={view.cached} />
      <div className="research-actions">
        <a href="#claude-costs" className="text-link">核对费用与额度</a>
        {view.cached ? <a href="#claude-reading" className="text-link">返回研判结果</a>
          : <a href="#claude-input" className="text-link">核对模型输入</a>}
      </div>
    </>}
    <ArchiveList view={view} history={history} />
  </div>;
}

export function ClaudePage() {
  const data = useLoaderData<typeof loadClaude>();
  const monitor = data.archive && radarMonitor(data.archive.packet.focus);
  const returnPath = data.archive && isCompany(data.archive.packet.focus)
    ? `${path}?focus=${data.archive.packet.focus}&instrument=${encodeURIComponent(data.archive.packet.subject)}`
    : data.archive ? `${path}?focus=${data.archive.packet.focus}` : '/workspace';
  return <>
    <PageHeading title={data.archive ? '研判留档' : '公开数据研判'}
      description={data.archive ? '按生成时的证据和模型回看。' : '用 Claude Code 研究公开资料。浏览和同步数据不会调用模型。'}>
      <Link className="research-ghost-link" to={boardPath}>投研速览</Link>
      <Link className="research-ghost-link" to={reviewPath}>研判复核</Link>
      <Link className="research-ghost-link" to={monitor || returnPath}>
        <ArrowLeft size={16} aria-hidden="true" />{monitor ? '主动预警' : data.archive ? '公开数据研判' : 'AI 研究工作台'}
      </Link>
    </PageHeading>
    {data.archive ? <div className="research-stack claude-desk">
      <h2>{data.archive.packet.subject} · {topics[data.archive.packet.focus]}</h2>
      <div className="research-actions">
        {data.archive.radarEventId && <Link className="text-link" to={radarLink(data.archive.radarEventId)}>
          回看预警和后续复核
        </Link>}
        {!monitor && <Link className="text-link" to={returnPath + '&compare=' + encodeURIComponent(data.archive.result.id) + '#claude-comparison'}>
          对照当前证据
        </Link>}
        <Link className="text-link" to={reviewPath + '?' + new URLSearchParams({ recordId: data.archive.result.id })}>
          跟进这份研判
        </Link>
      </div>
      <Reading packet={data.archive.packet} result={data.archive.result} archived
        gatewayModel={data.archive.receipt?.profile === 'local_gateway' ? data.archive.receipt.configuredModel : undefined} />
      <Receipt archive={data.archive} />
      <Statements packet={data.archive.packet} />
      <BalanceSheet packet={data.archive.packet} />
      <EtfFlows packet={data.archive.packet} history={null} />
      <Reserves packet={data.archive.packet} history={null} />
      <PolicyPath packet={data.archive.packet} />
      <MacroBrief packet={data.archive.packet} archived />
      <ProfitBridge packet={data.archive.packet} />
      <PerShare packet={data.archive.packet} />
      <TicDivergence packet={data.archive.packet} />
      <WorkingCapital packet={data.archive.packet} />
      <Facts packet={data.archive.packet} prompt={data.archive.receipt?.prompt} result={data.archive.result} />
    </div> : <Desk key={data.view.packet.focus + data.view.packet.subject + (data.selected ? data.prior?.result.id : '')} selected={data.selected}
      view={data.view} history={data.history} prior={data.prior} />}
  </>;
}
