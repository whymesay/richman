import { useEffect, useRef, useState } from 'react';
import { BellRing } from 'lucide-react';
import { decodeApplicationServerKey } from '../../shared/webPush';
import { marketDevice, readMarketPush, testMarketPush } from './api';
import type { DeviceRegistration, MarketPushConfig } from './contract';

export function MarketPush() {
  const [open, setOpen] = useState(false);
  return <div className="market-push">
    <button className="text-link" type="button" aria-expanded={open} onClick={() => setOpen(!open)}>
      <BellRing size={15} aria-hidden="true" />浏览器与手机推送
    </button>
    {open && <DeviceControls />}
  </div>;
}

function DeviceControls() {
  const supported = window.isSecureContext && 'serviceWorker' in navigator && 'PushManager' in window && 'Notification' in window;
  const [config, setConfig] = useState<MarketPushConfig>();
  const [device, setDevice] = useState<DeviceRegistration>();
  const [message, setMessage] = useState('');
  const [busy, setBusy] = useState(false);
  const [attempt, retry] = useState(0);
  const controller = useRef<AbortController>(null);
  useEffect(() => {
    if (!supported) return;
    const request = new AbortController();
    const { signal } = request;
    controller.current = request;
    async function check() {
      const settings = await readMarketPush(signal);
      const worker = await navigator.serviceWorker.getRegistration('/');
      const current = await worker?.pushManager.getSubscription();
      const state = current ? await marketDevice(current, 'status', signal) : undefined;
      if (signal.aborted) return;
      setDevice(state);
      setConfig(settings);
    }
    void check().catch(() => { if (!signal.aborted) setMessage('无法检查订阅状态。'); });
    return () => request.abort();
  }, [supported, attempt]);

  async function perform(action: 'enable' | 'disable' | 'test') {
    const signal = controller.current?.signal;
    if (!signal || !config || busy) return;
    setBusy(true);
    setMessage('');
    try {
      if (action === 'enable') {
        const permission = Notification.permission === 'default' ? await Notification.requestPermission() : Notification.permission;
        if (permission !== 'granted') return setMessage('未获得通知权限，请在浏览器的网站设置中允许通知。');
      }
      signal.throwIfAborted();
      await navigator.serviceWorker.register('/autopilot-sw.js', { scope: '/' });
      const worker = await navigator.serviceWorker.ready;
      let current = await worker.pushManager.getSubscription();
      signal.throwIfAborted();
      if (!current && action === 'enable' && config.publicKey) {
        current = await worker.pushManager.subscribe({
          userVisibleOnly: true, applicationServerKey: decodeApplicationServerKey(config.publicKey),
        });
      }
      if (!current) {
        setDevice(undefined);
        return setMessage('当前浏览器没有订阅。');
      }
      if (action === 'test') {
        const result = await testMarketPush(current, signal);
        if (signal.aborted) return;
        const state = await marketDevice(current, 'status', signal);
        setDevice(state);
        setMessage(result.sent ? '推送服务已接收测试，请查看此设备的系统通知。' : '测试未送达，请检查权限或重新订阅。');
      } else {
        const state = await marketDevice(current, action, signal);
        if (signal.aborted) return;
        setDevice(state);
        if (action === 'disable' && !state.keepSubscription && !state.registered) await current.unsubscribe();
        setMessage(state.registered ? '此设备已订阅市场异动。' : '已停止向此设备推送市场异动。');
      }
    } catch {
      if (!signal.aborted) setMessage('操作未完成，请检查通知权限、网络和服务配置后重试。');
    } finally {
      if (!signal.aborted) setBusy(false);
    }
  }

  return <div className="research-stack" role="group" aria-label="异动推送设置">
    <p className="research-muted">每台设备单独订阅。通知包含提醒名称和价格变化、大额成交信息（含钱包缩写）或共识信号，可能在锁屏显示。点开通知可查看合约。</p>
    <p className="research-muted">手机请通过 HTTPS 打开同一服务。iPhone 或 iPad 需使用 16.4 及以上系统，先添加到主屏幕，再从图标打开订阅。</p>
    {!supported ? <p>当前环境不支持 Web Push，请使用支持通知的浏览器和安全连接。</p> :
      !config ? !message && <p>正在检查此设备…</p> : <div className="research-actions">
        {!config.enabled ? <span>后端尚未启用官方市场数据或推送服务。</span> : device?.registered ?
          <><span>{device.failed ? '上次投递失败' : '当前设备已订阅'}</span>
            <button className="secondary-button" type="button" disabled={busy} onClick={() => perform('test')}>测试此设备</button></> :
          <button className="secondary-button" type="button" disabled={busy} onClick={() => perform('enable')}>订阅此设备</button>}
        {device?.registered && <button className="button-quiet" type="button" disabled={busy}
          onClick={() => perform('disable')}>取消此设备订阅</button>}
      </div>}
    {message && <p role="status">{message} {!config && <button className="text-link" type="button"
      onClick={() => { setMessage(''); retry(n => n + 1); }}>重试</button>}</p>}
  </div>;
}
