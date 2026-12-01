import { useState } from 'react';
import {
  Navigate, Outlet, isRouteErrorResponse, useLoaderData, useMatches, useNavigate, useNavigation, useOutletContext,
  useRevalidator, useRouteError,
} from 'react-router';
import { FixtureBadge, UtcTime } from '../shared/display';
import type { loadInstruments, loadOverview } from './api';
import { stockPath } from './contract';
import type { Evidence, Instrument, Overview } from './contract';
import { StockBrief } from './StockBrief';
import { StockDaily } from './StockDaily';
import { SourceNote, barTarget, indicatorTarget, isDemoSource, newsHref } from './display';
import './stocks.css';

const venues: Record<string, string> = { XNAS: 'Nasdaq', XNYS: 'NYSE' };
const sentiments = { positive: '正面', negative: '负面', neutral: '中性' };

export function StockLayout() {
  const instruments = useLoaderData<typeof loadInstruments>();
  const activeInstrument = useMatches().at(-1)?.params.instrumentId;
  const navigation = useNavigation();
  const navigate = useNavigate();
  const selected = instruments.find(({ id }) => stockPath(id) === navigation.location?.pathname)
    ?? instruments.find(({ id }) => id === activeInstrument);
  const groups = [
    { label: '美股', items: instruments.filter(({ assetClass }) => assetClass !== 'crypto') },
    { label: '加密货币', items: instruments.filter(({ assetClass }) => assetClass === 'crypto') },
  ];

  return (
    <>
      <header className="page-heading stock-toolbar">
        <h1 tabIndex={-1}>行情研究</h1>
        {instruments.length > 0 && (
          <label className="stock-field stock-picker">
            <span>选择标的</span>
            <select value={selected?.id ?? ''} onChange={(event) => void navigate(stockPath(event.currentTarget.value))}>
              {!selected && <option value="" disabled>选择标的</option>}
              {groups.map(({ label, items }) => items.length > 0 && (
                <optgroup key={label} label={label}>
                  {items.map(({ id, symbol, name, assetClass }) => (
                    <option key={id} value={id}>{assetClass === 'crypto' || symbol === name ? symbol : `${symbol} · ${name}`}</option>
                  ))}
                </optgroup>
              ))}
            </select>
          </label>
        )}
      </header>
      <Outlet context={instruments} />
    </>
  );
}

export function StockLanding() {
  const instruments = useOutletContext<Instrument[]>();
  const first = instruments[0];
  return first
    ? <Navigate to={stockPath(first.id)} replace />
    : <section className="empty-state"><h2>暂无可选标的</h2></section>;
}

export function StockRouteError({ detail = false }: { detail?: boolean }) {
  const error = useRouteError();
  const revalidator = useRevalidator();
  const missing = detail && isRouteErrorResponse(error) && error.status === 404;
  const Heading = detail ? 'h2' : 'h1';

  return (
    <section className="empty-state route-state">
      <Heading tabIndex={-1}>{missing ? '找不到该标的' : detail ? '无法加载概览' : '无法加载标的列表'}</Heading>
      <p>{missing ? '请从列表中选择其他标的。' : '请确认本地后端已启动，再重试。'}</p>
      {!missing && (
        <button className="secondary-button" type="button" onClick={() => void revalidator.revalidate()} disabled={revalidator.state !== 'idle'}>
          {revalidator.state === 'idle' ? '重试' : '正在重试…'}
        </button>
      )}
    </section>
  );
}

function StockNewsPanel({ instrument, news, newsMeta }: Pick<Overview, 'instrument' | 'news' | 'newsMeta'>) {
  const isCrypto = instrument.assetClass === 'crypto';
  const hasNoNewsFeed = isCrypto && news.length === 0 && newsMeta.status === 'empty' && !newsMeta.fetchedAt;
  const emptyMessage = newsMeta.status === 'unavailable' ? '新闻暂不可用。' : '近 7 天暂无新闻。';

  return (
    <section className="panel stock-news" aria-labelledby="stock-news-title">
      <div className="stock-panel-heading">
        <h2 id="stock-news-title">{isCrypto ? '相关新闻' : '个股新闻'}</h2>
        {!hasNoNewsFeed && <span className="stock-chart-unit">近 7 天</span>}
      </div>
      {!hasNoNewsFeed && <SourceNote meta={newsMeta} />}
      {news.length > 0 ? (
        <ul className="stock-news-list" role="list">
          {news.map((article) => {
            const href = newsHref(article);
            return (
              <li key={article.id}>
                <h3>
                  {href ? <a className="text-link" href={href} target="_blank" rel="noreferrer">{article.title} <span aria-hidden="true">↗</span></a> : article.title}
                </h3>
                <p className="stock-news-byline">{article.publisher} · <UtcTime value={article.publishedAt} /></p>
                {article.providerSentiment && <p className="stock-news-byline">来源情绪 {sentiments[article.providerSentiment]}</p>}
              </li>
            );
          })}
        </ul>
      ) : <p className="stock-empty">{hasNoNewsFeed ? '该交易对暂未接入新闻。' : emptyMessage}</p>}
    </section>
  );
}

function StockOverview({ overview }: { overview: Overview }) {
  const switching = useNavigation().state !== 'idle';
  const { instrument, bars, marketMeta, news, newsMeta } = overview;
  const isCrypto = instrument.assetClass === 'crypto';
  const quoteCurrency = instrument.quote ?? instrument.currency;
  const marketVenue = marketMeta.venue === 'Synthetic' ? 'Synthetic（模拟）' : marketMeta.venue;
  const listingVenue = instrument.mic ? venues[instrument.mic] ?? instrument.mic : null;
  const venue = marketVenue ?? listingVenue;
  const [selection, setSelection] = useState({ date: bars.at(-1)?.sessionDate });

  function selectDate(date: string) {
    setSelection({ date });
  }

  function selectEvidence(evidence: Exclude<Evidence, { kind: 'news' }>) {
    const target = document.getElementById(evidence.kind === 'bar' ? barTarget : indicatorTarget(evidence.metric));
    selectDate(evidence.sessionDate);
    requestAnimationFrame(() => {
      target?.focus({ preventScroll: true });
      target?.scrollIntoView({ block: 'center' });
    });
  }

  return (
    <>
      <header className="stock-identity">
        <div className="heading-line">
          <h2>{instrument.symbol}{!isCrypto && instrument.name !== instrument.symbol && <span>{instrument.name}</span>}</h2>
          {isDemoSource(marketMeta) && <FixtureBadge />}
        </div>
        {isCrypto
          ? <p>交易场所 {venue ?? '暂不可用'} · 报价币种 {quoteCurrency} · {instrument.timezone}</p>
          : <p>{[venue, quoteCurrency, instrument.timezone].filter(Boolean).join(' · ')}</p>}
      </header>
      <div className="stock-grid">
        <StockDaily overview={overview} quoteCurrency={quoteCurrency} selection={selection} onSelectDate={selectDate} />
        <StockNewsPanel instrument={instrument} news={news} newsMeta={newsMeta} />
        {/* 切换开始时卸载旧面板，取消正在生成的解读。 */}
        <StockBrief
          key={switching ? 'switching' : 'active'}
          overview={overview}
          switching={switching}
          onSelectEvidence={selectEvidence}
        />
      </div>
    </>
  );
}

export function StockDetailPage() {
  const overview = useLoaderData<typeof loadOverview>();
  return <StockOverview key={`${overview.instrument.id}/${overview.snapshotId}`} overview={overview} />;
}
