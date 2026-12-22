import { useEffect, useRef, useState } from 'react';
import { BellRing } from 'lucide-react';
import {
  checkAutopilotPushSubscription, cleanupAutopilotPushSubscriptions, loadAutopilotPushConfig, removeAutopilotPushSubscription,
  saveAutopilotPushSubscription, sendAutopilotPushTest,
} from './api';
import type { AutopilotDashboard, AutopilotPushConfig } from './contract';

type BackgroundRegistration = ServiceWorkerRegistration & {
  periodicSync?: {
    register: (tag: string, options: { minInterval: number }) => Promise<void>;
    unregister: (tag: string) => Promise<void>;
  };
};

function decodeApplicationServerKey(value: string) {
  const base64 = value.replace(/-/g, '+').replace(/_/g, '/');
  const padded = base64 + '='.repeat((4 - base64.length % 4) % 4);
  return Uint8Array.from(atob(padded), character => character.charCodeAt(0));
}

type Registration = 'none' | 'local' | 'active' | 'failed';

async function checkRegistration(worker: BackgroundRegistration, signal: AbortSignal): Promise<Registration> {
  const current = await worker.pushManager.getSubscription();
  signal.throwIfAborted();
  if (!current) return 'none';
  const status = await checkAutopilotPushSubscription(current.toJSON(), signal);
  signal.throwIfAborted();
  return !status.registered ? 'local' : status.failed ? 'failed' : 'active';
}

const syncTag = 'richman-autopilot';
const readPermission = () => typeof Notification === 'undefined' ? 'unsupported' : Notification.permission;

function usePageAlerts(data: AutopilotDashboard, active: boolean) {
  const previous = useRef<{ revision: number; keys: Set<string> }>(undefined);
  useEffect(() => {
    if (!active) {
      previous.current = undefined;
      return;
    }
    const fresh = new Set(data.actions.filter(item => item.dataStatus === 'fresh').map(item => item.instrumentId));
    const current = data.notifications.filter(item => item.level === 'priority' && item.instrumentIds.some(id => fresh.has(id)))
      .map(item => JSON.stringify([item.id, item.kind, item.instrumentIds, item.action]));
    const last = previous.current;
    previous.current = { revision: data.preferences.revision, keys: new Set(current) };
    if (!last || last.revision !== data.preferences.revision || !current.some(key => !last.keys.has(key))) return;
    try {
      new Notification('Richman · 研究提醒', { body: '有新的优先线索，请打开终端复核。', tag: syncTag });
    } catch { /* The in-page inbox remains available. */ }
  }, [data, active]);
}

export function AutopilotAlerts({ data }: { data: AutopilotDashboard }) {
  const [permission, setPermission] = useState(readPermission);
  const [message, setMessage] = useState('');
  const [busy, setBusy] = useState(false);
  const [attempt, setAttempt] = useState(0);
  const [config, setConfig] = useState<AutopilotPushConfig>();
  const [state, setState] = useState<Registration>('none');
  const subscribed = state === 'active' || state === 'failed';
  const [periodic, setPeriodic] = useState(false);
  const registration = useRef<BackgroundRegistration | null>(null);
  const controller = useRef<AbortController | null>(null);
  const live = data.dataMode === 'live';
  const enabled = live && data.preferences.notifyBrowser;
  const allowed = enabled && permission === 'granted';
  usePageAlerts(data, allowed && state !== 'active');

  useEffect(() => {
    const check = () => setPermission(readPermission());
    window.addEventListener('focus', check);
    return () => window.removeEventListener('focus', check);
  }, []);

  useEffect(() => {
    setConfig(undefined);
    setState('none');
    setPeriodic(false);
    setMessage('');
    setBusy(false);
    if (!live || !('serviceWorker' in navigator)) return;
    if (!allowed) {
      void navigator.serviceWorker.getRegistration('/').then(worker =>
        (worker as BackgroundRegistration | undefined)?.periodicSync?.unregister(syncTag)).catch(() => undefined);
      return;
    }
    const active = new AbortController();
    controller.current = active;
    const { signal } = active;
    async function setUp() {
      const worker: BackgroundRegistration = await navigator.serviceWorker.register('/autopilot-sw.js', { scope: '/' });
      signal.throwIfAborted();
      registration.current = worker;
      if ('PushManager' in window && worker.pushManager) {
        const settings = await loadAutopilotPushConfig(signal);
        signal.throwIfAborted();
        const current = settings.enabled && settings.publicKey ? await checkRegistration(worker, signal) : 'none';
        signal.throwIfAborted();
        setState(current);
        setConfig(settings);
        if (current === 'active' || current === 'failed') {
          await worker.periodicSync?.unregister(syncTag).catch(() => undefined);
          return;
        }
      }
      if (worker.periodicSync) {
        try {
          await worker.periodicSync.register(syncTag, { minInterval: 15 * 60 * 1000 });
          if (!signal.aborted) setPeriodic(true);
        } catch { /* Periodic background sync depends on browser support and engagement. */ }
      }
    }
    void setUp().catch(() => {
      if (!signal.aborted) setMessage('后台提醒不可用，本页仍会显示新线索。');
    });
    return () => {
      active.abort();
      registration.current = null;
      controller.current = null;
    };
  }, [allowed, live, enabled, attempt]);

  async function request() {
    if (readPermission() !== 'default') return setPermission(readPermission());
    try {
      const next = await Notification.requestPermission();
      setPermission(next);
      setMessage(next === 'default' ? '尚未授权浏览器通知。' : '');
    } catch { setMessage('无法申请通知权限，请检查浏览器的网站设置。'); }
  }

  async function perform(action: 'subscribe' | 'unsubscribe' | 'test' | 'cleanup') {
    const worker = registration.current;
    const signal = controller.current?.signal;
    if (busy || !worker || !signal || !allowed) return;
    setBusy(true);
    setMessage('');
    try {
      if (action === 'subscribe' && config?.publicKey) {
        const subscription = await worker.pushManager.getSubscription() ?? await worker.pushManager.subscribe({
          userVisibleOnly: true, applicationServerKey: decodeApplicationServerKey(config.publicKey),
        });
        signal.throwIfAborted();
        setState('local');
        const saved = await saveAutopilotPushSubscription(subscription.toJSON(), signal);
        signal.throwIfAborted();
        setConfig(saved);
        setState('active');
        setPeriodic(false);
        await worker.periodicSync?.unregister(syncTag).catch(() => undefined);
      } else if (action === 'unsubscribe') {
        const subscription = await worker.pushManager.getSubscription();
        if (subscription) {
          const removed = await removeAutopilotPushSubscription(subscription.toJSON(), signal);
          signal.throwIfAborted();
          setConfig(removed);
          setState('local');
          if (!await subscription.unsubscribe() && await worker.pushManager.getSubscription()) {
            return setMessage('服务端已取消，请重试移除浏览器中的本机订阅。');
          }
        }
        setAttempt(value => value + 1);
      } else {
        if (action === 'test') {
          const result = await sendAutopilotPushTest(signal);
          setMessage(result.sent ? `测试通知已发至 ${result.sent} 个订阅。` : '没有成功投递，请检查订阅状态。');
        } else {
          const result = await cleanupAutopilotPushSubscriptions(signal);
          setMessage(result.removed ? `已清理 ${result.removed} 个失效订阅。` : '没有失效订阅。');
        }
        const settings = await loadAutopilotPushConfig(signal);
        const current = await checkRegistration(worker, signal);
        setConfig(settings);
        setState(current);
      }
    } catch {
      if (!signal.aborted) setMessage('未能完成操作，请检查浏览器权限和服务状态。');
    } finally {
      if (!signal.aborted) setBusy(false);
    }
  }

  if (!live) return null;
  return <div className="autopilot-status-line" role="group" aria-label="浏览器提醒">
    <span><BellRing size={14} aria-hidden="true" />{!enabled ? '浏览器提醒已关闭' :
      permission === 'denied' ? '通知被浏览器阻止，请在网站权限中允许通知。' :
      permission === 'unsupported' ? '此环境不支持浏览器通知。' :
      permission === 'default' ? '尚未授权通知' : state === 'failed' ? '上次 Web Push 投递失败，本页提醒仍开启' :
      subscribed ? '此浏览器已订阅 Web Push' : state === 'local' ? '浏览器已有本机订阅，服务端未登记' :
      periodic ? '本页提醒已开 · 已注册后台检查' : '本页提醒已开'}</span>
    {enabled && permission === 'default' && <button className="text-link" type="button" onClick={request}>允许浏览器提醒</button>}
    {allowed && config && <>
      {config.enabled && config.publicKey ? <>
        {!subscribed && <button className="text-link" type="button" disabled={busy} onClick={() => perform('subscribe')}>
          {state === 'local' ? '重新登记 Web Push' : '订阅 Web Push'}
        </button>}
        {state !== 'none' && <button className="text-link" type="button" disabled={busy} onClick={() => perform('unsubscribe')}>
          取消本机 Web Push
        </button>}
        {config.subscriptionCount > 0 && <button className="text-link" type="button" disabled={busy} onClick={() => perform('test')}>
          向全部 {config.subscriptionCount} 个订阅发送测试
        </button>}
        {config.failedCount > 0 && <button className="text-link" type="button" disabled={busy} onClick={() => perform('cleanup')}>清理失效订阅</button>}
      </> : <span>服务端未启用 Web Push。</span>}
    </>}
    {message && <span role="status">{message}</span>}
    {message && allowed && !config && <button className="text-link" type="button" onClick={() => setAttempt(value => value + 1)}>重试后台注册</button>}
  </div>;
}
