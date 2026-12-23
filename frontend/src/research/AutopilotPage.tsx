import { useState } from 'react';
import { CalendarClock, CheckCircle2, Eye, RefreshCw, ShieldAlert, TrendingDown, TrendingUp } from 'lucide-react';
import { Link, useLoaderData, useSearchParams } from 'react-router';
import { SearchField } from '../shared/search-field';
import { instrumentMatch } from '../stocks/instrumentSearch';
import { stockPath } from '../stocks/contract';
import { FixtureBadge, UtcTime } from '../shared/display';
import { PageHeading } from '../shared/page-heading';
import { RefreshNotice, usePageRefresh } from '../shared/pageRefresh';
import { readPreference, remember } from '../shared/preferences';
import { Notice } from '../shared/surfaces';
import { AmountPrivacy, useHiddenAmounts } from './AmountPrivacy';
import { AutopilotAlerts } from './AutopilotAlerts';
import { readAutopilot, saveAutopilotPreferences, taskAnswerPath, type loadAutopilot } from './api';
import { agentTopicLabel, conditionResults, metricState, taskStatusLabel, verdictLabel } from './agentRecord';
import { reportPath, reportTasksPath, thesisPath } from './researchActions';
import { EvidenceLinks, formatNumber, Panel, periodLabel, ratio } from './ui';
import type {
  AutopilotAction, AutopilotActionKind, AutopilotBaseCurrency, AutopilotDashboard,
  AutopilotPreferences, AutopilotRiskProfile,
} from './contract';
import './autopilot.css';

const actionLabel: Record<AutopilotActionKind, string> = {
  consider_buy: '可能要买 · 分批观察', consider_reduce: '可能要卖 · 减仓复核', hold: '继续持有', watch: '加入观察', review: '人工复核',
};
const confidenceLabel = { low: '低', medium: '中', high: '高' } as const;
const thesisStatusLabel = { watch: '跟踪中', supported: '暂获支持', challenged: '受到挑战', invalidated: '已失效' } as const;
const thesisActionLabel = { maintain: '保持假设', increase_review: '增加复核', reduce_risk: '降低风险', rebuild: '重建主题' } as const;
const riskProfileLabel: Record<AutopilotRiskProfile, string> = { defensive: '防守', balanced: '均衡', growth: '成长' };
const baseCurrencyLabel: Record<AutopilotBaseCurrency, string> = { USD: '美元', CNY: '人民币', HKD: '港元', EUR: '欧元', JPY: '日元', GBP: '英镑' };
const fxStatusLabel = { fresh: '日线参考', mixed: '含历史参考', missing: '缺失', demo: '演示' } as const;
const riskProfileDescription: Record<AutopilotRiskProfile, string> = {
  defensive: '单标的上限 15%，提高买入观察门槛。',
  balanced: '单标的上限 25%，买入观察阈值 2%。',
  growth: '单标的上限 35%，买入观察阈值 1.5%。',
};
const trendLabel = { up: '向上', down: '向下', mixed: '混合', unknown: '样本不足' } as const;
const riskProfilePreset: Record<AutopilotRiskProfile, Pick<AutopilotPreferences, 'maxPositionWeightPct' | 'buyThresholdPct' | 'reduceThresholdPct'>> = {
  defensive: { maxPositionWeightPct: 15, buyThresholdPct: 3, reduceThresholdPct: 2 },
  balanced: { maxPositionWeightPct: 25, buyThresholdPct: 2, reduceThresholdPct: 2.5 },
  growth: { maxPositionWeightPct: 35, buyThresholdPct: 1.5, reduceThresholdPct: 3.5 },
};

function ActionIcon({ action }: { action: AutopilotActionKind }) {
  if (action === 'consider_buy') return <TrendingUp size={18} aria-hidden="true" />;
  if (action === 'consider_reduce') return <TrendingDown size={18} aria-hidden="true" />;
  if (action === 'hold') return <ShieldAlert size={18} aria-hidden="true" />;
  return <Eye size={18} aria-hidden="true" />;
}

function PortfolioSummary({ data }: { data: AutopilotDashboard }) {
  const { portfolio: p } = data;
  const hidden = useHiddenAmounts();
  const converted = p.pricedPositionCount - p.fxMissingPositionCount;
  const partial = converted < p.positionCount;
  const amount = (value: number | null, signed = true) => {
    if (hidden) return <strong>••••</strong>;
    if (value === null) return <strong>—</strong>;
    const tone = !signed || !value ? '' : value > 0 ? 'autopilot-positive' : 'autopilot-negative';
    return <strong className={tone}>{signed && value > 0 ? '+' : ''}{formatNumber(value)} <small>{p.baseCurrency}</small></strong>;
  };
  return <section className="autopilot-portfolio" aria-label="日线持仓估算">
    <div className="autopilot-status-line">
      <b>持仓 · 完整日线</b>
      <span>按研判时持仓数量估算</span>
      <Link className="text-link" to="/portfolio">查看实时持仓 →</Link>
    </div>
    {p.positionCount ? <div className="autopilot-metrics">
      <div><span>{partial ? '部分持仓市值' : '持仓市值'}</span>{amount(p.marketValue, false)}
        <small>已折算 {converted}/{p.positionCount} · 汇率{fxStatusLabel[p.fxStatus]}</small></div>
      <div><span>最近单日损益</span>{amount(p.dayPnl)}
        <small>{hidden ? '已隐藏' : p.dayEndAt && p.dayStartAt ?
          <>{ratio(p.dayReturnRatio)} · {p.dayStartAt.slice(5, 10)} 至 {p.dayEndAt.slice(5, 10)} UTC</> : '缺少同一时段的有效估值'}</small></div>
      <div><span>较成本浮动盈亏</span>{amount(p.unrealizedPnl)}
        <small>{hidden ? '已隐藏' : p.unrealizedPnl === null ? '成本或估值不完整' : ratio(p.unrealizedReturnRatio)}</small></div>
      <div><span>风险数据覆盖</span><strong>{p.riskPositionCount}/{p.positionCount}</strong>
        <small>{[p.fxMissingPositionCount && `${p.fxMissingPositionCount} 项缺汇率`,
          p.missingPositionCount && `${p.missingPositionCount} 项缺价格`,
          p.stalePositionCount && `${p.stalePositionCount} 项为历史参考`].filter(Boolean).join(' · ')
          || (p.fxStatus === 'mixed' ? '部分汇率仅供参考' : '已覆盖全部持仓')}</small></div>
    </div> : <p className="research-muted">暂无持仓，录入后可查看市值、损益与集中度。</p>}
    {!hidden && !!p.fxRates.length && <small className="research-muted">
      {p.fxRates.map(rate => `USD/${rate.quote} ${rate.rate} · ${rate.day}${rate.status === 'stale' ? ' 历史参考' : ''}`).join('　')}
    </small>}
  </section>;
}

function AutopilotSettings({ data, onSaved, refresh }: {
  data: AutopilotDashboard; onSaved: (next: AutopilotPreferences) => void; refresh: () => void;
}) {
  const [changes, setChanges] = useState<AutopilotPreferences | null>(null);
  const draft = changes ?? data.preferences;
  const [saving, setSaving] = useState(false);
  const [message, setMessage] = useState<string | null>(null);
  const conflict = draft.revision !== data.preferences.revision;
  function edit(values: Partial<AutopilotPreferences>) {
    setChanges({ ...draft, ...values });
    setMessage(null);
  }
  async function submit(event: React.FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (saving || conflict || !changes) return;
    setSaving(true);
    setMessage(null);
    try {
      const saved = await saveAutopilotPreferences(draft);
      setChanges(null);
      setMessage('偏好已保存。');
      onSaved(saved);
    } catch (error) {
      if (error instanceof Error && error.message === 'autopilot_preferences_changed') {
        setMessage('其他页面已保存修改，正在读取最新版本。');
        refresh();
      } else setMessage('配置保存失败，请稍后重试。');
    } finally {
      setSaving(false);
    }
  }
  return <details className="autopilot-settings-panel">
    <summary>风险偏好与提醒　{riskProfileLabel[data.preferences.riskProfile]} · {data.preferences.baseCurrency}
      <small>　{changes ? '未保存' : `修订 ${data.preferences.revision}`}</small>
    </summary>
    <form onSubmit={submit}>
      <fieldset className="autopilot-settings" disabled={saving}>
        <div className="autopilot-risk-profiles" role="group" aria-label="风险偏好预设">
          {(Object.keys(riskProfileLabel) as AutopilotRiskProfile[]).map(profile => <button
            className={draft.riskProfile === profile ? 'autopilot-risk-chip is-active' : 'autopilot-risk-chip'}
            key={profile} type="button" onClick={() => edit({ riskProfile: profile, ...riskProfilePreset[profile] })}>
            <strong>{riskProfileLabel[profile]}</strong><small>{riskProfileDescription[profile]}</small>
          </button>)}
        </div>
        <div className="autopilot-settings-fields">
          <label>风险偏好<select value={draft.riskProfile} onChange={event => edit({ riskProfile: event.target.value as AutopilotRiskProfile })}>
            {(Object.keys(riskProfileLabel) as AutopilotRiskProfile[]).map(profile => <option value={profile} key={profile}>{riskProfileLabel[profile]}</option>)}
          </select></label>
          <label>持仓基准币种<select value={draft.baseCurrency} onChange={event => edit({ baseCurrency: event.target.value as AutopilotBaseCurrency })}>
            {(Object.keys(baseCurrencyLabel) as AutopilotBaseCurrency[]).map(currency => <option value={currency} key={currency}>{currency} · {baseCurrencyLabel[currency]}</option>)}
          </select></label>
          <label>单标的仓位上限 (%)<input type="number" required min="5" max="100" step="0.5" value={draft.maxPositionWeightPct || ''} onChange={event => edit({ maxPositionWeightPct: Number(event.target.value) })} /></label>
          <label>买入观察阈值 (%)<input type="number" required min="0.1" max="20" step="0.1" value={draft.buyThresholdPct || ''} onChange={event => edit({ buyThresholdPct: Number(event.target.value) })} /></label>
          <label>减仓复核阈值 (%)<input type="number" required min="0.1" max="20" step="0.1" value={draft.reduceThresholdPct || ''} onChange={event => edit({ reduceThresholdPct: Number(event.target.value) })} /></label>
        </div>
        <div className="autopilot-settings-actions">
          <label className="autopilot-checkbox"><input type="checkbox" checked={draft.notifyBrowser} onChange={event => edit({ notifyBrowser: event.target.checked })} />允许正式行情触发浏览器提醒</label>
          {changes && <button className="secondary-button" type="button" onClick={() => {
            setChanges(null);
            setMessage(null);
          }}>{conflict ? '放弃草稿并载入最新配置' : '撤销修改'}</button>}
          <button className="research-primary" type="submit" disabled={!changes || saving || conflict}>{saving ? '保存中…' : '保存自动驾驶配置'}</button>
        </div>
      </fieldset>
      {conflict ? <Notice tone="warning">偏好已在其他页面更新。这里保留了未保存的草稿，请核对后再编辑。</Notice>
        : message && <p className="autopilot-settings-message" role="status">{message}</p>}
    </form>
  </details>;
}

function ActionCard({ item, reportId }: { item: AutopilotAction; reportId: string | null }) {
  const hidden = useHiddenAmounts();
  const longTerm = [
    typeof item.return1mPct !== 'number' ? null : `1个月 ${item.return1mPct >= 0 ? '+' : ''}${item.return1mPct.toFixed(2)}%`,
    typeof item.return1yPct !== 'number' ? null : `约1年 ${item.return1yPct >= 0 ? '+' : ''}${item.return1yPct.toFixed(2)}%`,
    `趋势 ${trendLabel[item.trend] ?? trendLabel.unknown}`,
  ].filter(Boolean).join(' · ');
  return <article className="autopilot-action-card" data-action={item.action}>
    <div className="autopilot-action-top"><span className="autopilot-action-icon"><ActionIcon action={item.action} /></span>
      <div><p className="autopilot-kicker">{actionLabel[item.action]} · {item.horizon === '1m' ? '一个月视角' : '一年视角'}</p>
        <h3>{item.symbol} <small>{item.name}</small></h3></div>
      <span className="autopilot-confidence">{confidenceLabel[item.confidence]} · {Math.round(item.score)}</span>
    </div>
    <p className="autopilot-action-headline">{item.headline}</p>
    {(!hidden || item.positionWeightPct === null) && <p>{item.rationale}</p>}
    <p className="autopilot-long-term"><strong>长线背景</strong> {longTerm}</p>
    {!hidden && item.positionWeightPct !== null && <p className="autopilot-position-cap">日线仓位 {item.positionWeightPct.toFixed(1)}% · 上限 {item.positionCapPct.toFixed(1)}%</p>}
    <p className="autopilot-invalidation"><strong>失效条件</strong> {item.invalidation}</p>
    <footer><span>{item.dataStatus === 'demo' ? '样例数据' : item.dataStatus === 'stale' ? '行情已过期' : item.dataStatus === 'missing' ? '缺少行情' : '日线可用'} · <UtcTime value={item.asOf} /></span>
      {reportId && !!item.reportEvidenceIds.length && <span>报告证据<EvidenceLinks ids={item.reportEvidenceIds} reportId={reportId} /></span>}
      <Link className="text-link" to={stockPath(item.instrumentId)}>查看 {item.symbol} 行情 →</Link>
    </footer>
  </article>;
}

const queueOptions = [
  ['all', '全部'], ['consider_buy', '建仓观察'], ['consider_reduce', '减仓复核'],
  ['hold', '继续持有'], ['watch', '加入观察'], ['review', '人工复核'],
] as const;

function ActionQueue({ actions, reportId }: Pick<AutopilotDashboard, 'actions' | 'reportId'>) {
  const [query, setQuery] = useSearchParams();
  const selected = queueOptions.find(([id]) => id === query.get('queue'))?.[0] ?? 'all';
  const text = query.get('q') ?? '';
  const matched = text.trim() ? actions.filter(item => instrumentMatch({
    ...item, assetClass: item.instrumentId.startsWith('CRYPTO:') ? 'crypto' : 'equity',
  }, text)) : actions;
  const rows = selected === 'all' ? matched : matched.filter(item => item.action === selected);
  function update(queue: string, search: string) {
    const next = new URLSearchParams(query);
    if (queue === 'all') next.delete('queue');
    else next.set('queue', queue);
    if (search) next.set('q', search);
    else next.delete('q');
    setQuery(next, { preventScrollReset: true, replace: queue === selected });
  }
  return <Panel title="行动队列" action={<span className="autopilot-panel-count" role="status">显示 {rows.length} / {actions.length}</span>}>
    {!actions.length ? <Notice>暂无可复核的完整日线。请前往<Link className="text-link" to="/watchlist">自选看板</Link>核对标的并生成研究报告。</Notice> : <>
      <div className="autopilot-queue-controls">
        <SearchField value={text} aria-label="搜索行动队列" placeholder="代码、名称或交易对" maxLength={120}
          onValueChange={value => update(selected, value)} />
        <select className="field-control" aria-label="行动类型" value={selected} onChange={event => update(event.target.value, text)}>
          {queueOptions.map(([id, label]) => <option key={id} value={id}>
            {label} · {id === 'all' ? matched.length : matched.filter(item => item.action === id).length}
          </option>)}
        </select>
      </div>
      {rows.length ? <div className="autopilot-actions">{rows.map(item =>
        <ActionCard item={item} reportId={reportId} key={item.id} />)}</div> :
        <Notice>当前筛选下没有匹配的标的。<button type="button" className="text-link" onClick={() => update('all', '')}>清除筛选</button></Notice>}
    </>}
  </Panel>;
}

const refreshKey = 'richman.autopilot.enabled';

function ReportResearch({ data, hidden }: { data: AutopilotDashboard; hidden: boolean }) {
  const research = data.reportResearch;
  if (!data.reportId || research?.reportId !== data.reportId || !research.total) return null;
  return <Panel title="本期自主研究" headingId="report-research-title" action={<Link className="text-link" to={reportTasksPath(data.reportId)}>
    查看全部 {research.total} 项 →
  </Link>}>
    {research.unverifiedOnPage > 0 && <p className="research-note">部分研究未通过归档核验，已隐藏相关结论。</p>}
    <ul className="research-list autopilot-research">
      {research.items.slice(0, 3).map(item => {
        const missed = item.checkResult === 'missed';
        const attention = missed || item.tracking?.verdict === 'challenged' || !!item.issue;
        return <li key={item.taskId} className="research-list-item">
          <span className="research-tag" data-tone={attention ? 'warn' : undefined}>
            {missed ? '条件' + conditionResults.missed : item.tracking ? verdictLabel[item.tracking.verdict] : taskStatusLabel(item)}
          </span>
          <div>
            <Link className="text-link" to={taskAnswerPath(item.taskId)}>{hidden ? agentTopicLabel(item.topic) : item.headline || item.reason}</Link>
            {!hidden && item.metricChecks?.filter(check => check.status !== 'pending').map(check =>
              <p className="research-muted" key={check.sourceTaskId}>指标复测 · {check.title} · {metricState[check.status]}</p>)}
            {!hidden && (item.issue || item.nextCheck) && <p className="research-muted">{item.issue || item.nextCheck}</p>}
          </div>
          <span className="research-meta">证据截止 <UtcTime value={item.asOf} /></span>
        </li>;
      })}
    </ul>
  </Panel>;
}

export function AutopilotPage() {
  const initial = useLoaderData<typeof loadAutopilot>();
  const [enabled, setEnabled] = useState(() => readPreference(refreshKey) !== '0');
  const [saved, setSaved] = useState<AutopilotPreferences>();
  const refresh = usePageRefresh(initial, (_, signal) => readAutopilot(signal),
    current => enabled ? current.dataMode === 'live' ? 60_000 : 300_000 : null);
  const pending = saved && saved.revision > refresh.data.preferences.revision;
  const data = pending ? { ...refresh.data, preferences: saved } : refresh.data;
  const hidden = useHiddenAmounts();
  const priority = data.notifications.filter(item => item.level === 'priority');
  function toggle() {
    remember(refreshKey, enabled ? '0' : '1');
    setEnabled(!enabled);
  }
  return <div className="autopilot-page">
    <PageHeading title="AI 自动驾驶" description="按完整日线、持仓和投资主题生成复核队列。所有线索都需人工确认，系统不会下单。">
      {data.dataMode === 'demo' && <FixtureBadge />}
      <AmountPrivacy scope="自动驾驶" />
      <button className="secondary-button" type="button" onClick={refresh.retry} disabled={refresh.paused || refresh.retrying}>
        <RefreshCw size={15} aria-hidden="true" />{refresh.retrying ? '更新中…' : '刷新面板'}
      </button>
      <button className={enabled ? 'research-primary' : 'secondary-button'} type="button" onClick={toggle}
        aria-pressed={enabled} aria-label="本页自动刷新">
        {enabled ? `自动刷新 · ${data.dataMode === 'live' ? '1' : '5'} 分钟` : '自动刷新已暂停'}
      </button>
    </PageHeading>
    <div className="autopilot-status-line">
      <span><span className={`autopilot-dot autopilot-dot-${data.freshness}`} />
        {data.dataMode === 'demo' ? '样例行情' : { fresh: '日线可用', mixed: '部分待核对', stale: '需更新日线', missing: '等待行情' }[data.freshness]}</span>
      <span>面板更新时间 <UtcTime value={data.generatedAt} seconds /></span>
      <Link className="text-link" to="/agents">后台调度{data.automatic ? '运行中' : '已暂停'} →</Link>
      {data.reportId && <Link className="text-link" to={reportPath(data.reportId)}>
        {data.reportPeriod && periodLabel[data.reportPeriod]}原报告 →
      </Link>}
    </div>
    <RefreshNotice subject="面板" refresh={refresh} />
    {pending && <Notice>新偏好已保存，面板仍显示上次研判。</Notice>}
    <PortfolioSummary data={data} />
    <ReportResearch data={data} hidden={hidden} />
    <AutopilotAlerts data={data} />
    <AutopilotSettings data={data} refresh={refresh.retry} onSaved={next => {
      setSaved(next);
      refresh.retry();
    }} />
    {data.limitations.length > 0 && <details className="autopilot-limitations">
      <summary>数据范围与限制 · {data.limitations.length} 项</summary>
      <ul>{data.limitations.map(text => <li key={text}>{text}</li>)}</ul>
    </details>}
    <div className="autopilot-grid">
      <Panel title="现在需要关注" action={<span className="autopilot-panel-count">{priority.length} 条优先线索</span>}>
        {priority.length ? <div className="autopilot-inbox">{priority.map(item => {
          const target = item.kind === 'thesis' ? '/thesis' : item.instrumentIds[0] ? stockPath(item.instrumentIds[0]) : '/agents';
          return <div className="autopilot-inbox-row" key={item.id}>
            <span className="autopilot-inbox-mark"><ShieldAlert size={15} aria-hidden="true" /></span>
            <div><strong>{item.title}</strong>{!hidden && <p>{item.detail}</p>}
              <Link className="text-link" to={target}>{item.action} →</Link>
            </div>
          </div>;
        })}</div> : data.freshness !== 'fresh' ? <Notice>暂无优先线索，部分行情仍待核对。</Notice> :
          <Notice tone="success"><CheckCircle2 size={15} aria-hidden="true" />当前没有达到优先阈值的新线索。</Notice>}
      </Panel>
      <Panel title="长期复盘节奏" action={<span className="autopilot-schedule"><CalendarClock size={16} aria-hidden="true" />美股交易日历</span>}>
        <div className="autopilot-checkpoints">{data.checkpoints.map(item => <div className="autopilot-checkpoint" key={`${item.horizon}-${item.title}`}><span>{item.horizon === '1m' ? '1个月' : '1年'}</span><div><strong>{item.title}</strong><small>下次复核 <UtcTime value={item.dueAt} /></small><ul>{item.checklist.map(check => <li key={check}>{check}</li>)}</ul></div></div>)}</div>
      </Panel>
    </div>
    <ActionQueue actions={data.actions} reportId={data.reportId} />
    <div className="autopilot-grid">
      <Panel title="投资主题变化" action={<Link className="text-link" to="/thesis">打开主题研究 →</Link>}>
        {data.theses.length ? <div className="autopilot-theses">{data.theses.map(item => <article key={item.thesisId}><div><strong><Link className="text-link" to={thesisPath(item.thesisId)}>{item.title}</Link></strong><span className={`autopilot-thesis-status autopilot-thesis-${item.status}`}>{thesisStatusLabel[item.status]}</span></div><p>{item.summary}</p><footer><span>{thesisActionLabel[item.action]}</span>{item.nextCheck && <span>下次 · {item.nextCheck}</span>}</footer></article>)}</div> : <Notice>尚未保存投资主题。把长期判断写成主题后，系统才能持续追踪支持证据和反证。</Notice>}
      </Panel>
      <Panel title="自动化原则">
        <ul className="autopilot-principles"><li>买入线索只代表分批观察，不代表立即成交。</li><li>卖出线索先检查主题失效、仓位集中和数据时效。</li><li>月度和年度判断优先于单日价格波动。</li><li>所有结论保留失效条件，证据不足时自动降级为观察。</li></ul>
      </Panel>
    </div>
    <p className="autopilot-caption">自动驾驶是本地研究工作流。它不会连接券商下单，也不会替你承担投资决策。本页自动刷新只控制面板读取。关闭页面后的通知取决于后台服务、浏览器权限和订阅状态。</p>
  </div>;
}
