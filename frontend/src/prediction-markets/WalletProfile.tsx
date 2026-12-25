import { useEffect, useRef, useState } from 'react';
import { Link, useRevalidator, useSearchParams } from 'react-router';
import { PageHeading } from '../shared/page-heading';
import { ActivityTabs } from './ActivityTabs';
import { readPositions, setWatch } from './api';
import { activityPath, marketDetailPath } from './contract';
import type { PositionPage, WalletPerformance } from './contract';
import { FixtureBadge, formatPercent, MarketTime } from './display';
import { useTitles } from './Translation';
import { amount, netLabel, number, shortWallet, sign, walletPath } from './tradeTools';

type Kind = PositionPage['status'];
const labels = { OPEN: '当前持仓', REDEEMABLE: '待兑付', CLOSED: '已平仓' } as const;

function PnlChart({ points }: { points: NonNullable<WalletPerformance['history']> }) {
  const [selected, setSelected] = useState(points.length - 1);
  const values = points.map(p => p.realized - points[0].realized);
  const max = Math.max(...values);
  const min = Math.min(...values);
  const x = (i: number) => i * 1000 / (values.length - 1);
  const y = (v: number) => max === min ? 90 : 170 - (v - min) / (max - min) * 160;
  const path = values.map((v, i) => x(i) + ',' + y(v)).join(' ');
  return <section className="flow-chart wallet-chart" aria-label="历史盈亏曲线">
    <div className="activity-caption">
      <h2>已实现盈亏变化 <small>USDC · 首个采样点为基准</small></h2>
      <div className="flow-readout">
        <MarketTime value={points[selected].at} />
        <strong data-direction={sign(values[selected])}>{netLabel(values[selected])}</strong>
      </div>
    </div>
    <div className="wallet-plot" onPointerMove={e => {
      const box = e.currentTarget.getBoundingClientRect();
      setSelected(Math.max(0, Math.min(points.length - 1, Math.round((e.clientX - box.left) / box.width * (points.length - 1)))));
    }}>
      <svg aria-hidden="true" viewBox="0 0 1000 180" preserveAspectRatio="none">
        <path d={'M0 ' + y(0) + ' H1000'} stroke="var(--muted)" strokeDasharray="4 5" />
        <polygon points={'0,' + y(0) + ' ' + path + ' 1000,' + y(0)} fill="var(--accent)" opacity=".09" />
        <polyline points={path} fill="none" stroke="var(--accent)" strokeWidth="2.5" vectorEffect="non-scaling-stroke" />
        <line x1={x(selected)} x2={x(selected)} y1={0} y2={180} stroke="var(--muted)" />
      </svg>
      <i style={{ left: x(selected) / 10 + '%', top: y(values[selected]) / 1.8 + '%' }} />
      <input aria-label="查看盈亏采样点" type="range" min={0} max={points.length - 1} value={selected}
        aria-valuetext={points[selected].at + ' ' + netLabel(values[selected])} onChange={e => setSelected(Number(e.target.value))} />
    </div>
    <div className="flow-axis">
      <span>{points[0].at.slice(0, 10)}</span>
      <span>低 {netLabel(min)}　高 {netLabel(max)}</span>
      <span>{points.at(-1)!.at.slice(0, 10)}</span>
    </div>
  </section>;
}

export function WalletProfile({ profile }: { profile: WalletPerformance }) {
  const [params, setParams] = useSearchParams();
  const revalidator = useRevalidator();
  const [pages, setPages] = useState<Partial<Record<Kind, PositionPage | null>>>({ OPEN: profile.holdings, CLOSED: profile.closed });
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const [tracking, setTracking] = useState('');
  const request = useRef<AbortController>(null);
  const watch = useRef<AbortController>(null);
  useEffect(() => () => { request.current?.abort(); watch.current?.abort(); }, []);
  const { wallet, history } = profile;
  const [kind, setKind] = useState<Kind>('OPEN');
  const [offset, setOffset] = useState(0);
  const page = pages[kind];
  const rows = page?.positions ?? [];
  const visible = rows.slice(offset, offset + 20);
  const titles = visible.map(p => ({ ...p, eventSlug: null, eventTitle: null, source: profile.source }));
  const language = useTitles([...new Map(titles.map(t => [t.conditionId, t])).values()]);
  const closed = pages.CLOSED?.positions ?? [];
  const wins = closed.filter(p => p.realized > 0).length;
  const losses = closed.filter(p => p.realized < 0).length;
  const gain = closed.reduce((sum, p) => sum + Math.max(0, p.realized), 0);
  const loss = closed.reduce((sum, p) => sum + Math.min(0, p.realized), 0);
  const delta = history && history.length > 1 ? history.at(-1)!.realized - history[0].realized : null;
  const floating = pages.OPEN?.positions.reduce((sum, row) => sum + row.unrealized, 0);
  async function load(status: Kind) {
    if (busy) return;
    setBusy(true);
    setError('');
    request.current = new AbortController();
    const { signal } = request.current;
    const previous = pages[status];
    try {
      const next = await readPositions(profile, status, signal, previous?.nextCursor ?? undefined);
      signal.throwIfAborted();
      const merged = new Map(previous?.positions.map(p => [p.assetId, p]));
      for (const row of next.positions) merged.set(row.assetId, row);
      setPages(old => ({ ...old, [status]: { ...next, positions: [...merged.values()] } }));
      if (previous && merged.size > previous.positions.length) setOffset(Math.floor(previous.positions.length / 20) * 20);
    } catch {
      if (!signal.aborted) setError('暂时无法加载，请重试。若游标已失效，请刷新分析。');
    } finally {
      if (!signal.aborted) setBusy(false);
    }
  }
  async function track() {
    watch.current = new AbortController();
    const { signal } = watch.current;
    setTracking('保存中…');
    try {
      await setWatch(wallet, '', signal);
      if (!signal.aborted) setTracking('已追踪');
    } catch {
      if (!signal.aborted) setTracking('重试追踪');
    }
  }
  const demo = profile.source === 'demo';
  return <div className="market-activity">
    <PageHeading title="钱包持仓与盈亏" description={shortWallet(wallet) + ' · 公开预测市场仓位'}>
      {demo ? <FixtureBadge /> : language.control}
      <button className="secondary-button" disabled={busy || revalidator.state !== 'idle'} onClick={() => revalidator.revalidate()}>刷新分析</button>
    </PageHeading>
    <ActivityTabs active="wallets" />
    <div className="activity-toolbar activity-wallet">
      <Link className="text-link" to={activityPath + '?tab=wallets'}>返回钱包榜</Link>
      <code>{wallet}</code>
      <button className="text-link" disabled={tracking === '已追踪' || tracking === '保存中…'} onClick={track}>{tracking || '追踪钱包'}</button>
      <Link className="text-link" to={walletPath(wallet)}>逐笔成交</Link>
      <Link className="text-link" to={walletPath(wallet, 'history')}>历史流向</Link>
      <select className="field-control" aria-label="盈亏周期" value={profile.period} onChange={e => {
        const next = new URLSearchParams(params);
        next.set('period', e.target.value);
        setParams(next, { preventScrollReset: true });
      }}>
        <option value="1w">近 7 天</option><option value="1m">近 30 天</option><option value="all">全部历史</option>
      </select>
    </div>
    <dl className="activity-summary">
      <div><dt>钱包持仓市值</dt><dd>{amount(profile.portfolioValue)}</dd></div>
      <div><dt>未实现盈亏{pages.OPEN?.nextCursor ? ' · 已加载' : ''}</dt><dd data-direction={sign(floating ?? 0)}>
        {floating == null ? '—' : netLabel(floating)}</dd></div>
      <div><dt>区间已实现盈亏</dt><dd data-direction={sign(delta ?? 0)}>{delta == null ? '—' : netLabel(delta)}</dd></div>
      <div><dt>平仓胜率{pages.CLOSED?.nextCursor ? ' · 已加载' : ''}</dt><dd>{wins + losses ? formatPercent(wins / (wins + losses)) : '—'}</dd></div>
    </dl>
    {history && history.length > 1 ? <PnlChart points={history} /> :
      <p className="market-panel-note">{history ? '暂无足够的历史采样点。' : '盈亏曲线暂不可用。'}</p>}
    <div className="wallet-stats">
      {pages.CLOSED ? <>
        <b>{closed.length} 个平仓样本</b><span data-direction="up">{wins} 盈 · 平均 {wins ? amount(gain / wins) : '—'}</span>
        <span data-direction="down">{losses} 亏 · 平均 {losses ? amount(loss / losses) : '—'}</span>
        <span>{closed.length - wins - losses} 持平</span>
        <span>盈亏比 {wins && losses ? number.format(gain / wins / (-loss / losses)) : '—'}</span>
      </> : <span>平仓记录暂不可用，可切换至已平仓重试。</span>}
    </div>
    <p className="market-panel-note">曲线取官方市场累计已实现盈亏的变化。胜率按区间内已加载的盈利仓位数除以盈亏仓位总数，排除持平。
      {pages.CLOSED?.nextCursor && '仍有更早的平仓记录，加载更多后会重新计算。'}</p>
    <div className="activity-toolbar wallet-heading">
      {(Object.keys(labels) as Kind[]).map(status => <button key={status} className="secondary-button" disabled={busy}
        aria-pressed={kind === status} onClick={() => {
          setKind(status);
          setOffset(0);
          setError('');
          if (!pages[status]) void load(status);
        }}>{labels[status]}{pages[status] && ' · ' + pages[status].positions.length + (pages[status].nextCursor ? '+' : '')}</button>)}
      <span>快照 <MarketTime value={profile.asOf} /></span>
    </div>
    {error && <p className="activity-limit">{error}</p>}
    {visible.length ? <div className="ui-table-frame activity-frame">
      <table className="ui-table activity-table" aria-label={labels[kind]}>
        <thead><tr>{['#', '合约与结果', '均价', ...(kind === 'CLOSED' ? ['已实现盈亏', '最近变动'] :
          ['现价', '份额', '市值', '未实现盈亏'])].map(label => <th key={label}>{label}</th>)}</tr></thead>
        <tbody>{visible.map((row, index) => <tr key={row.assetId}>
          <td>{offset + index + 1}</td>
          <td><Link className="activity-title" state={{ activitySearch: '?' + params }} title={row.question}
            to={marketDetailPath(row.conditionId)}>{language.display(titles[index]).question}</Link>
            <div className="activity-meta"><strong>{row.outcome}</strong></div></td>
          <td data-label="均价">{formatPercent(row.averagePrice)}</td>
          {kind === 'CLOSED' ? <>
            <td data-label="已实现盈亏" data-direction={sign(row.realized)}>{netLabel(row.realized)}</td>
            <td data-label="最近变动"><MarketTime value={row.lastEventAt} /></td>
          </> : <>
            <td data-label="现价">{formatPercent(row.currentPrice)}</td>
            <td data-label="份额">{number.format(row.shares)}</td>
            <td data-label="市值">{amount(row.value)}</td>
            <td data-label="未实现盈亏" data-direction={sign(row.unrealized)}>{netLabel(row.unrealized)}</td>
          </>}
        </tr>)}</tbody>
      </table>
    </div> : <p className="market-panel-note">{busy ? '正在加载…' : page ? '本批暂无匹配记录。' : '数据暂不可用。'}</p>}
    <div className="activity-pager">
      {rows.length > 20 && <>
        <button className="text-link" disabled={busy || !offset} onClick={() => setOffset(offset - 20)}>上一页</button>
        <span>{offset / 20 + 1} / {Math.ceil(rows.length / 20)}</span>
        <button className="text-link" disabled={busy || offset + 20 >= rows.length} onClick={() => setOffset(offset + 20)}>下一页</button>
      </>}
      {(!page || page.nextCursor) && <button className="secondary-button" onClick={() => load(kind)} disabled={busy}>
        {busy ? '加载中…' : page ? '加载更多仓位' : '重新读取'}</button>}
    </div>
  </div>;
}
