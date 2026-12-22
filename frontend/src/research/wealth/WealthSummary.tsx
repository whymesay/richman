import { ArrowUpRight, ShieldCheck, Wallet } from 'lucide-react';
import { Link } from 'react-router';
import { FixtureBadge, UtcTime } from '../../shared/display';
import { TrendLine } from '../../shared/TrendLine';
import { AmountPrivacy, useHiddenAmounts } from '../AmountPrivacy';
import { formatNumber, ratio } from '../ui';
import { exclusionReasons } from './contract';
import type { WealthOverview, WealthValuation } from './contract';
import './wealth.css';

const mask = '••••••';

function BalanceTrend({ history, currency }: { history: WealthOverview['history']; currency: string }) {
  const points = history.slice(-60);
  const days = points.map(point => Date.parse(point.recordedAt.slice(0, 10)));
  const span = days.at(-1)! - days[0];
  const bars = points.map(({ netWorth }) => ({ close: netWorth }));
  const amounts = bars.map(({ close }) => close);
  const low = Math.min(...amounts);
  const range = Math.max(...amounts) - low;
  return <Link className="wealth-spark" to={`/wealth?currency=${currency}#wealth-history`}
    aria-label="查看净资产历史" title={`${points[0].recordedAt.slice(0, 10)} 至 ${points.at(-1)!.recordedAt.slice(0, 10)} · 净资产记录`}>
    <TrendLine bars={bars} axes={{
      x: i => (days[i] - days[0]) / span * 100,
      y: value => range ? 92 - (value - low) / range * 84 : 50,
    }} />
    <span>近 {bars.length} 次记录</span>
  </Link>;
}

function PricingBasis({ current, closing, compact }: {
  current: WealthValuation; closing: WealthValuation; compact: boolean;
}) {
  if (current === closing) return null;
  const positions = closing.items.filter(item => item.category === 'equity' || item.category === 'crypto');
  const live = new Map(current.items.map(item => [item.id, item]));
  const updated = positions.filter(item => live.get(item.id)?.updatedAt !== item.updatedAt);
  const included = updated.flatMap(item => {
    const row = live.get(item.id);
    return row?.value != null && row.updatedAt ? [row.updatedAt] : [];
  });
  const newest = included.sort((a, b) => Date.parse(b) - Date.parse(a))[0];
  const close = closing.totals?.netWorth;
  const difference = close != null && current.totals
    ? (Math.round(current.totals.netWorth * 100) - Math.round(close * 100)) / 100 : null;
  return <div className="wealth-basis">
    <div className="finance-meta">
      <span>{included.length}/{positions.length} 项持仓按新报价估值</span>
      {newest && <UtcTime value={newest} seconds />}
    </div>
    {!compact && <details>
      <summary>
        {close == null ? '收盘快照资料不全，查看原因' : <>收盘快照估值 <b>{formatNumber(close)} {current.currency}</b></>}
        {difference != null && <span>当前差额 {difference > 0 && '+'}{formatNumber(difference)}</span>}
      </summary>
      <p>快照按归档收盘价保存。以下为报价已更新或尚缺估值的持仓，金额均为 {current.currency}。</p>
      <ul aria-label="快照持仓估值">
        {positions.filter(item => item.excluded || live.get(item.id)?.updatedAt !== item.updatedAt).map(item =>
          <li key={item.id}>
            <span>{item.name}{item.updatedAt && <small><UtcTime value={item.updatedAt} /></small>}</span>
            <span>收盘 {item.excluded ? exclusionReasons[item.excluded] : formatNumber(item.value)}
              <small>当前 {formatNumber(live.get(item.id)?.value)}</small></span>
          </li>)}
      </ul>
    </details>}
  </div>;
}

export function WealthSummary({ data, home = false, closing }: { data: WealthOverview; home?: boolean; closing: WealthValuation }) {
  const hidden = useHiddenAmounts();
  const { current: { totals, currency, items, demo }, history } = data;
  const latest = history.at(-1);
  const base = history.length > 1 && latest?.recordedAt.slice(0, 10) === new Date().toISOString().slice(0, 10)
    ? history.at(-2) : latest;
  const delta = totals && base ? totals.netWorth - base.netWorth : null;
  const debt = totals && totals.assets > 0 ? totals.liabilities / totals.assets : null;

  return <section className="research-panel wealth-summary" aria-label="资产与负债">
    <header>
      <div className="heading-line"><Wallet size={17} aria-hidden="true" /><h2>净资产 · {currency}</h2>
        <AmountPrivacy scope="净资产" />
      </div>
      {home && <Link to="/wealth" className="text-link wealth-link">资产明细<ArrowUpRight size={14} aria-hidden="true" /></Link>}
      {demo ? <FixtureBadge /> : !home && <span className="wealth-private"><ShieldCheck size={14} aria-hidden="true" />本地账本</span>}
    </header>
    <div className="wealth-highlight">
      <div>
        <strong className="wealth-number">{!totals ? '待估值' : hidden ? mask : formatNumber(totals.netWorth)}</strong>
        <div className="wealth-difference">
          {!totals ? '补全缺少估值的项目后，可查看合计。' : base && delta !== null
            ? <>较 <time dateTime={base.recordedAt}>{base.recordedAt.slice(0, 10)}</time>
              <span className="research-delta" data-direction={hidden || !delta ? undefined : delta > 0 ? 'up' : 'down'}>
                {hidden ? mask : `${delta > 0 ? '+' : ''}${formatNumber(delta)}`}</span></>
            : <>已合并 {items.length} 项余额与持仓</>}
        </div>
      </div>
      {!hidden && history.length > 1 && <BalanceTrend history={history} currency={currency} />}
    </div>
    <PricingBasis key={currency} current={data.current} closing={closing} compact={home || hidden} />
    <dl className="wealth-totals">
      <div><dt>总资产</dt><dd>{hidden ? mask : formatNumber(totals?.assets)}</dd></div>
      <div><dt>总负债</dt><dd>{hidden ? mask : formatNumber(totals?.liabilities)}</dd></div>
      <div><dt>资产负债率</dt><dd>{hidden ? mask : ratio(debt)}</dd></div>
    </dl>
  </section>;
}
