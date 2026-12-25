import { useMemo, useState } from 'react';
import { RefreshNotice, usePageRefresh } from '../shared/pageRefresh';
import { ChartSpline } from 'lucide-react';
import { SeriesPlot } from '../research/SeriesPlot';
import { readMarketHistory } from './api';
import type { HistoryInterval, MarketDetail, MarketHistory, OutcomeQuote } from './contract';

const windows: Record<HistoryInterval, string> = { '1d': '24 小时', '1w': '7 天', '1m': '1 个月' };

function HistoryCurve({ conditionId, selected, index, interval }: {
  conditionId: string; selected: OutcomeQuote; index: number; interval: HistoryInterval;
}) {
  const { assetId, label } = selected;
  const refresh = usePageRefresh<MarketHistory | undefined>(undefined, async (prior, signal) => {
    const data = await readMarketHistory(conditionId, index, interval, signal);
    if (data.conditionId !== conditionId || data.assetId !== assetId || data.label !== label || data.interval !== interval ||
        data.points.some(({ price, observedAt }, i, rows) => !Number.isFinite(price) || price < 0 || price > 1 ||
          !Number.isFinite(Date.parse(observedAt)) || i > 0 && Date.parse(observedAt) <= Date.parse(rows[i - 1].observedAt))) {
      throw new Response(null, { status: 502 });
    }
    const latest = prior?.points.at(-1);
    const next = data.points.at(-1);
    if (latest && (!next || Date.parse(next.observedAt) < Date.parse(latest.observedAt))) {
      throw new Response(null, { status: 502 });
    }
    return data;
  }, 120_000, `${conditionId}:${assetId}:${interval}`);
  const series = refresh.data;
  const bars = useMemo(() => series?.points.map(point => ({ sessionDate: point.observedAt, close: point.price * 100 })) ?? [], [series]);
  if (!series && (!refresh.failed || refresh.retrying)) return <p role="status" className="market-panel-note">正在读取历史价格…</p>;
  if (!series) return <p role="status" className="market-panel-note">历史价格暂不可用。 <button type="button" className="text-link"
    disabled={refresh.paused} onClick={refresh.retry}>重试历史价格</button></p>;
  if (bars.length < 2) return <>
    <RefreshNotice subject="历史价格" refresh={refresh} />
    <p className="market-panel-note">这段时间内的价格记录不足，可切换时间范围。</p>
  </>;
  const prices = bars.map(bar => bar.close);
  const change = prices[prices.length - 1] - prices[0];
  const time = (value: string) => value.slice(5, 16).replace('T', ' ').replace('-', '/');
  return <>
    <RefreshNotice subject="历史价格" refresh={refresh} />
    <SeriesPlot bars={bars} metric={{ kind: 'probability', name: label }} />
    <div className="market-history-stats">
      <span>区间变化 <b>{change > 0 ? '+' : ''}{change.toFixed(2)} 个百分点</b></span>
      <span>最低 <b>{Math.min(...prices).toFixed(2)}%</b></span>
      <span>最高 <b>{Math.max(...prices).toFixed(2)}%</b></span>
    </div>
    <p className="market-history-note">
      {time(bars[0].sessionDate)} – {time(bars[bars.length - 1].sessionDate)} UTC · 共 {bars.length} 条记录
    </p>
  </>;
}

export function MarketHistoryPanel({ market }: { market: MarketDetail }) {
  const [index, setIndex] = useState(0);
  const [interval, setInterval] = useState<HistoryInterval>('1w');
  const selected = market.outcomes[index];
  if (market.source !== 'polymarket' || market.outcomes.length !== 2 || !selected?.assetId) return null;
  return <section className="research-panel market-history" aria-labelledby="market-history-title">
    <div className="research-panel-heading">
      <h2 id="market-history-title"><ChartSpline size={18} aria-hidden="true" />历史价格</h2>
      <div className="segmented-control" role="group" aria-label="历史价格结果">
        {market.outcomes.map((item, i) => <button type="button" key={item.label} className="segmented-option"
          disabled={!item.assetId} title={item.label} aria-pressed={index === i} onClick={() => setIndex(i)}>{item.label}</button>)}
      </div>
    </div>
    <div className="trend-ranges" role="group" aria-label="历史价格区间">
      {(Object.keys(windows) as HistoryInterval[]).map(value => <button key={value} type="button"
        aria-pressed={value === interval} onClick={() => setInterval(value)}>{windows[value]}</button>)}
    </div>
    <HistoryCurve key={`${market.conditionId}:${selected.assetId}:${interval}`} selected={selected} index={index}
      interval={interval} conditionId={market.conditionId} />
  </section>;
}
