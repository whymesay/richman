import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { BellRing, BrainCircuit, CalendarClock, CheckCircle2, Eye, RefreshCw, ShieldAlert, TrendingDown, TrendingUp } from 'lucide-react';
import { Link, useLoaderData, useRevalidator } from 'react-router';
import { stockPath } from '../stocks/contract';
import { FixtureBadge, UtcTime } from '../shared/display';
import { PageHeading } from '../shared/page-heading';
import { Notice } from '../shared/surfaces';
import { cleanupAutopilotPushSubscriptions, loadAutopilotPushConfig, removeAutopilotPushSubscription, saveAutopilotPreferences, saveAutopilotPushSubscription, sendAutopilotPushTest } from './api';
import { formatNumber, Panel, ratio, signed } from './ui';
import type { AutopilotAction, AutopilotActionKind, AutopilotBaseCurrency, AutopilotDashboard, AutopilotPreferences, AutopilotPushConfig, AutopilotRiskProfile } from './contract';
import type { loadAutopilot } from './api';
import './autopilot.css';

const actionLabel: Record<AutopilotActionKind, string> = {
  consider_buy: '可能要买 · 分批观察', consider_reduce: '可能要卖 · 减仓复核', hold: '继续持有', watch: '加入观察', review: '人工复核',
};
const confidenceLabel = { low: '低', medium: '中', high: '高' } as const;
const thesisStatusLabel = { watch: '跟踪中', supported: '暂获支持', challenged: '受到挑战', invalidated: '已失效' } as const;
const thesisActionLabel = { maintain: '保持假设', increase_review: '增加复核', reduce_risk: '降低风险', rebuild: '重建主题' } as const;
const riskProfileLabel: Record<AutopilotRiskProfile, string> = { defensive: '防守', balanced: '均衡', growth: '成长' };
const baseCurrencyLabel: Record<AutopilotBaseCurrency, string> = { USD: '美元', CNY: '人民币', HKD: '港元', EUR: '欧元', JPY: '日元', GBP: '英镑' };
const fxStatusLabel = { fresh: '实时', mixed: '部分缺失', missing: '缺失', demo: '演示' } as const;
const riskProfileDescription: Record<AutopilotRiskProfile, string> = {
  defensive: '降低触发分数，优先控制集中度和回撤。',
  balanced: '在风险控制和长期增长之间保持中性。',
  growth: '允许更高的研究信号权重，但仍受仓位上限约束。',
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

function browserNotificationKey() {
  return 'richman.autopilot.notification-ids';
}

function browserNotificationFingerprint(item: { id: string; kind: string; instrumentIds: string[]; action: string }) {
  return `${item.id}:${item.kind}:${item.instrumentIds.join(',')}:${item.action}`;
}

type BackgroundRegistration = ServiceWorkerRegistration & {
  periodicSync?: { register: (tag: string, options: { minInterval: number }) => Promise<void> };
};

function decodeApplicationServerKey(value: string) {
  const base64 = value.replace(/-/g, '+').replace(/_/g, '/');
  const padded = base64 + '='.repeat((4 - base64.length % 4) % 4);
  const binary = atob(padded);
  return Uint8Array.from(binary, character => character.charCodeAt(0));
}

function useAutopilotRefresh(data: AutopilotDashboard, refresh: () => void) {
  const [enabled, setEnabled] = useState(() => {
    try { return localStorage.getItem('richman.autopilot.enabled') !== '0'; } catch { return true; }
  });
  const initialized = useRef(false);
  const registration = useRef<ServiceWorkerRegistration | null>(null);
  const [permissionState, setPermission] = useState(() => typeof Notification === 'undefined' ? 'unsupported' : Notification.permission);
  const [backgroundState, setBackgroundState] = useState<'unsupported' | 'registered' | 'unavailable'>('unsupported');
  const [pushState, setPushState] = useState<'unsupported' | 'unsubscribed' | 'registered' | 'error'>(() => (
    typeof window !== 'undefined' && 'serviceWorker' in navigator && 'PushManager' in window ? 'unsubscribed' : 'unsupported'
  ));
  const [pushMessage, setPushMessage] = useState<string | null>(null);
  const [pushConfig, setPushConfig] = useState<AutopilotPushConfig | null>(null);
  useEffect(() => {
    if (!enabled) return undefined;
    const timer = window.setInterval(refresh, data.dataMode === 'live' ? 60 * 1000 : 5 * 60 * 1000);
    return () => window.clearInterval(timer);
  }, [data.dataMode, enabled, refresh]);

  async function ensurePushSubscription() {
    if (data.dataMode !== 'live' || !data.preferences.notifyBrowser || typeof Notification === 'undefined'
      || Notification.permission !== 'granted' || typeof navigator === 'undefined' || !('serviceWorker' in navigator)
      || !('PushManager' in window)) {
      setPushState('unsupported');
      return false;
    }
    try {
      const config = await loadAutopilotPushConfig();
      setPushConfig(config);
      if (!config.enabled || !config.publicKey) {
        setPushState('error');
        setPushMessage('服务端尚未启用 Web Push。');
        return false;
      }
      const serviceWorker = registration.current ?? await navigator.serviceWorker.register('/autopilot-sw.js', { scope: '/' });
      registration.current = serviceWorker;
      const current = await serviceWorker.pushManager.getSubscription();
      const subscription = current ?? await serviceWorker.pushManager.subscribe({
        userVisibleOnly: true,
        applicationServerKey: decodeApplicationServerKey(config.publicKey),
      });
      await saveAutopilotPushSubscription(subscription.toJSON());
      setPushConfig(await loadAutopilotPushConfig());
      setPushState('registered');
      setPushMessage('Web Push 已订阅此浏览器。');
      serviceWorker.active?.postMessage({ type: 'check-now' });
      return true;
    } catch {
      setPushState('error');
      setPushMessage('Web Push 订阅失败，请确认 Chrome 允许通知和后台活动。');
      return false;
    }
  }

  useEffect(() => {
    if (data.dataMode !== 'live' || !data.preferences.notifyBrowser || typeof navigator === 'undefined' || !('serviceWorker' in navigator)) {
      setBackgroundState('unsupported');
      return undefined;
    }
    let cancelled = false;
    void navigator.serviceWorker.register('/autopilot-sw.js', { scope: '/' }).then(async serviceWorker => {
      registration.current = serviceWorker;
      const background = serviceWorker as BackgroundRegistration;
      if (background.periodicSync) {
        try {
          await background.periodicSync.register('richman-autopilot', { minInterval: 15 * 60 * 1000 });
          if (!cancelled) setBackgroundState('registered');
        } catch {
          if (!cancelled) setBackgroundState('unavailable');
        }
      } else if (!cancelled) {
        setBackgroundState('unavailable');
      }
      serviceWorker.active?.postMessage({ type: 'check-now' });
      if (!cancelled && permissionState === 'granted') void ensurePushSubscription();
    }).catch(() => { if (!cancelled) setBackgroundState('unavailable'); });
    return () => { cancelled = true; };
  }, [data.dataMode, data.preferences.notifyBrowser, permissionState]);

  useEffect(() => {
    if (data.dataMode !== 'live' || !data.preferences.notifyBrowser || typeof Notification === 'undefined' || Notification.permission !== 'granted') return;
    let seen: string[] = [];
    try { seen = JSON.parse(localStorage.getItem(browserNotificationKey()) ?? '[]') as string[]; } catch { /* Ignore a malformed local preference. */ }
    const freshInstrumentIds = new Set(data.actions.filter(item => item.dataStatus === 'fresh').map(item => item.instrumentId));
    const priority = data.notifications.filter(item => item.level === 'priority'
      && item.instrumentIds.some(instrumentId => freshInstrumentIds.has(instrumentId)));
    const current = priority.map(browserNotificationFingerprint);
    const known = new Set(seen);
    if (!initialized.current) {
      initialized.current = true;
      try { localStorage.setItem(browserNotificationKey(), JSON.stringify(current.slice(0, 80))); } catch { /* Keep in-page alerts working. */ }
      return;
    }
    const fresh = priority.filter(item => !known.has(browserNotificationFingerprint(item)));
    if (fresh.length) {
      const first = fresh[0];
      try { new Notification(`Richman · ${first.title}`, { body: first.detail }); } catch { /* Keep the in-page inbox as the source of truth. */ }
    }
    try { localStorage.setItem(browserNotificationKey(), JSON.stringify(current.slice(0, 80))); } catch { /* Keep in-page alerts working. */ }
  }, [data, permissionState]);

  function toggle() {
    const next = !enabled;
    setEnabled(next);
    try { localStorage.setItem('richman.autopilot.enabled', next ? '1' : '0'); } catch { /* Keep this tab's setting. */ }
  }
  async function permission() {
    if (typeof Notification === 'undefined') return;
    if (Notification.permission !== 'default') {
      if (Notification.permission === 'granted') await ensurePushSubscription();
      return;
    }
    const next = await Notification.requestPermission();
    setPermission(next);
    if (next === 'granted') await ensurePushSubscription();
  }
  async function testPush() {
    setPushMessage('正在发送 Web Push 测试…');
    try {
      const result = await sendAutopilotPushTest();
      setPushConfig(await loadAutopilotPushConfig());
      setPushMessage(result.sent > 0 ? `测试通知已发送到 ${result.sent} 个浏览器订阅。` : '没有可用的 Chrome 订阅。');
    } catch {
      setPushMessage('测试通知发送失败。');
    }
  }
  async function resubscribePush() {
    try {
      const serviceWorker = registration.current ?? await navigator.serviceWorker.register('/autopilot-sw.js', { scope: '/' });
      registration.current = serviceWorker;
      const current = await serviceWorker.pushManager.getSubscription();
      if (current) {
        await removeAutopilotPushSubscription(current.toJSON()).catch(() => undefined);
        await current.unsubscribe().catch(() => undefined);
      }
      setPushState('unsubscribed');
      setPushMessage('正在重新订阅 Web Push…');
      await ensurePushSubscription();
    } catch {
      setPushState('error');
      setPushMessage('重新订阅失败，请检查浏览器通知权限。');
    }
  }
  async function cleanupPush() {
    setPushMessage('正在清理失效订阅…');
    try {
      const result = await cleanupAutopilotPushSubscriptions();
      setPushConfig(await loadAutopilotPushConfig());
      setPushMessage(result.removed > 0 ? `已清理 ${result.removed} 个失效订阅。` : '没有发现需要清理的失效订阅。');
    } catch {
      setPushMessage('失效订阅清理失败。');
    }
  }
  return { enabled, toggle, permission, permissionState, backgroundState, pushState, pushMessage, pushConfig, testPush, resubscribePush, cleanupPush };
}

function PortfolioSummary({ data }: { data: AutopilotDashboard }) {
  const { portfolio } = data;
  return <div className="autopilot-metrics">
    <div><span>统一基准市值</span><strong>{formatNumber(portfolio.marketValue)} <small>{portfolio.baseCurrency}</small></strong><small>汇率 {fxStatusLabel[portfolio.fxStatus]} · 风险覆盖 {ratio(portfolio.riskCoverageRatio)}</small></div>
    <div><span>今日损益</span><strong className={portfolio.dayPnl > 0 ? 'autopilot-positive' : portfolio.dayPnl < 0 ? 'autopilot-negative' : ''}>{signed(portfolio.dayPnl)}</strong>
      <small>{ratio(portfolio.dayReturnRatio)}</small></div>
    <div><span>浮动损益</span><strong className={portfolio.unrealizedPnl > 0 ? 'autopilot-positive' : portfolio.unrealizedPnl < 0 ? 'autopilot-negative' : ''}>{signed(portfolio.unrealizedPnl)}</strong>
      <small>{ratio(portfolio.unrealizedReturnRatio)}</small></div>
    <div><span>风险数据覆盖</span><strong>{portfolio.riskPositionCount}/{portfolio.positionCount}</strong>
      <small>{portfolio.fxMissingPositionCount ? `${portfolio.fxMissingPositionCount} 条缺少汇率` : portfolio.missingPositionCount ? `${portfolio.missingPositionCount} 条缺失` : 'fresh 可用'}</small></div>
  </div>;
}

function AutopilotSettings({ data, refresh }: { data: AutopilotDashboard; refresh: () => void }) {
  const [draft, setDraft] = useState<AutopilotPreferences>(data.preferences);
  const [saving, setSaving] = useState(false);
  const [message, setMessage] = useState<string | null>(null);
  useEffect(() => setDraft(data.preferences), [data.preferences]);
  function applyPreset(profile: AutopilotRiskProfile) {
    setDraft(current => ({ ...current, riskProfile: profile, ...riskProfilePreset[profile] }));
    setMessage(null);
  }
  async function submit(event: React.FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setSaving(true);
    setMessage(null);
    try {
      await saveAutopilotPreferences(draft);
      setMessage('已保存，新的触发线已用于下一次研判。');
      refresh();
    } catch (error) {
      setMessage(error instanceof Error && error.message === 'autopilot_preferences_changed'
        ? '配置已在其他标签页更新，请刷新后再保存。' : '配置保存失败，请稍后重试。');
    } finally {
      setSaving(false);
    }
  }
  return <Panel title="风险偏好与触发器" action={<span className="autopilot-panel-count">修订 {data.preferences.revision}</span>}>
    <form className="autopilot-settings" onSubmit={submit}>
      <div className="autopilot-risk-profiles" role="group" aria-label="风险偏好预设">
        {(Object.keys(riskProfileLabel) as AutopilotRiskProfile[]).map(profile => <button
          className={draft.riskProfile === profile ? 'autopilot-risk-chip is-active' : 'autopilot-risk-chip'}
          key={profile} type="button" onClick={() => applyPreset(profile)}>
          <strong>{riskProfileLabel[profile]}</strong><small>{riskProfileDescription[profile]}</small>
        </button>)}
      </div>
      <div className="autopilot-settings-fields">
        <label>风险偏好<select value={draft.riskProfile} onChange={event => setDraft(current => ({ ...current, riskProfile: event.target.value as AutopilotRiskProfile }))}>
          {(Object.keys(riskProfileLabel) as AutopilotRiskProfile[]).map(profile => <option value={profile} key={profile}>{riskProfileLabel[profile]}</option>)}
        </select></label>
        <label>净值基准币种<select value={draft.baseCurrency} onChange={event => setDraft(current => ({ ...current, baseCurrency: event.target.value as AutopilotBaseCurrency }))}>
          {(Object.keys(baseCurrencyLabel) as AutopilotBaseCurrency[]).map(currency => <option value={currency} key={currency}>{currency} · {baseCurrencyLabel[currency]}</option>)}
        </select></label>
        <label>单标的仓位上限 (%)<input type="number" min="5" max="100" step="0.5" value={draft.maxPositionWeightPct} onChange={event => setDraft(current => ({ ...current, maxPositionWeightPct: Number(event.target.value) }))} /></label>
        <label>买入观察阈值 (%)<input type="number" min="0.1" max="20" step="0.1" value={draft.buyThresholdPct} onChange={event => setDraft(current => ({ ...current, buyThresholdPct: Number(event.target.value) }))} /></label>
        <label>减仓复核阈值 (%)<input type="number" min="0.1" max="20" step="0.1" value={draft.reduceThresholdPct} onChange={event => setDraft(current => ({ ...current, reduceThresholdPct: Number(event.target.value) }))} /></label>
      </div>
      <div className="autopilot-settings-actions">
        <label className="autopilot-checkbox"><input type="checkbox" checked={draft.notifyBrowser} onChange={event => setDraft(current => ({ ...current, notifyBrowser: event.target.checked }))} />允许 live 行情触发浏览器提醒</label>
        <button className="research-primary" type="submit" disabled={saving}>{saving ? '保存中…' : '保存自动驾驶配置'}</button>
      </div>
      {message && <p className="autopilot-settings-message" role="status">{message}</p>}
    </form>
  </Panel>;
}

function ActionCard({ item, reportId }: { item: AutopilotAction; reportId: string | null }) {
  const evidence = item.evidenceIds.length ? `${item.evidenceIds.length} 条证据` : '暂无可引用证据';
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
    <p>{item.rationale}</p>
    <p className="autopilot-long-term"><strong>长线背景</strong> {longTerm}</p>
    {item.positionWeightPct !== null && <p className="autopilot-position-cap">当前仓位 {item.positionWeightPct.toFixed(1)}% · 上限 {item.positionCapPct.toFixed(1)}%</p>}
    <p className="autopilot-invalidation"><strong>失效条件</strong> {item.invalidation}</p>
    <footer><span>{item.dataStatus === 'demo' ? '样例数据' : item.dataStatus === 'stale' ? '行情已过期' : item.dataStatus === 'missing' ? '缺少行情' : '最新可用'} · {evidence}</span>
      <Link className="text-link" to={stockPath(item.instrumentId)}>查看标的 →</Link>{reportId && <span className="autopilot-report-ref">报告已归档</span>}
    </footer>
  </article>;
}

export function AutopilotPage() {
  const data = useLoaderData<typeof loadAutopilot>();
  const { state: revalidationState, revalidate } = useRevalidator();
  const refresh = useCallback(() => {
    if (revalidationState === 'idle') void revalidate();
  }, [revalidationState, revalidate]);
  const { enabled, toggle, permission, permissionState, backgroundState, pushState, pushMessage, pushConfig, testPush, resubscribePush, cleanupPush } = useAutopilotRefresh(data, refresh);
  const priority = useMemo(() => data.notifications.filter(item => item.level === 'priority'), [data.notifications]);
  const actions = data.actions.filter(item => ['consider_buy', 'consider_reduce', 'hold', 'watch', 'review'].includes(item.action));
  const primaryActions = actions.filter(item => item.action === 'consider_buy' || item.action === 'consider_reduce');
  return <div className="autopilot-page">
    <PageHeading title="AI 自动驾驶" description="把行情、持仓和长期投资主题合并成可复核的行动队列。所有线索均需人工确认，系统不会下单。">
      {data.dataMode === 'demo' && <FixtureBadge />}
      <button className="secondary-button" type="button" onClick={refresh} disabled={revalidationState !== 'idle'}><RefreshCw size={15} aria-hidden="true" />{revalidationState === 'idle' ? '刷新研判' : '更新中…'}</button>
      <button className={enabled ? 'research-primary' : 'research-ghost-link'} type="button" onClick={toggle}><BrainCircuit size={15} aria-hidden="true" />{enabled ? '自动驾驶已开' : '开启自动驾驶'}</button>
    </PageHeading>
    <div className="autopilot-status-line">
      <span><span className={`autopilot-dot autopilot-dot-${data.freshness}`} />数据状态 · {data.freshness === 'fresh' ? '最新可用' : data.freshness === 'mixed' ? '部分过期' : data.freshness === 'stale' ? '已过期' : '等待数据'}</span>
      <span>生成 <UtcTime value={data.generatedAt} /> · 截止 <UtcTime value={data.asOf} /></span>
      {data.dataMode === 'live' && permissionState !== 'granted' && permissionState !== 'unsupported' && <button className="autopilot-notify-button" type="button" onClick={permission}><BellRing size={14} aria-hidden="true" />订阅浏览器提醒</button>}
      {data.dataMode === 'live' && !data.preferences.notifyBrowser && <span className="autopilot-notify-muted"><BellRing size={14} aria-hidden="true" />浏览器提醒已关闭</span>}
      {data.dataMode === 'live' && data.preferences.notifyBrowser && permissionState === 'granted' && <span className="autopilot-notify-ready"><BellRing size={14} aria-hidden="true" />浏览器提醒已启用</span>}
      {data.dataMode === 'live' && data.preferences.notifyBrowser && permissionState === 'granted' && backgroundState === 'registered' && <span className="autopilot-notify-ready"><BellRing size={14} aria-hidden="true" />后台提醒已注册</span>}
      {data.dataMode === 'live' && data.preferences.notifyBrowser && permissionState === 'granted' && backgroundState === 'unavailable' && <span className="autopilot-notify-muted"><BellRing size={14} aria-hidden="true" />当前浏览器不支持后台检查</span>}
      {data.dataMode === 'live' && data.preferences.notifyBrowser && pushState === 'registered' && <button className="autopilot-notify-button" type="button" onClick={() => void testPush()}><BellRing size={14} aria-hidden="true" />测试 Web Push</button>}
      {data.dataMode === 'live' && data.preferences.notifyBrowser && permissionState === 'granted' && pushState !== 'registered' && <button className="autopilot-notify-button" type="button" onClick={() => void resubscribePush()}><BellRing size={14} aria-hidden="true" />重新订阅 Web Push</button>}
      {data.dataMode === 'live' && data.preferences.notifyBrowser && permissionState === 'granted' && pushConfig && <span className="autopilot-notify-muted">已订阅 {pushConfig.subscriptionCount} 个浏览器{pushConfig.failedCount ? ` · ${pushConfig.failedCount} 个失败` : ''}</span>}
      {data.dataMode === 'live' && data.preferences.notifyBrowser && permissionState === 'granted' && pushConfig && pushConfig.subscriptionCount > 0 && <button className="autopilot-notify-button" type="button" onClick={() => void cleanupPush()}>清理失效订阅</button>}
      {pushConfig?.lastError && <span className="autopilot-notify-muted" role="status">最近一次投递失败，系统会自动清理 404/410 订阅。</span>}
      {pushMessage && <span className="autopilot-notify-muted" role="status">{pushMessage}</span>}
    </div>
    {data.limitations.length > 0 && <div className="autopilot-limitations">
      <Notice tone="warning">{data.limitations[0]}{data.limitations.length > 1 && <details><summary>查看其余 {data.limitations.length - 1} 条限制</summary><ul>{data.limitations.slice(1).map(text => <li key={text}>{text}</li>)}</ul></details>}</Notice>
    </div>}
    <AutopilotSettings data={data} refresh={refresh} />
    <PortfolioSummary data={data} />
    <div className="autopilot-grid">
      <Panel title="现在需要关注" action={<span className="autopilot-panel-count">{priority.length} 条优先线索</span>}>
        {priority.length ? <div className="autopilot-inbox">{priority.map(item => <div className="autopilot-inbox-row" key={item.id}><span className="autopilot-inbox-mark"><ShieldAlert size={15} aria-hidden="true" /></span><div><strong>{item.title}</strong><p>{item.detail}</p><small>{item.action}</small></div></div>)}</div> : <Notice tone="success"><CheckCircle2 size={15} aria-hidden="true" />当前没有达到优先阈值的新线索，继续按计划复核。</Notice>}
      </Panel>
      <Panel title="长期复盘节奏" action={<CalendarClock size={16} aria-hidden="true" />}>
        <div className="autopilot-checkpoints">{data.checkpoints.map(item => <div className="autopilot-checkpoint" key={`${item.horizon}-${item.title}`}><span>{item.horizon === '1m' ? '1个月' : '1年'}</span><div><strong>{item.title}</strong><small>截止 <UtcTime value={item.dueAt} /></small><ul>{item.checklist.map(check => <li key={check}>{check}</li>)}</ul></div></div>)}</div>
      </Panel>
    </div>
    <Panel title="行动队列" action={<span className="autopilot-panel-count">先看买入与减仓，再看持有</span>}>
      {primaryActions.length === 0 && <Notice>当前没有达到买入或减仓阈值的标的。下面的持有和观察卡片用于长期跟踪。</Notice>}
      <div className="autopilot-actions">{actions.map(item => <ActionCard item={item} reportId={data.reportId} key={item.id} />)}</div>
    </Panel>
    <div className="autopilot-grid">
      <Panel title="投资主题变化" action={<Link className="text-link" to="/thesis">打开主题研究 →</Link>}>
        {data.theses.length ? <div className="autopilot-theses">{data.theses.map(item => <article key={item.thesisId}><div><strong>{item.title}</strong><span className={`autopilot-thesis-status autopilot-thesis-${item.status}`}>{thesisStatusLabel[item.status]}</span></div><p>{item.summary}</p><footer><span>{thesisActionLabel[item.action]}</span>{item.nextCheck && <span>下次 · {item.nextCheck}</span>}</footer></article>)}</div> : <Notice>尚未保存投资主题。把长期判断写成主题后，系统才能持续追踪支持证据和反证。</Notice>}
      </Panel>
      <Panel title="自动化原则">
        <ul className="autopilot-principles"><li>买入线索只代表分批观察，不代表立即成交。</li><li>卖出线索先检查主题失效、仓位集中和数据时效。</li><li>月度和年度判断优先于单日价格波动。</li><li>所有结论保留失效条件，证据不足时自动降级为观察。</li></ul>
      </Panel>
    </div>
    <p className="autopilot-caption">自动驾驶是本地研究工作流。它不会连接券商下单，也不会替你承担投资决策。实时提醒需要 live 数据和浏览器通知权限，页面关闭后的后台提醒还取决于浏览器是否允许周期同步。</p>
  </div>;
}
