import { useEffect, useRef, useState } from 'react';
import type { FormEvent } from 'react';
import { Link } from 'react-router';
import { BellRing } from 'lucide-react';
import { createAlert, readAlerts } from '../research/alerts/api';
import type { AlertDraft } from '../research/alerts/contract';
import { MarketPush } from '../research/alerts/MarketPush';
import '../research/alerts/alerts.css';
import { shortWallet } from './tradeTools';

export function TradeAlerts({ conditionId, wallet, minimum, demo }: {
  conditionId: string | null; wallet: string | null; minimum: number; demo: boolean;
}) {
  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState('');
  const request = useRef<AbortController>(null);
  useEffect(() => () => request.current?.abort(), []);
  const scope = (conditionId ? '当前合约 ' + conditionId.slice(0, 10) + '…' : '全部市场') +
    (wallet ? ' · ' + shortWallet(wallet) : ' · 全部钱包');
  async function submit(e: FormEvent<HTMLFormElement>) {
    e.preventDefault();
    if (demo || busy) return;
    const data = new FormData(e.currentTarget);
    const threshold = Number(data.get('threshold'));
    const side = (data.get('side') || null) as AlertDraft['side'];
    request.current = new AbortController();
    const { signal } = request.current;
    setBusy(true);
    setMessage('');
    try {
      const { rules } = await readAlerts({ signal, cache: 'no-store' });
      if (rules.some(r => r.kind === 'large_trade' && r.conditionId === conditionId && r.wallet === wallet &&
          r.side === side && r.threshold === threshold)) return setMessage('已有相同提醒，请在提醒中心管理。');
      await createAlert({
        name: '大额成交 · ' + scope, kind: 'large_trade', threshold, side, conditionId, wallet,
        instrumentId: null, seriesId: null, daysBefore: null, outcome: null, comparison: null,
      }, signal);
      if (!signal.aborted) setMessage('大额交易提醒已创建。订阅此设备后可接收系统通知。');
    } catch {
      if (!signal.aborted) setMessage('未能创建，请检查金额和官方数据源配置。');
    } finally {
      if (!signal.aborted) setBusy(false);
    }
  }
  return <details className="trade-alerts">
    <summary><BellRing size={15} />大额交易提醒</summary>
    <p>范围为{scope}。逐笔检查启用后的新成交，不受自选、列表时间或排序影响。全市场低门槛可能产生大量通知。</p>
    {demo ? <p>请切换至官方 Polymarket 数据源后创建提醒。</p> : <>
      <form className="activity-toolbar" onSubmit={submit}>
        <select className="field-control" name="side" aria-label="提醒成交方向">
          <option value="">买入和卖出</option><option value="BUY">只看买入</option><option value="SELL">只看卖出</option>
        </select>
        <label>单笔 ≥ $ <input className="field-control" type="number" aria-label="提醒金额（美元）" name="threshold"
          min="100" max="100000000" step="1" defaultValue={Math.max(minimum, 10000)} required /></label>
        <button className="secondary-button" disabled={busy} type="submit">创建大额提醒</button>
        <Link className="text-link" to="/alerts">管理提醒</Link>
      </form>
      {message && <p role="status">{message}</p>}
      <MarketPush />
    </>}
  </details>;
}
