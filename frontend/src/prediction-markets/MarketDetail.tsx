import { useEffect, useRef, useState } from 'react';
import type { Ref } from 'react';
import { Link, useLoaderData } from 'react-router';
import { marketMonitorDraftPath } from '../research/researchActions';
import { Notice } from '../shared/surfaces';
import { useLiveFeed } from '../shared/useLiveFeed';
import type { LiveStatus } from '../shared/useLiveFeed';
import { readMarketDetail } from './api';
import type { loadMarketDetail } from './api';
import { canTrackMarket, marketLivePath } from './contract';
import type { LiveOutcomeQuote, MarketDetail, MarketLiveMessage, OutcomeQuote } from './contract';
import { MarketBackLink } from './navigation';
import {
  FixtureBadge, MarketTime, StatusBadge, formatPercent, formatPrice,
  quoteMethodLabels, quoteReasonLabels, safeSourceUrl,
} from './display';
import './markets.css';

const liveStatusNotices = {
  connecting: { label: '正在连接实时盘口…', tone: 'info' },
  live: { label: '实时盘口已连接', tone: 'success' },
  reconnecting: { label: '正在重连实时盘口', tone: 'warning' },
  unavailable: { label: '实时盘口暂不可用', tone: 'warning' },
} as const;

const settlementRetryDelays = [2_000, 61_000, 61_000];

function RatioTrack({ value }: { value: number }) {
  return <span className="quote-meter" aria-hidden="true"><span style={{ transform: `translateX(${(value - 1) * 100}%)` }} /></span>;
}

function OutcomeCard({ outcome }: { outcome: OutcomeQuote }) {
  const method = outcome.method ?? 'unavailable';
  const ratio = method === 'unavailable' ? null : outcome.impliedProbability ?? null;
  const probability = formatPercent(ratio);

  return (
    <div className="outcome-card" data-quote={probability === null ? 'unavailable' : method}>
      <div className="outcome-heading">
        <h3>{outcome.label}</h3>
        {probability !== null && <span className="outcome-method">{quoteMethodLabels[method]}</span>}
      </div>
      <div>
        {probability === null || ratio === null ? (
          <>
            <p className="outcome-value outcome-empty">暂无报价</p>
            <p className="outcome-context missing-reason">{outcome.reason ? quoteReasonLabels[outcome.reason] : '数据源未提供有效报价。'}</p>
          </>
        ) : (
          <>
            <p className="outcome-value">{probability}</p>
            <RatioTrack value={ratio} />
          </>
        )}
      </div>
    </div>
  );
}

function ProbabilityPanel({ outcomes, liveStatus }: { outcomes: (OutcomeQuote | LiveOutcomeQuote)[]; liveStatus: LiveStatus | null }) {
  const notice = liveStatus && liveStatusNotices[liveStatus];
  return (
    <section className="research-panel market-quote-panel" aria-labelledby="probability-title">
      <div className="research-panel-heading"><h2 id="probability-title">市场隐含概率</h2></div>
      {notice && <Notice tone={notice.tone} announce="polite">{notice.label}</Notice>}
      <div className="outcome-grid">
        {outcomes.map((outcome) => <OutcomeCard key={outcome.label} outcome={outcome} />)}
      </div>
      <details className="quote-details">
        <summary className="research-ghost-link">报价明细<span className="market-disclosure-icon" aria-hidden="true" /></summary>
        <div className="quote-detail-grid">
          {outcomes.map((outcome) => {
            const { label, method, price, spread, tradeAt, asOf } = outcome;
            const live = 'bestBid' in outcome ? outcome : null;
            return (
              <div key={label}>
                <h3>{label}</h3>
                <dl className="quote-fields">
                  <div><dt>价格</dt><dd>{method && method !== 'unavailable' ? formatPrice(price) : '—'}</dd></div>
                  {live && <>
                    <div><dt>买一价</dt><dd>{formatPrice(live.bestBid)}</dd></div>
                    <div><dt>卖一价</dt><dd>{formatPrice(live.bestAsk)}</dd></div>
                  </>}
                  <div><dt>盘口价差</dt><dd>{formatPrice(spread)}</dd></div>
                  {live?.lastTradePrice != null && <div><dt>最近成交价</dt><dd>{formatPrice(live.lastTradePrice)}</dd></div>}
                  {tradeAt && <div><dt>成交时间</dt><dd><MarketTime value={tradeAt} /></dd></div>}
                  <div><dt>采集时间</dt><dd><MarketTime value={asOf ?? null} /></dd></div>
                </dl>
              </div>
            );
          })}
        </div>
      </details>
    </section>
  );
}

function SettlementPanel({ result }: { result: MarketDetail['settlementResult'] }) {
  const { payouts, winningOutcome, resolvedAt } = result ?? {};
  return (
    <section className="research-panel market-quote-panel" aria-labelledby="settlement-title">
      <div className="research-panel-heading"><h2 id="settlement-title">结算结果</h2></div>
      {winningOutcome && <Notice tone="success">获胜结果 <strong>{winningOutcome}</strong></Notice>}
      {payouts ? <dl className="outcome-grid" aria-label="各结果兑付比例">
        {payouts.map(({ label, fraction }) => {
          const payout = formatPercent(fraction);
          return (
            <div className="outcome-card" key={label} data-winner={label === winningOutcome || undefined}>
              <dt className="outcome-heading">{label}</dt>
              <dd>
                <span className="outcome-value">{payout ?? '—'}</span>
                <span className="outcome-context">兑付比例</span>
                {payout !== null && <RatioTrack value={fraction} />}
              </dd>
            </div>
          );
        })}
      </dl> : <Notice tone="warning">官方兑付数据暂不可用。</Notice>}
      {resolvedAt && <p className="market-panel-note settlement-time">结算时间 <MarketTime value={resolvedAt} /></p>}
    </section>
  );
}

function RulesPanel({ market, headingRef }: { market: MarketDetail; headingRef: Ref<HTMLHeadingElement> }) {
  const { clarifications } = market;
  const urls = Array.from(new Set(market.resolutionSourceUrls.map(safeSourceUrl))).filter((url) => url !== null);

  return (
    <section className="research-panel rules-panel" aria-labelledby="rules-title">
      <div className="research-panel-heading">
        <h2 id="rules-title" ref={headingRef} tabIndex={-1}>结算规则</h2>
      </div>
      {market.rulesText ? <p className="source-text">{market.rulesText}</p> : <Notice tone="warning">规则原文暂不可用。</Notice>}
      <div className="sources-section">
        <h3>判定来源</h3>
        {market.resolutionSourceName && <p className="source-name">{market.resolutionSourceName}</p>}
        {urls.length > 0 ? (
          <ul className="source-links">
            {urls.map((url) => <li key={url}><a className="text-link" href={url} target="_blank" rel="noreferrer">{url} <span aria-hidden="true">↗</span></a></li>)}
          </ul>
        ) : <p className="market-panel-note">暂无直接链接。</p>}
      </div>
      <div className="clarification-section">
        <h3>已发布澄清</h3>
        {clarifications?.length ? (
          <ol className="clarifications">
            {clarifications.map((text, index) => <li className="source-text" key={index}>{text}</li>)}
          </ol>
        ) : clarifications === null ? <Notice tone="warning">澄清暂不可用。</Notice> :
          <p className="market-panel-note">暂无已发布澄清。</p>}
      </div>
    </section>
  );
}

export function MarketDetailPage() {
  const market = useLoaderData<typeof loadMarketDetail>();
  return <MarketDetailView key={market.conditionId} snapshot={market} />;
}

function mergeClosedMarket(current: MarketDetail, detail: MarketDetail): MarketDetail {
  if (current.resolutionStatus === 'settled' && detail.resolutionStatus !== 'settled') return current;
  const prior = current.settlementResult;
  if (!prior) return detail;
  return { ...detail, settlementResult: {
    payouts: detail.settlementResult?.payouts ?? prior.payouts,
    winningOutcome: detail.settlementResult?.winningOutcome ?? prior.winningOutcome,
    resolvedAt: detail.settlementResult?.resolvedAt ?? prior.resolvedAt,
  } };
}

function MarketDetailView({ snapshot }: { snapshot: MarketDetail }) {
  const { conditionId } = snapshot;
  const [updated, setUpdated] = useState<MarketDetail | null>(null);
  const [recovering, setRecovering] = useState(false);
  const market = updated ?? snapshot;
  const canStream = market.source === 'polymarket' && market.tradingStatus === 'open' && market.resolutionStatus !== 'settled';
  const { data, status } = useLiveFeed<MarketLiveMessage>(canStream ? marketLivePath(conditionId) : null);
  const resolved = data?.type === 'resolved' ? data : null;
  const resolutionStatus = resolved ? 'settled' : market.resolutionStatus;
  const tradingStatus = resolved ? 'closed' : market.tradingStatus;
  const settlement = market.settlementResult ?? (resolved && {
    payouts: null, winningOutcome: resolved.winningOutcome, resolvedAt: resolved.resolvedAt,
  });
  const needsRefresh = (canStream && (status === 'reconnecting' || status === 'unavailable')) ||
    (market.source === 'polymarket' && resolutionStatus === 'settled' && !settlement?.payouts);

  useEffect(() => {
    if (resolved) {
      setUpdated((current) => mergeClosedMarket(current ?? snapshot, {
        ...(current ?? snapshot), tradingStatus: 'closed', resolutionStatus: 'settled',
        settlementResult: { payouts: null, winningOutcome: resolved.winningOutcome, resolvedAt: resolved.resolvedAt },
      }));
      setRecovering(true);
    }
  }, [resolved, snapshot]);

  useEffect(() => {
    if (needsRefresh) setRecovering(true);
  }, [needsRefresh]);

  useEffect(() => {
    if (!recovering) return;
    const controller = new AbortController();
    let timer: number | undefined;
    let retry = 0;
    async function refresh() {
      try {
        const detail = await readMarketDetail(conditionId, controller.signal);
        if (controller.signal.aborted) return;
        if (detail.tradingStatus === 'closed' || detail.resolutionStatus === 'settled') {
          setUpdated((current) => mergeClosedMarket(current ?? snapshot, detail));
        }
        if (detail.resolutionStatus === 'settled' && detail.settlementResult?.payouts) {
          setRecovering(false);
          return;
        }
      } catch {
        // A subsequent attempt can recover from an upstream failure or an expired cache.
      }
      if (controller.signal.aborted) return;
      const delay = settlementRetryDelays[retry++];
      if (delay === undefined) setRecovering(false);
      else timer = window.setTimeout(() => void refresh(), delay);
    }
    void refresh();
    return () => {
      controller.abort();
      window.clearTimeout(timer);
    };
  }, [conditionId, recovering, snapshot]);

  const outcomes = market.outcomes.map((outcome) => {
    const live = canStream && data?.type === 'quotes' && data.outcomes.find(({ assetId, label }) =>
      outcome.assetId === null ? label === outcome.label : assetId === outcome.assetId);
    return live ? { ...live, label: outcome.label } : outcome;
  });
  const rulesHeading = useRef<HTMLHeadingElement>(null);
  const officialUrl = safeSourceUrl(market.marketUrl);

  function jumpToRules() {
    rulesHeading.current?.focus({ preventScroll: true });
    rulesHeading.current?.scrollIntoView();
  }

  return (
    <article className="market-detail" aria-labelledby="market-question">
      <header className="market-detail-heading">
        <MarketBackLink />
        <div className="research-heading">
          <h1 id="market-question" tabIndex={-1}>{market.question}</h1>
          {(market.eventTitle || market.source === 'demo') && (
            <div className="market-detail-context">
              {market.eventTitle && <p>所属事件 <span>{market.eventTitle}</span></p>}
              {market.source === 'demo' && <FixtureBadge />}
            </div>
          )}
        </div>
        <div className="detail-summary">
          <dl className="market-facts">
            <div><dt>交易状态</dt><dd><StatusBadge status={tradingStatus} /></dd></div>
            <div><dt>结算状态</dt><dd><StatusBadge status={resolutionStatus} /></dd></div>
            <div><dt>市场结束时间</dt><dd><MarketTime value={market.marketEndUtc} /></dd></div>
          </dl>
          <div className="detail-actions">
            {resolved === null && canTrackMarket(market) && <Link className="research-primary" to={marketMonitorDraftPath(market.conditionId)}
              state={{ marketMonitorReturn: market.conditionId }}>跟踪这个问题</Link>}
            <button className="research-ghost-link" type="button" onClick={jumpToRules}>
              查看结算规则 <span aria-hidden="true">↓</span>
            </button>
            {officialUrl && <a className="research-ghost-link" href={officialUrl} target="_blank" rel="noreferrer">打开官方子市场 <span aria-hidden="true">↗</span></a>}
          </div>
        </div>
      </header>

      <div className="detail-grid">
        {resolutionStatus === 'settled'
          ? <SettlementPanel result={settlement} />
          : <ProbabilityPanel outcomes={outcomes} liveStatus={canStream ? status : null} />}
        <RulesPanel market={market} headingRef={rulesHeading} />
      </div>
    </article>
  );
}
