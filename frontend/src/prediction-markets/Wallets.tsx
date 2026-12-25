import { useEffect, useRef, useState } from 'react';
import { Link, useSearchParams } from 'react-router';
import { PageHeading } from '../shared/page-heading';
import { RefreshNotice, usePageRefresh } from '../shared/pageRefresh';
import { ActivityTabs } from './ActivityTabs';
import { readBoard, setWatch } from './api';
import type { WalletBoard } from './contract';
import { FixtureBadge, MarketTime } from './display';
import { netLabel, number, performancePath, shortWallet, sign, walletPath } from './tradeTools';

const syncLabels = { pending: '等待自动补采', running: '自动补采中', complete: '近 30 天已回查', retrying: '等待重试', demo: '本地样例' };

export function Wallets({ initial }: { initial: WalletBoard }) {
  const [params, setParams] = useSearchParams();
  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState('');
  const controller = useRef<AbortController>(null);
  useEffect(() => () => controller.current?.abort(), [initial]);
  const refresh = usePageRefresh(initial, (_, signal) => readBoard(params, signal), 30_000);
  const { watches, leaders, source, unavailable } = refresh.data;
  const saved = new Set(watches.map(item => item.wallet));
  async function change(wallet: string, name: string | null, form?: HTMLFormElement) {
    if (busy) return;
    const request = new AbortController();
    controller.current = request;
    setBusy(true);
    setMessage('');
    try {
      await setWatch(wallet, name?.slice(0, 60) ?? null, request.signal);
      if (request.signal.aborted) return;
      form?.reset();
      const updated = await refresh.retry();
      setMessage(!updated ? '已保存，请刷新列表。' : name == null ? '已取消追踪。独立创建的提醒可在提醒中心管理。' : '已保存追踪钱包。');
    } catch {
      if (!request.signal.aborted) setMessage('保存失败，请检查地址和网络。');
    } finally {
      setBusy(false);
    }
  }

  return <div className="market-activity">
    <PageHeading title="聪明钱钱包追踪" description="按官方盈亏榜发现公开钱包，查看它们买卖了哪些结果。历史盈利不保证未来表现。">
      {source === 'demo' && <FixtureBadge />}
      <Link className="secondary-button" to="/prediction-markets/activity?tab=consensus">查看共识买入</Link>
      <button className="secondary-button" disabled={busy || refresh.retrying} onClick={refresh.retry}>刷新</button>
    </PageHeading>
    <ActivityTabs active="wallets" />
    <RefreshNotice subject="钱包" refresh={refresh} />
    <div className="activity-caption"><h2>我追踪的钱包 <small>{watches.length} 个</small></h2>
      <span>{source === 'demo' ? '本地样例与真实钱包分开保存。' : '后台每轮间隔 30 秒采集主动成交。近 24 小时数据仅含本机已记录的成交。'}</span>
    </div>
    <form className="activity-toolbar wallet-form" onSubmit={e => {
      e.preventDefault();
      const data = new FormData(e.currentTarget);
      void change(String(data.get('wallet')).toLowerCase(), String(data.get('name')), e.currentTarget);
    }}>
      <input className="field-control" aria-label="钱包地址" name="wallet" required pattern="0x[0-9a-fA-F]{40}"
        title="请输入 0x 开头的 40 位十六进制地址" placeholder="0x… 公开钱包地址" />
      <input className="field-control" aria-label="钱包备注" name="name" maxLength={60} placeholder="备注（可选）" />
      <button type="submit" disabled={busy} className="secondary-button">追踪钱包</button>
    </form>
    {message && <p role="status" className="market-panel-note">{message}</p>}
    {!!watches.length && <div className="ui-table-frame activity-frame">
      <table className="ui-table activity-table" aria-label="追踪钱包">
        <thead><tr>{['#', '钱包', '近 24h 成交', '净主动买入', '近 24h 最近成交', '管理'].map(text => <th key={text}>{text}</th>)}</tr></thead>
        <tbody>{watches.map((item, i) => <tr key={item.wallet}>
          <td>{i + 1}</td>
          <td><WalletLinks {...item} />
            <div className="activity-meta">{syncLabels[item.syncStatus]}
              {item.oldestTrade && <span>最早记录 {item.oldestTrade.slice(0, 10)}</span>}
            </div>
          </td>
          <td data-label="近 24h">{item.count24h} 笔</td>
          <td data-label="净主动买入" data-direction={sign(item.net24h)}>{item.count24h ? netLabel(item.net24h) : '—'}</td>
          <td data-label="近 24h 最近成交"><MarketTime value={item.lastTrade} /></td>
          <td><button className="text-link" disabled={busy} onClick={() => change(item.wallet, null)}>取消追踪</button></td>
        </tr>)}</tbody>
      </table>
    </div>}
    <div className="activity-caption wallet-heading">
      <h2>盈利榜 <small>按盈亏排序 · 前 30 位</small></h2>
      <select className="field-control" aria-label="盈利榜周期" disabled={busy} value={params.get('window') ?? 'month'}
        onChange={e => setParams({ tab: 'wallets', window: e.target.value }, { preventScrollReset: true })}>
        <option value="day">日榜</option><option value="week">周榜</option><option value="month">月榜</option><option value="all">总榜</option>
      </select>
    </div>
    {unavailable ? <p className="activity-limit">官方盈利榜暂不可用，已追踪的钱包仍可查看。</p> :
      <div className="ui-table-frame activity-frame">
        <table className="ui-table activity-table" aria-label="盈利榜">
          <thead><tr>{['#', '钱包', '盈亏（USDC）', '成交份额', '追踪'].map(text => <th key={text}>{text}</th>)}</tr></thead>
          <tbody>{leaders.map(item => <tr key={item.wallet}>
            <td>{item.rank}</td>
            <td><WalletLinks {...item} rank={item.rank} /></td>
            <td data-label="盈亏（USDC）" data-direction={sign(item.pnl)}><b>{number.format(item.pnl)}</b></td>
            <td data-label="成交份额">{number.format(item.volume)}</td>
            <td><button className="secondary-button" disabled={busy || saved.has(item.wallet)}
              onClick={() => change(item.wallet, item.name ?? '')}>{saved.has(item.wallet) ? '已追踪' : '加入追踪'}</button></td>
          </tr>)}</tbody>
        </table>
      </div>}
  </div>;
}

function WalletLinks({ wallet, name, rank }: { wallet: string; name: string | null; rank?: number }) {
  return <>
    <Link className="activity-title" to={performancePath(wallet)} title={wallet}>
      {rank && <span className="activity-rank">#{rank} </span>}{name || shortWallet(wallet)}
    </Link>
    <div className="activity-meta">
      {name && <span title={wallet}>{shortWallet(wallet)}</span>}
      <Link className="text-link" to={performancePath(wallet)}>持仓与盈亏</Link>
      <Link className="text-link" to={walletPath(wallet)}>逐笔成交</Link>
      <Link className="text-link" to={walletPath(wallet, 'history')}>历史流向</Link>
    </div>
  </>;
}
