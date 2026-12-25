import { useEffect, useRef, useState } from 'react';
import { Link, useSearchParams } from 'react-router';
import { BellRing } from 'lucide-react';
import { createAlert, readAlerts } from '../research/alerts/api';
import { MarketPush } from '../research/alerts/MarketPush';
import { PageHeading } from '../shared/page-heading';
import { RefreshNotice, usePageRefresh } from '../shared/pageRefresh';
import { ActivityTabs } from './ActivityTabs';
import { readConsensus } from './api';
import { activityPath, marketDetailPath } from './contract';
import type { ConsensusBoard } from './contract';
import { FixtureBadge, MarketTime } from './display';
import { useTitles } from './Translation';
import { amount, number, performancePath, shortWallet } from './tradeTools';

export function Consensus({ initial }: { initial: ConsensusBoard }) {
  const [params, setParams] = useSearchParams();
  const minutes = Number(params.get('windowMinutes') ?? 15) as 5 | 15 | 60;
  const minimum = Number(params.get('minimum') ?? 100);
  const count = Number(params.get('minWallets') ?? 2);
  const [message, setMessage] = useState('');
  const [saving, setSaving] = useState(false);
  const controller = useRef<AbortController>(null);
  useEffect(() => () => controller.current?.abort(), []);
  const demo = initial.source === 'demo';
  const refresh = usePageRefresh(initial, (_, signal) => readConsensus(params, signal), demo ? 30_000 : 5_000);
  const { watchCount, signals, asOf } = refresh.data;
  const titles = signals.map(row => ({ ...row, source: initial.source, eventTitle: null, eventSlug: null }));
  const language = useTitles([...new Map(titles.map(t => [t.conditionId, t])).values()]);
  function change(key: string, value: string) {
    const next = new URLSearchParams(params);
    next.set(key, value);
    setParams(next, { replace: true, preventScrollReset: true });
  }
  async function save() {
    if (saving || demo || watchCount < count) return;
    setMessage('');
    setSaving(true);
    controller.current = new AbortController();
    const { signal } = controller.current;
    try {
      const { rules } = await readAlerts({ signal, cache: 'no-store' });
      if (rules.some(rule => rule.kind === 'wallet_consensus' && rule.minWallets === count &&
          rule.threshold === minimum && rule.windowMinutes === minutes)) return setMessage('已有相同条件，请在提醒中心管理。');
      await createAlert({
        kind: 'wallet_consensus', name: '聪明钱共识 · ' + count + ' 个钱包 / ' + minutes + ' 分钟',
        threshold: minimum, minWallets: count, windowMinutes: minutes, instrumentId: null, seriesId: null,
        daysBefore: null, conditionId: null, outcome: null, comparison: null,
      }, signal);
      if (!signal.aborted) setMessage('共识提醒已启用。订阅此设备后可接收系统通知。');
    } catch {
      if (!signal.aborted) setMessage('无法保存提醒，请检查官方数据源和网络后重试。');
    } finally {
      if (!signal.aborted) setSaving(false);
    }
  }
  return <div className="market-activity">
    <PageHeading title="聪明钱共识信号" description="追踪钱包在同一时间窗口主动买入同一合约结果时，汇总独立地址和买入金额。">
      {demo ? <FixtureBadge /> : language.control}
      <Link className="secondary-button" to={activityPath + '?tab=wallets'}>管理追踪钱包</Link>
    </PageHeading>
    <ActivityTabs active="consensus" />
    <RefreshNotice subject="共识信号" refresh={refresh} />
    <div className="activity-toolbar">
      <select className="field-control" aria-label="共识时间窗口" value={minutes} onChange={e => change('windowMinutes', e.target.value)}>
        {[5, 15, 60].map(n => <option value={n} key={n}>近 {n} 分钟</option>)}
      </select>
      <select className="field-control" aria-label="最少钱包数" value={count} onChange={e => change('minWallets', e.target.value)}>
        {[2, 3, 4, 5, 8, 10].map(n => <option value={n} key={n}>至少 {n} 个钱包</option>)}
      </select>
      <select className="field-control" aria-label="共识单笔最低买入额" value={minimum} onChange={e => change('minimum', e.target.value)}>
        {[0, 100, 500, 1000, 5000, 10000, 50000].map(n => <option value={n} key={n}>{n ? '单笔 ≥ $' + number.format(n) : '不限金额'}</option>)}
      </select>
      <span>追踪 {watchCount} 个钱包 · <MarketTime value={asOf} seconds /></span>
    </div>
    {!demo && <div className="consensus-alert">
      <div className="activity-toolbar">
        <button className="secondary-button" disabled={saving || watchCount < count} onClick={save}><BellRing size={15} />创建共识提醒</button>
        <Link className="text-link" to="/alerts">管理提醒</Link>
      </div>
      <MarketPush />
      {message && <p role="status">{message}</p>}
      <p className="market-panel-note">提醒启用后每轮间隔 5 秒检查新买入。达到门槛时推送一次，降至门槛以下后可再次触发。补采记录不触发通知。</p>
    </div>}
    <div className="activity-caption wallet-heading"><h2>共识买入 <small>{signals.length} 个结果</small></h2>
      <span>同一钱包重复买入仅计 1 票，买入额累加，卖出不抵扣。</span>
    </div>
    {!signals.length && <p className="market-panel-note">{watchCount < count ?
      '还需追踪 ' + (count - watchCount) + ' 个钱包才能达到门槛。' :
      '当前窗口暂无符合条件的买入。只统计加入追踪后观测到的主动买入。'}</p>}
    {signals.map((signal, i) => <article className="consensus-row" key={signal.conditionId + signal.outcomeIndex}>
      <div className="activity-caption">
        <Link className="activity-title" title={signal.question} state={{ activitySearch: '?' + params }}
          to={marketDetailPath(signal.conditionId)}>{language.display(titles[i]).question}</Link>
        <span>最近买入 <MarketTime value={signal.lastBuy} seconds /></span>
      </div>
      <div className="wallet-stats">
        <b data-direction="up">买入 {signal.outcome}</b><strong>{signal.buyers.length} 个钱包</strong>
        <b>{amount(signal.amount)}</b>
        <Link className="text-link" to={activityPath + '?' + new URLSearchParams({ tab: 'history', conditionId: signal.conditionId,
          outcome: String(signal.outcomeIndex), minutes: String(minutes), minimum: String(minimum) })}>结果历史流向</Link>
      </div>
      {signal.buyers.map(b => <div className="consensus-buyer" key={b.wallet}>
        <Link className="text-link" title={b.wallet} to={performancePath(b.wallet)}>{b.name && b.name + ' · '}{shortWallet(b.wallet)}</Link>
        <span>{amount(b.amount)}</span><MarketTime value={b.lastBuy} seconds />
      </div>)}
    </article>)}
  </div>;
}
