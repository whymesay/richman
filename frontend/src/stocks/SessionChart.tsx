import { useMemo } from 'react';
import type { ReactNode } from 'react';
import { ArrowUpRight, RefreshCw } from 'lucide-react';
import { Link } from 'react-router';
import { SeriesPlot } from '../research/SeriesPlot';
import { formatPrice } from '../shared/price';
import { intervalGaps } from '../shared/TrendLine';
import { useMarketSession } from '../shared/SessionClock';
import { phases, stockPhases } from './sessionSeries';
import type { Phase } from './sessionSeries';
import { useSessionWindow } from './SessionInspection';
import { rapidReversals } from './sessionWindow';
import { stockPath } from './contract';
import { useSessionSeries } from './useSessionSeries';
import type { ChartTrade } from './useSessionSeries';
import { closingReference, marketDate, quoteSources } from './latestQuote';
import './session-chart.css';

export function SessionChart({ id, symbol, currency, preferred, trade, regularClose, children, onPhase, showDetail }: {
  id: string; symbol: string; currency: string; preferred?: Phase; trade?: ChartTrade | null; children?: ReactNode;
  onPhase: (phase: Exclude<Phase, 'utc'>) => void; showDetail?: boolean;
  regularClose?: { date: string | null; source: string | null; close: number | null };
}) {
  const session = useMarketSession();
  const { series, failed, pending, retry } = useSessionSeries(id,
    trade?.session && trade.session === session?.extended ? trade : undefined);
  const crypto = id.startsWith('CRYPTO:');
  const phase = crypto ? 'utc' : preferred ?? session?.extended ?? 'regular';
  const full = useMemo(() => series?.points.filter(point => point.phase === phase)
    .map(point => ({ sessionDate: point.asOf, close: point.price })) ?? [], [series, phase]);
  const dates = useMemo(() => full.map(bar => bar.sessionDate), [full]);
  const scope = `${series?.sessionDate}:${phase}:${series?.source}`;
  const range = useSessionWindow(dates, series?.intervalMinutes ?? 1, scope);
  const bars = useMemo(() => range.start ? full.slice(range.start) : full, [full, range.start]);
  const reversals = useMemo(() => series ? rapidReversals(series, dates.slice(range.start), symbol, currency) : [],
    [series, dates, range.start, symbol, currency]);
  const gaps = useMemo(() => series ? intervalGaps(bars.map(bar => Date.parse(bar.sessionDate)), series.intervalMinutes)
    : [], [bars, series]);
  const ready = bars.length > 1;
  const source = trade?.source === 'coinbase_rest' ? 'coinbase' : trade?.source;
  const stamp = trade && Date.parse(trade.asOf);
  const latest = bars.at(-1);
  // Keep the exchange date even when an evening trade crosses midnight UTC.
  const tradeDate = stamp && (crypto ? new Date(stamp).toISOString().slice(0, 10) : marketDate(stamp - 1));
  const samePhase = crypto || (trade?.session ? phase === trade.session && phase === session?.extended
    : phase === 'regular' && session?.isOpen && stamp && stamp >= Date.parse(session.opensAt) && stamp <= Date.parse(session.closesAt));
  const reference = series && trade && source === series.source && stamp && latest &&
    stamp >= Date.parse(latest.sessionDate) && tradeDate === series.sessionDate && samePhase ? trade.price : undefined;
  const retryButton = <button type="button" className="text-link session-retry" disabled={pending} onClick={retry}>
    <RefreshCw size={13} aria-hidden="true" />{pending ? '正在重试…' : '重试分时'}</button>;
  if (!series) {
    const waiting = pending;
    const now = new Date();
    const empty = crypto && now.getUTCHours() === 0 && now.getUTCMinutes() < 5
      ? '新交易日的首个 5 分钟收盘点将在 00:05 UTC 后可用' : '当前行情源暂无分时记录';
    return <>
      <div className="session-message" role="status">
        <span>{waiting ? '正在读取分时行情…' : failed ? '分时加载失败' : empty}
          {!waiting && children && '，下方显示已收盘日线。'}</span>
        {!waiting && retryButton}
      </div>
      {!waiting && children}
    </>;
  }
  const published = regularClose?.source === series.source &&
    regularClose.date === series.sessionDate && regularClose.close && Number.isFinite(regularClose.close) &&
    regularClose.close > 0 ? regularClose.close : null;
  const closingPrint = trade && source === series.source && tradeDate === series.sessionDate
    ? closingReference(trade, session?.lastClose) : null;
  const postClose = phase === 'afterhours' ? published ?? closingPrint?.price : null;
  return <>
    <div className="session-switch">
      {!crypto && <div role="group" aria-label="分时交易时段">
        {stockPhases.map(value => {
          const count = series.points.filter(point => point.phase === value).length;
          return <button key={value} type="button" aria-pressed={value === phase} data-empty={!count}
            title={!count ? '该时段暂无记录' : `${count} 个收盘点`} aria-label={`${phases[value]}分时`}
            onClick={() => onPhase(value)}>{phases[value]}</button>;
        })}
      </div>}
      {range.control}
      <span><time dateTime={series.sessionDate}>{series.sessionDate}</time> · {series.intervalMinutes} 分钟 · UTC</span>
    </div>
    {failed && latest && <div className="session-message" role="status">分时刷新失败，保留上次读数。{retryButton}</div>}
    {ready ? <>
      <SeriesPlot key={scope + ':' + range.minutes} bars={bars}
        metric={{ kind: 'price', symbol, currency, reference, session: {
          endLabel: crypto ? '分时末价' : `${phases[phase]}末价`,
          previousClose: postClose ?? series.previousClose, comparison: phase === 'afterhours'
            ? postClose ? '较当日收盘' : '较上日收盘' : undefined,
          label: `${phases[phase]} · ${series.intervalMinutes} 分钟`, gaps, reversals,
        } }} />
      <div className="session-source">
        <span>{quoteSources[series.source] ?? series.source} · {phases[phase]} · {bars.length} 个收盘点</span>
        {!!gaps.length && <span>断续线跨过 {gaps.length} 处缺口</span>}
        {reference != null && <span>水平虚线为最新价</span>}
        {showDetail && <Link className="text-link" to={stockPath(id, phase === 'utc' ? 'intraday' : phase)}>
          查看分时详情<ArrowUpRight size={14} aria-hidden="true" />
        </Link>}
      </div>
    </> : latest ? <div className="session-single" role="status">
      <span>{phases[phase]} · {series.intervalMinutes} 分钟收盘</span>
      <strong>{formatPrice(latest.close)} {currency}</strong>
      <time dateTime={latest.sessionDate}>{latest.sessionDate.slice(11, 16)} UTC · {quoteSources[series.source] ?? series.source}</time>
      <span>仅有 1 个收盘点，至少需要 2 个点才能展示走势。</span>
    </div> : <>
      <div className="session-message" role="status">
        <span>{series.sessionDate} {phases[phase]}尚无足够的分时记录{children ? '，下方显示已收盘日线。' : '。'}</span>
        {retryButton}
      </div>
      {children}
    </>}
  </>;
}
