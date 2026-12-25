import { useCallback, useEffect, useRef, useState } from 'react';
import type { Ref } from 'react';
import { ArrowDown, ArrowUpRight, Bell, ChartPie, ChevronDown, ScrollText, Trophy } from 'lucide-react';
import { Link, useLoaderData } from 'react-router';
import { RefreshNotice, usePageRefresh } from '../shared/pageRefresh';
import { marketMonitorDraftPath } from '../research/researchActions';
import { Notice } from '../shared/surfaces';
import { useLiveFeed } from '../shared/useLiveFeed';
import type { LiveStatus } from '../shared/useLiveFeed';
import { mergeDetail, mergeMarketFeed, olderOutcome } from './quoteState';
import { readMarketDetail } from './api';
import type { loadMarketDetail } from './api';
import { activityPath, canTrackMarket, marketEventPath, marketLivePath } from './contract';
import type { LiveOutcomeQuote, MarketDetail, MarketLiveMessage, OutcomeQuote } from './contract';
import { pastScheduledEnd, useMarketDeadlines } from './useMarketDeadlines';
import { MarketBackLink } from './navigation';
import { MarketHistoryPanel } from './MarketHistoryPanel';
import {
  FixtureBadge, MarketTime, StatusBadge, formatPercent, formatPrice,
  quoteMethodLabels, quoteReasonLabels, safeSourceUrl,
} from './display';
import { FavoriteButton } from './favorites';
import { RuleTranslation, useTitles } from './Translation';
import { MarketMoveAlerts } from './MarketMoveAlerts';
import './markets.css';

const liveStatusNotices = {
  connecting: { label: '正在连接实时盘口…', tone: 'info' },
  live: { label: '实时盘口已连接', tone: 'success' },
  reconnecting: { label: '正在重连实时盘口', tone: 'warning' },
  unavailable: { label: '实时盘口暂不可用', tone: 'warning' },
} as const;

const settlementRetryDelays = [2_000, 61_000, 61_000];

function RatioTrack({ value }: { value: number }) {
  return <span className="quote-meter" aria-hidden="true"><span style={{ width: `${value * 100}%` }} /></span>;
}

function OutcomeCard({ outcome }: { outcome: OutcomeQuote }) {
  const method = outcome.method ?? 'unavailable';
  const ratio = method === 'unavailable' ? null : outcome.impliedProbability ?? null;
  const probability = formatPercent(ratio);
  const observed = method === 'last_trade' ? outcome.tradeAt : outcome.bookAt;

  return (
    <div className="outcome-card" data-outcome={outcome.label} data-quote={probability === null ? 'unavailable' : method}>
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
        {(observed || outcome.asOf) && <p className="outcome-time">
          {observed ? (method === 'last_trade' ? '成交' : '盘口') : '采集'} <MarketTime value={observed ?? outcome.asOf ?? null} seconds />
        </p>}
      </div>
    </div>
  );
}

function ProbabilityPanel({ outcomes, liveStatus }: { outcomes: (OutcomeQuote | LiveOutcomeQuote)[]; liveStatus: LiveStatus | null }) {
  const notice = liveStatus && liveStatusNotices[liveStatus];
  return (
    <section className="research-panel market-quote-panel" aria-labelledby="probability-title">
      <div className="research-panel-heading">
        <h2 id="probability-title"><ChartPie size={18} aria-hidden="true" />市场隐含概率</h2>
        {notice && <p className="market-quote-status" data-tone={notice.tone} role="status">{notice.label}</p>}
      </div>
      <div className="outcome-grid">
        {outcomes.map((outcome) => <OutcomeCard key={outcome.label} outcome={outcome} />)}
      </div>
      <details className="quote-details">
        <summary>报价明细<ChevronDown className="market-disclosure-icon" size={16} aria-hidden="true" /></summary>
        <div className="quote-detail-grid">
          {outcomes.map((outcome) => {
            const { label, method, price, spread, tradeAt } = outcome;
            const live = 'lastTradePrice' in outcome ? outcome : null;
            return (
              <div key={label} data-outcome={label}>
                <h3>{label}</h3>
                <dl className="quote-fields">
                  <div><dt>价格</dt><dd>{method && method !== 'unavailable' ? formatPrice(price) : '—'}</dd></div>
                  <div><dt>买一价</dt><dd>{formatPrice(outcome.bestBid)}</dd></div>
                  {outcome.bidSize != null && <div><dt>买一数量</dt><dd>{outcome.bidSize.toLocaleString('zh-CN')}</dd></div>}
                  <div><dt>卖一价</dt><dd>{formatPrice(outcome.bestAsk)}</dd></div>
                  {outcome.askSize != null && <div><dt>卖一数量</dt><dd>{outcome.askSize.toLocaleString('zh-CN')}</dd></div>}
                  <div><dt>盘口价差</dt><dd>{formatPrice(spread)}</dd></div>
                  {live?.lastTradePrice != null && <div><dt>最近成交价</dt><dd>{formatPrice(live.lastTradePrice)}</dd></div>}
                  {tradeAt && <div><dt>成交时间</dt><dd><MarketTime value={tradeAt} seconds /></dd></div>}
                  {outcome.bookAt && <div><dt>盘口时间</dt><dd><MarketTime value={outcome.bookAt} seconds /></dd></div>}
                  <div><dt>采集时间</dt><dd>{outcome.asOf ? <MarketTime value={outcome.asOf} seconds /> : '—'}</dd></div>
                </dl>
              </div>
            );
          })}
        </div>
      </details>
    </section>
  );
}

function SettlementPanel({ result, retry, recovering }: {
  result: MarketDetail['settlementResult']; retry?: () => void; recovering: boolean;
}) {
  const { payouts, winningOutcome, resolvedAt } = result ?? {};
  return (
    <section className="research-panel market-quote-panel" aria-labelledby="settlement-title">
      <div className="research-panel-heading">
        <h2 id="settlement-title"><Trophy size={18} aria-hidden="true" />结算结果</h2>
        {winningOutcome && <p className="market-winner">获胜结果 <strong>{winningOutcome}</strong></p>}
      </div>
      {payouts ? <>
        <p className="market-panel-note market-payout-label" id="payouts-label">各结果兑付比例</p>
        <dl className="outcome-grid" aria-labelledby="payouts-label">
          {payouts.map(({ label, fraction }) => {
            const payout = formatPercent(fraction);
            return <div className="outcome-card" key={label} data-outcome={label}>
              <dt className="outcome-heading">{label}</dt>
              <dd>
                <span className="outcome-value">{payout ?? '—'}</span>
                {payout !== null && <RatioTrack value={fraction} />}
              </dd>
            </div>;
          })}
        </dl>
      </> : <Notice tone="warning">
        <span>官方兑付数据暂不可用。</span>
        {retry && <button className="text-link" type="button" disabled={recovering} onClick={retry}>
          {recovering ? '正在核对兑付…' : '重新核对兑付'}
        </button>}
      </Notice>}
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
        <h2 id="rules-title" ref={headingRef} tabIndex={-1}><ScrollText size={18} aria-hidden="true" />结算规则</h2>
      </div>
      {market.source === 'polymarket' && market.rulesText && /[a-z]/i.test(market.rulesText) &&
        <RuleTranslation key={market.rulesText} id={market.conditionId} original={market.rulesText} />}
      {market.rulesText ? <p className="source-text">{market.rulesText}</p> : <Notice tone="warning">规则原文暂不可用。</Notice>}
      <div className="sources-section">
        <h3>判定来源</h3>
        {market.resolutionSourceName && <p className="source-name">{market.resolutionSourceName}</p>}
        {urls.length > 0 ? (
          <ul className="source-links">
            {urls.map((url) => <li key={url}><a className="text-link" href={url} target="_blank" rel="noreferrer">{url} <ArrowUpRight size={14} aria-hidden="true" /></a></li>)}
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

function MarketDetailView({ snapshot: initial }: { snapshot: MarketDetail }) {
  const { conditionId } = initial;
  const [recovering, setRecovering] = useState(false);
  // The bounded settlement recovery loop owns detail reads until it finishes.
  const refresh = usePageRefresh(initial, async (current, signal) => {
    const next = await readMarketDetail(conditionId, signal);
    return mergeDetail(current, next);
  }, current => current.source === 'polymarket' && !recovering && current.resolutionStatus !== 'settled' ? 60_000 : 0);
  const { data: market, update } = refresh;
  const pastEnd = pastScheduledEnd(market, useMarketDeadlines([market]));
  const canStream = market.source === 'polymarket' && market.tradingStatus === 'open' && market.resolutionStatus !== 'settled';
  const mergeFeed = useCallback((previous: MarketLiveMessage | null, next: MarketLiveMessage) =>
    mergeMarketFeed(initial, previous, next), [initial]);
  const { data, status } = useLiveFeed<MarketLiveMessage>(canStream ? marketLivePath(conditionId) : null, mergeFeed);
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
      update(current => mergeDetail(current, {
        ...current, tradingStatus: 'closed', resolutionStatus: 'settled',
        settlementResult: { payouts: null, winningOutcome: resolved.winningOutcome, resolvedAt: resolved.resolvedAt },
      }));
      setRecovering(true);
    }
  }, [resolved, update]);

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
        const detail = await readMarketDetail(conditionId, AbortSignal.any([controller.signal, AbortSignal.timeout(15_000)]));
        if (controller.signal.aborted) return;
        update(current => mergeDetail(current, detail));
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
  }, [conditionId, recovering, update]);

  const outcomes = market.outcomes.map((outcome) => {
    const live = canStream && data?.type === 'quotes' && data.outcomes.find(({ assetId, label }) =>
      outcome.assetId === null ? label === outcome.label : assetId === outcome.assetId);
    if (!live || olderOutcome(live, outcome)) return outcome;
    return { ...live, label: outcome.label };
  });
  const rulesHeading = useRef<HTMLHeadingElement>(null);
  const officialUrl = safeSourceUrl(market.marketUrl);
  const language = useTitles([market]);
  const title = language.display(market);
  const eventTitle = market.eventTitle === market.question ? null : title.eventTitle;
  const [editing, setEditing] = useState(false);
  const canAlert = market.source === 'polymarket' && resolved === null && canTrackMarket(market);

  function jumpToRules() {
    rulesHeading.current?.focus({ preventScroll: true });
    rulesHeading.current?.scrollIntoView();
  }

  return (
    <article className="market-detail" aria-labelledby="market-question">
      <header className="market-detail-heading">
        <div className="market-detail-nav">
          <MarketBackLink />
          <div className="market-tools">
            {market.source === 'polymarket' && language.control}
            <FavoriteButton market={market} />
          </div>
          {officialUrl && <a className="back-link" href={officialUrl} target="_blank" rel="noreferrer">打开官方子市场 <ArrowUpRight size={15} aria-hidden="true" /></a>}
        </div>
        <div className="market-question">
          <h1 id="market-question" tabIndex={-1} title={market.question}>{title.question}</h1>
          {(eventTitle || market.source === 'demo') && (
            <div className="market-detail-context">
              {eventTitle && <p>所属事件 <span>{eventTitle}</span></p>}
              {officialUrl && market.eventSlug && <Link className="text-link"
                to={marketEventPath(market.eventSlug, tradingStatus === 'closed')}>同事件合约</Link>}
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
            <Link className="secondary-button" to={activityPath + '?' + new URLSearchParams({
              conditionId: market.conditionId, minimum: '0', tab: 'flow',
            })}>成交与资金流向</Link>
            {canAlert && <button type="button" className="secondary-button" aria-expanded={editing}
              onClick={() => setEditing(!editing)}>价格异动提醒</button>}
            {resolved === null && canTrackMarket(market) && <Link className="research-primary" to={marketMonitorDraftPath(market.conditionId)}
              state={{ marketMonitorReturn: market.conditionId }}><Bell size={15} aria-hidden="true" />跟踪这个问题</Link>}
            <button className="research-ghost-link" type="button" onClick={jumpToRules}>
              查看结算规则 <ArrowDown size={15} aria-hidden="true" />
            </button>
          </div>
        </div>
      </header>

      {canAlert && editing && <MarketMoveAlerts market={market} title={title.question} />}
      {pastEnd && resolutionStatus !== 'settled' && <Notice tone="warning" announce="polite">
        已到预定结束时间，暂不接受新增跟踪。交易状态和结算结果仍以市场更新为准。
      </Notice>}
      {!recovering && resolutionStatus !== 'settled' && <RefreshNotice subject="市场详情" refresh={refresh} />}
      <div className="detail-grid">
        <div className="market-detail-figures">
          {resolutionStatus === 'settled'
            ? <SettlementPanel result={settlement} recovering={recovering}
              retry={market.source === 'polymarket' ? () => setRecovering(true) : undefined} />
            : <ProbabilityPanel outcomes={outcomes} liveStatus={canStream ? status : null} />}
          {tradingStatus === 'open' && resolutionStatus !== 'settled' && <MarketHistoryPanel market={market} />}
        </div>
        <RulesPanel market={market} headingRef={rulesHeading} />
      </div>
    </article>
  );
}
