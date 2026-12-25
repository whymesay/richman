import { MarketPush } from '../research/alerts/MarketPush';
import '../research/alerts/alerts.css';
import { useEffect, useRef, useState } from 'react';
import type { FormEvent } from 'react';
import { Link } from 'react-router';
import { createAlert, readAlerts } from '../research/alerts/api';
import type { AlertDraft, AlertRule } from '../research/alerts/contract';
import type { MarketDetail } from './contract';

export function MarketMoveAlerts({ market, title }: { market: MarketDetail; title: string }) {
  const [rules, setRules] = useState<AlertRule[]>([]);
  const [loading, setLoading] = useState(true);
  const [saving, setSaving] = useState(false);
  const [message, setMessage] = useState('');
  const request = useRef<AbortController | null>(null);
  const { conditionId } = market;
  useEffect(() => {
    const controller = new AbortController();
    const { signal } = controller;
    request.current = controller;
    void readAlerts({ signal, cache: 'no-store' }).then(center => {
      if (!signal.aborted) setRules(center.rules.filter(rule => rule.conditionId === conditionId && rule.kind === 'probability_move'));
    }).catch(() => {
      if (!signal.aborted) setMessage('暂时无法读取已有提醒。');
    }).finally(() => { if (!signal.aborted) setLoading(false); });
    return () => controller.abort();
  }, [conditionId]);

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const signal = request.current?.signal;
    if (!signal || saving || loading) return;
    const data = new FormData(event.currentTarget);
    const outcome = String(data.get('outcome'));
    const windowMinutes = Number(data.get('window')) as 5 | 15 | 60;
    const comparison = (data.get('direction') || null) as AlertDraft['comparison'];
    const threshold = Number(data.get('threshold')) / 100;
    if (rules.some(rule => rule.outcome === outcome && rule.threshold === threshold &&
      rule.windowMinutes === windowMinutes && rule.comparison === comparison)) {
      setMessage('已有相同条件，可在提醒中心管理。');
      return;
    }
    setSaving(true);
    setMessage('');
    try {
      const rule = await createAlert({
        name: `${title} · ${outcome} 价格异动`.slice(0, 230), kind: 'probability_move', conditionId,
        instrumentId: null, seriesId: null, daysBefore: null, outcome, windowMinutes, comparison, threshold,
      }, signal);
      if (signal.aborted) return;
      setRules(items => [rule, ...items]);
      setMessage('已创建提醒。' + (rule.lastObservation ?? '等待首个有效双边报价。'));
    } catch (error) {
      if (!signal.aborted) setMessage(error instanceof Error && error.message === 'probability_market_closed'
        ? '市场已结束，无法创建提醒。' : '创建失败，请核对市场状态和结果选项后重试。');
    } finally {
      if (!signal.aborted) setSaving(false);
    }
  }

  return <section className="research-panel market-move" aria-label="价格异动设置">
    <div className="research-panel-heading">
      <h2>价格异动提醒</h2>
      <Link className="text-link" to="/alerts">管理提醒</Link>
    </div>
    <form onSubmit={submit}>
      <label className="research-field"><span>合约结果</span>
        <select name="outcome">{market.outcomeLabels.map(label => <option key={label}>{label}</option>)}</select>
      </label>
      <label className="research-field"><span>观察窗口</span>
        <select name="window" defaultValue="15">{[5, 15, 60].map(n => <option key={n} value={n}>{n} 分钟</option>)}</select>
      </label>
      <label className="research-field"><span>方向</span>
        <select name="direction"><option value="">上涨或下跌</option><option value="gte">仅上涨</option><option value="lte">仅下跌</option></select>
      </label>
      <label className="research-field"><span>变化至少（百分点）</span>
        <input name="threshold" type="number" required min="0.01" max="100" step="0.01" defaultValue="5" />
      </label>
      <button type="submit" disabled={loading || saving} className="research-primary">{saving ? '创建中…' : '创建提醒'}</button>
    </form>
    <p className="market-panel-note">以窗口内最早的有效盘口中点为基准，40% 到 45% 为上涨 5 个百分点。后端运行时每轮间隔 60 秒采样，短暂波动可能漏报。触发记录保存在本机提醒中心。</p>
    <MarketPush />
    {message && <p role="status">{message}</p>}
    {rules.map(rule => <p className="market-panel-note" key={rule.id}>
      {rule.enabled ? '已启用' : '已暂停'} · {rule.outcome} · {rule.windowMinutes} 分钟内{rule.comparison === 'gte' ? '上涨' :
        rule.comparison === 'lte' ? '下跌' : '涨跌'} ≥ {Number(((rule.threshold ?? 0) * 100).toFixed(2))} 个百分点
    </p>)}
  </section>;
}
