import { Link, useLoaderData, useLocation } from 'react-router';
import type { loadMarketDetail } from './api';
import { marketListPath } from './contract';
import type { MarketDetail, OutcomeQuote } from './contract';
import {
  FixtureBadge, MarketTime, StatusBadge, detailStatus, formatPercent, formatPrice,
  quoteMethodLabels, quoteReasonLabels, resolutionLabels, safeSourceUrl, tradingLabels,
} from './display';

function OutcomeCard({ outcome }: { outcome: OutcomeQuote }) {
  const method = outcome.method ?? 'unavailable';
  const ratio = method === 'unavailable' ? null : outcome.impliedProbability ?? null;
  const probability = formatPercent(ratio);
  return (
    <section className="outcome-card" aria-label={outcome.label}>
      <h3>{outcome.label}</h3>
      <p className="outcome-value">{probability ?? <span className="outcome-empty">缺失</span>}</p>
      {probability !== null && ratio !== null && (
        <span className="quote-meter" aria-hidden="true"><span style={{ width: `${ratio * 100}%` }} /></span>
      )}
      {probability === null && outcome.reason && <p className="missing-reason">{quoteReasonLabels[outcome.reason]}</p>}
      <dl className="quote-fields">
        <div><dt>价格</dt><dd>{method === 'unavailable' ? '—' : formatPrice(outcome.price)}</dd></div>
        <div><dt>计算口径</dt><dd>{quoteMethodLabels[method]}</dd></div>
        <div><dt>盘口价差</dt><dd>{formatPrice(outcome.spread)}</dd></div>
        {outcome.tradeAt && <div><dt>成交时间</dt><dd><MarketTime value={outcome.tradeAt} /></dd></div>}
        <div><dt>采集时间</dt><dd><MarketTime value={outcome.asOf ?? null} /></dd></div>
      </dl>
    </section>
  );
}

function ProbabilityPanel({ market }: { market: MarketDetail }) {
  return (
    <section className="panel" aria-labelledby="probability-title">
      <h2 id="probability-title">市场隐含概率</h2>
      <div className="outcome-grid">
        {market.outcomes.map((outcome) => <OutcomeCard key={outcome.label} outcome={outcome} />)}
      </div>
    </section>
  );
}

function SettlementPanel({ result }: { result: MarketDetail['settlementResult'] }) {
  return (
    <section className="panel" aria-labelledby="settlement-title">
      <h2 id="settlement-title">结算结果</h2>
      {result ? (
        <>
          {result.winningOutcome && <p className="settlement-winner">官方结果 <strong>{result.winningOutcome}</strong></p>}
          <dl className="outcome-grid" aria-label="各结果兑付比例">
            {result.payouts.map(({ label, fraction }) => (
              <div className="outcome-card" key={label}>
                <dt>{label}</dt>
                <dd className="outcome-value">{formatPercent(fraction)}</dd>
                <dd className="payout-label">兑付比例</dd>
              </div>
            ))}
          </dl>
          {result.resolvedAt && <p className="panel-note settlement-time">结算时间 <MarketTime value={result.resolvedAt} /></p>}
        </>
      ) : <p className="panel-note">结果暂不可用。</p>}
    </section>
  );
}

function RulesPanel({ market }: { market: MarketDetail }) {
  const { clarifications } = market;
  return (
    <section className="panel rules-panel" aria-labelledby="rules-title">
      <h2 id="rules-title">结算规则</h2>
      {market.rulesText ? <p className="source-text">{market.rulesText}</p> : <p className="panel-note">规则原文暂不可用。</p>}
      <div className="clarification-section">
        <h3>已发布澄清</h3>
        {clarifications?.length ? (
          <ol className="clarifications">
            {clarifications.map((text, index) => <li className="source-text" key={index}>{text}</li>)}
          </ol>
        ) : <p className="panel-note">{clarifications === null ? '澄清暂不可用。' : '暂无已发布澄清。'}</p>}
      </div>
    </section>
  );
}

function SourcesPanel({ market, officialUrl }: { market: MarketDetail; officialUrl: string | null }) {
  const urls = Array.from(new Set(market.resolutionSourceUrls.map(safeSourceUrl))).filter((url) => url !== null);
  return (
    <section className="panel sources-panel" aria-labelledby="sources-title">
      <h2 id="sources-title">判定来源</h2>
      {market.resolutionSourceName && <p className="source-name">{market.resolutionSourceName}</p>}
      {urls.length > 0 ? (
        <ul className="source-links">
          {urls.map((url) => <li key={url}><a className="text-link" href={url} target="_blank" rel="noreferrer">{url} ↗</a></li>)}
        </ul>
      ) : <p className="panel-note">暂无直接链接。</p>}
      {!officialUrl && <p className="panel-note">暂无官方子市场链接。</p>}
    </section>
  );
}

export function MarketDetailPage() {
  const market = useLoaderData<typeof loadMarketDetail>();
  const { state } = useLocation();
  const listSearch = typeof state?.listSearch === 'string' && state.listSearch ? `?${state.listSearch}` : '';
  const officialUrl = safeSourceUrl(market.marketUrl);

  return (
    <>
      <Link className="back-link" to={{ pathname: marketListPath, search: listSearch }}><span aria-hidden="true">←</span> 返回预测市场</Link>
      <header className="page-heading detail-heading">
        <div className="detail-heading-meta">
          <StatusBadge status={detailStatus(market)} />
          {market.source === 'demo' && <FixtureBadge />}
        </div>
        <h1 tabIndex={-1}>{market.question}</h1>
        {(market.eventTitle || officialUrl) && (
          <div className="detail-heading-context">
            {market.eventTitle && <p>所属事件 <span>{market.eventTitle}</span></p>}
            {officialUrl && <a className="secondary-button" href={officialUrl} target="_blank" rel="noreferrer">打开官方子市场 <span aria-hidden="true">↗</span></a>}
          </div>
        )}
      </header>

      <div className="detail-grid">
        {market.resolutionStatus === 'settled' ? <SettlementPanel result={market.settlementResult} /> : <ProbabilityPanel market={market} />}
        <section className="panel market-facts" aria-labelledby="market-facts-title">
          <h2 id="market-facts-title">市场状态</h2>
          <dl>
            <div><dt>交易状态</dt><dd>{tradingLabels[market.tradingStatus]}</dd></div>
            <div><dt>结算状态</dt><dd>{resolutionLabels[market.resolutionStatus]}</dd></div>
            <div><dt>市场结束时间</dt><dd><MarketTime value={market.marketEndUtc} /></dd></div>
          </dl>
          <p className="panel-note">规则中的判定截止时间见结算规则。</p>
        </section>
        <RulesPanel market={market} />
        <SourcesPanel market={market} officialUrl={officialUrl} />
      </div>
    </>
  );
}
