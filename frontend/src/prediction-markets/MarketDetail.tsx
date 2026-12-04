import { useRef } from 'react';
import type { Ref } from 'react';
import { Link, useLoaderData } from 'react-router';
import { marketMonitorDraftPath } from '../research/researchActions';
import type { loadMarketDetail } from './api';
import { canTrackMarket } from './contract';
import type { MarketDetail, OutcomeQuote } from './contract';
import { MarketBackLink } from './navigation';
import {
  FixtureBadge, MarketTime, StatusBadge, formatPercent, formatPrice,
  quoteMethodLabels, quoteReasonLabels, safeSourceUrl,
} from './display';

function OutcomeCard({ outcome }: { outcome: OutcomeQuote }) {
  const method = outcome.method ?? 'unavailable';
  const ratio = method === 'unavailable' ? null : outcome.impliedProbability ?? null;
  const probability = formatPercent(ratio);

  return (
    <div className="outcome-card">
      <h3>{outcome.label}</h3>
      {probability === null || ratio === null ? (
        <>
          <p className="outcome-value outcome-empty">暂无报价</p>
          <p className="outcome-context missing-reason">{outcome.reason ? quoteReasonLabels[outcome.reason] : '数据源未提供有效报价。'}</p>
        </>
      ) : (
        <>
          <p className="outcome-value">{probability}</p>
          <p className="outcome-context">{quoteMethodLabels[method]}</p>
          <span className="quote-meter" aria-hidden="true"><span style={{ width: `${ratio * 100}%` }} /></span>
        </>
      )}
    </div>
  );
}

function ProbabilityPanel({ market }: { market: MarketDetail }) {
  return (
    <section className="panel" aria-labelledby="probability-title">
      <h2 id="probability-title">市场隐含概率</h2>
      <div className="outcome-grid">
        {market.outcomes.map((outcome) => <OutcomeCard key={outcome.label} outcome={outcome} />)}
      </div>
      <details className="quote-details">
        <summary>报价明细</summary>
        <div className="quote-detail-grid">
          {market.outcomes.map(({ label, method, price, spread, tradeAt, asOf }) => (
            <div key={label}>
              <h3>{label}</h3>
              <dl className="quote-fields">
                <div><dt>价格</dt><dd>{method && method !== 'unavailable' ? formatPrice(price) : '—'}</dd></div>
                <div><dt>盘口价差</dt><dd>{formatPrice(spread)}</dd></div>
                {tradeAt && <div><dt>成交时间</dt><dd><MarketTime value={tradeAt} /></dd></div>}
                <div><dt>采集时间</dt><dd><MarketTime value={asOf ?? null} /></dd></div>
              </dl>
            </div>
          ))}
        </div>
      </details>
    </section>
  );
}

function SettlementPanel({ result }: { result: MarketDetail['settlementResult'] }) {
  return (
    <section className="panel" aria-labelledby="settlement-title">
      <h2 id="settlement-title">结算结果</h2>
      {result ? (
        <>
          {result.winningOutcome && <p className="settlement-winner">获胜结果 <strong>{result.winningOutcome}</strong></p>}
          {result.payouts ? <dl className="outcome-grid" aria-label="各结果兑付比例">
            {result.payouts.map(({ label, fraction }) => (
              <div className="outcome-card" key={label}>
                <dt>{label}</dt>
                <dd>
                  <span className="outcome-value">{formatPercent(fraction)}</span>
                  <span className="outcome-context">兑付比例</span>
                </dd>
              </div>
            ))}
          </dl> : <p className="panel-note">官方兑付数据暂不可用。</p>}
          {result.resolvedAt && <p className="panel-note settlement-time">结算时间 <MarketTime value={result.resolvedAt} /></p>}
        </>
      ) : <p className="panel-note">官方兑付数据暂不可用。</p>}
    </section>
  );
}

function RulesPanel({ market, headingRef }: { market: MarketDetail; headingRef: Ref<HTMLHeadingElement> }) {
  const { clarifications } = market;
  const urls = Array.from(new Set(market.resolutionSourceUrls.map(safeSourceUrl))).filter((url) => url !== null);

  return (
    <section className="panel rules-panel" aria-labelledby="rules-title">
      <h2 id="rules-title" ref={headingRef} tabIndex={-1}>结算规则</h2>
      {market.rulesText ? <p className="source-text">{market.rulesText}</p> : <p className="panel-note">规则原文暂不可用。</p>}
      <div className="clarification-section">
        <h3>已发布澄清</h3>
        {clarifications?.length ? (
          <ol className="clarifications">
            {clarifications.map((text, index) => <li className="source-text" key={index}>{text}</li>)}
          </ol>
        ) : <p className="panel-note">{clarifications === null ? '澄清暂不可用。' : '暂无已发布澄清。'}</p>}
      </div>
      <div className="sources-section">
        <h3>判定来源</h3>
        {market.resolutionSourceName && <p className="source-name">{market.resolutionSourceName}</p>}
        {urls.length > 0 ? (
          <ul className="source-links">
            {urls.map((url) => <li key={url}><a className="text-link" href={url} target="_blank" rel="noreferrer">{url} <span aria-hidden="true">↗</span></a></li>)}
          </ul>
        ) : <p className="panel-note">暂无直接链接。</p>}
      </div>
    </section>
  );
}

export function MarketDetailPage() {
  const market = useLoaderData<typeof loadMarketDetail>();
  const rulesHeading = useRef<HTMLHeadingElement>(null);
  const officialUrl = safeSourceUrl(market.marketUrl);

  function jumpToRules() {
    rulesHeading.current?.focus({ preventScroll: true });
    rulesHeading.current?.scrollIntoView();
  }

  return (
    <article aria-labelledby="market-question">
      <MarketBackLink />
      <header className="page-heading detail-heading">
        <h1 id="market-question" tabIndex={-1}>{market.question}</h1>
        {(market.eventTitle || market.source === 'demo') && (
          <div className="detail-heading-context">
            {market.eventTitle && <p>所属事件 <span>{market.eventTitle}</span></p>}
            {market.source === 'demo' && <FixtureBadge />}
          </div>
        )}
        <div className="detail-summary">
          <dl className="market-facts">
            <div><dt>交易状态</dt><dd><StatusBadge status={market.tradingStatus} /></dd></div>
            <div><dt>结算状态</dt><dd><StatusBadge status={market.resolutionStatus} /></dd></div>
            <div><dt>市场结束时间</dt><dd><MarketTime value={market.marketEndUtc} /></dd></div>
          </dl>
          <div className="detail-actions">
            {canTrackMarket(market) && <Link className="research-primary" to={marketMonitorDraftPath(market.conditionId)}
              state={{ marketMonitorReturn: market.conditionId }}>跟踪这个问题</Link>}
            <button className="secondary-button rules-jump" type="button" onClick={jumpToRules}>
              查看结算规则 <span aria-hidden="true">↓</span>
            </button>
            {officialUrl && <a className="secondary-button" href={officialUrl} target="_blank" rel="noreferrer">打开官方子市场 <span aria-hidden="true">↗</span></a>}
          </div>
        </div>
      </header>

      <div className="detail-grid">
        {market.resolutionStatus === 'settled'
          ? <SettlementPanel result={market.settlementResult} />
          : <ProbabilityPanel key={market.conditionId} market={market} />}
        <RulesPanel market={market} headingRef={rulesHeading} />
      </div>
    </article>
  );
}
