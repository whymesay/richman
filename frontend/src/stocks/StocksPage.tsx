import { useLayoutEffect, useMemo, useRef, useState } from 'react';
import type { KeyboardEvent } from 'react';
import {
  Navigate, Outlet, isRouteErrorResponse, useLoaderData, useMatches, useNavigate, useNavigation, useOutletContext,
  useRevalidator, useRouteError,
} from 'react-router';
import { UtcTime } from '../shared/display';
import { useLiveFeed } from '../shared/useLiveFeed';
import { instrumentLivePath } from './api';
import type { InstrumentDetail, loadInstruments } from './api';
import { barsInRange } from './chartRange';
import type { ChartRange, DailyView } from './chartRange';
import { cryptoPath, stockPath } from './contract';
import type { Evidence, Instrument, LatestQuote, Overview } from './contract';
import { InstrumentPicker } from './InstrumentPicker';
import { StockBrief, useStockBrief } from './StockBrief';
import { StockDaily, StockQuote } from './StockDaily';
import { SourceNote, barTarget, briefTarget, indicatorTarget, newsHref } from './display';
import './stocks.css';

const sentiments = { positive: '正面', negative: '负面', neutral: '中性' };
const researchTabs = [
  { name: 'news', label: '新闻', id: 'stock-news-tab', target: 'stock-news-panel' },
  { name: 'brief', label: 'Agent 解读', id: 'stock-brief-tab', target: briefTarget },
] as const;
type ResearchPanel = typeof researchTabs[number]['name'];

export function StockLayout() {
  const instruments = useLoaderData<typeof loadInstruments>();
  const matches = useMatches();
  const activeInstrument = matches.at(-1)?.params.instrumentId;
  const crypto = matches.some(({ pathname }) => pathname === cryptoPath);
  const navigation = useNavigation();
  const navigate = useNavigate();
  const pickerInstruments = crypto ? instruments.filter(({ assetClass }) => assetClass === 'crypto') : instruments;
  const selected = pickerInstruments.find(({ id }) => stockPath(id) === navigation.location?.pathname)
    ?? pickerInstruments.find(({ id }) => id === activeInstrument);

  return (
    <>
      <header className="stock-toolbar">
        <h1 tabIndex={-1}>{crypto ? '加密货币' : '行情研究'}</h1>
        {pickerInstruments.length > 0 && (
          <InstrumentPicker instruments={pickerInstruments} selected={selected} onSelect={(id) => void navigate(stockPath(id))} />
        )}
      </header>
      <Outlet context={instruments} />
    </>
  );
}

export function StockLanding() {
  const instruments = useOutletContext<Instrument[]>();
  const crypto = useMatches().some(({ pathname }) => pathname === cryptoPath);
  const first = instruments.find(({ assetClass }) => (assetClass === 'crypto') === crypto);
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

function focusAndScroll(target: HTMLElement | null, block: ScrollLogicalPosition) {
  if (!target?.isConnected || target.hidden) return;
  target.focus({ preventScroll: true });
  target.scrollIntoView({ block });
}

function StockOverview({ overview, latestQuote, panel, onSelectPanel, refreshed, setRefreshed }: InstrumentDetail & {
  panel: ResearchPanel;
  onSelectPanel: (panel: ResearchPanel) => void;
  refreshed: boolean;
  setRefreshed: (refreshed: boolean) => void;
}) {
  const switching = useNavigation().state !== 'idle';
  const { instrument, bars, indicators, marketMeta, news, newsMeta } = overview;
  const quoteCurrency = instrument.quote ?? instrument.currency;
  const livePath = marketMeta.source === 'demo' ? null : instrumentLivePath(instrument.id);
  const { data: liveQuote, status: liveStatus } = useLiveFeed<LatestQuote>(livePath);
  const [view, setView] = useState<DailyView>({ range: '3m' });
  const [hoverDate, setHoverDate] = useState<string | null>(null);
  const [citation, setCitation] = useState<{ targetId: string; source: HTMLButtonElement } | null>(null);
  const returnFocus = useRef<HTMLButtonElement | null>(null);
  const briefPanel = useRef<HTMLDivElement>(null);
  const brief = useStockBrief(overview, switching);
  const rangeBars = useMemo(() => barsInRange(bars, view.range), [bars, view.range]);
  const indicatorsByDate = useMemo(() => new Map(indicators.map((row) => [row.sessionDate, row])), [indicators]);
  const selectedBar = rangeBars.find(({ sessionDate }) => sessionDate === view.date) ?? rangeBars.at(-1);
  const reading = bars.find(({ sessionDate }) => sessionDate === hoverDate) ?? selectedBar;

  useLayoutEffect(() => {
    const target = citation ? document.getElementById(citation.targetId) : returnFocus.current;
    returnFocus.current = null;
    focusAndScroll(target, 'center');
  }, [citation]);

  useLayoutEffect(() => {
    if (refreshed && brief.state.kind === 'idle' && !switching) {
      focusAndScroll(briefPanel.current, 'nearest');
    }
  }, [refreshed, brief.state.kind, switching]);

  function selectRange(range: ChartRange) {
    setHoverDate(null);
    const date = barsInRange(bars, range).some(({ sessionDate }) => sessionDate === selectedBar?.sessionDate)
      ? selectedBar?.sessionDate : undefined;
    setView({ range, date });
  }

  function selectDate(date: string) {
    setHoverDate(null);
    setView({ range: rangeBars.some(({ sessionDate }) => sessionDate === date) ? view.range : 'all', date });
  }

  function selectEvidence(evidence: Exclude<Evidence, { kind: 'news' }>, source: HTMLButtonElement) {
    const date = evidence.sessionDate;
    setHoverDate(null);
    setView({ range: rangeBars.some(({ sessionDate }) => sessionDate === date) ? view.range : 'all', date });
    setCitation({ targetId: evidence.kind === 'bar' ? barTarget : indicatorTarget(evidence.metric), source });
  }

  function returnToCitation() {
    if (!citation) return;
    returnFocus.current = citation.source;
    setCitation(null);
  }

  function selectPanel(next: ResearchPanel) {
    if (next === 'news') setCitation(null);
    onSelectPanel(next);
  }

  function openBrief() {
    setCitation(null);
    setRefreshed(false);
    onSelectPanel('brief');
    void brief.generate();
    requestAnimationFrame(() => focusAndScroll(briefPanel.current, 'nearest'));
  }

  async function refreshBrief() {
    await brief.refresh();
    setRefreshed(true);
  }

  function navigateTabs(event: KeyboardEvent<HTMLDivElement>) {
    if (!['ArrowLeft', 'ArrowRight', 'Home', 'End'].includes(event.key)) return;
    event.preventDefault();
    const index = event.key === 'Home' ? 0 : event.key === 'End' ? 1 : panel === 'news' ? 1 : 0;
    const tab = researchTabs[index];
    selectPanel(tab.name);
    document.getElementById(tab.id)?.focus();
  }

  const citationReturn = citation && panel === 'brief' && !switching && brief.state.kind === 'ready' ? {
    targetId: citation.targetId,
    button: (
      <button className="stock-citation stock-citation-return" type="button" onClick={returnToCitation}>
        <span aria-hidden="true">←</span> 返回引用
      </button>
    ),
  } : null;

  return (
    <>
      <StockQuote
        instrument={instrument}
        marketMeta={marketMeta}
        quoteCurrency={quoteCurrency}
        latestQuote={latestQuote}
        liveQuote={liveQuote}
        liveStatus={livePath ? liveStatus : null}
        reading={reading}
        values={reading ? indicatorsByDate.get(reading.sessionDate) : undefined}
        citationReturn={citationReturn}
        action={(
          <button className="stock-primary-button" type="button" aria-controls={briefTarget} onClick={openBrief} disabled={switching || brief.refreshing || brief.state.kind === 'loading'}>
            {brief.state.kind === 'loading' ? '正在生成…' : brief.state.kind === 'ready' ? '重新生成解读' : brief.state.kind === 'stale' ? '查看解读状态' : '生成解读'}
          </button>
        )}
      />
      <div className="stock-grid">
        <StockDaily
          bars={rangeBars}
          chartBars={bars}
          liveQuote={liveQuote}
          indicators={indicatorsByDate}
          instrument={instrument}
          marketMeta={marketMeta}
          quoteCurrency={quoteCurrency}
          view={view}
          selectedBar={selectedBar}
          reading={reading}
          citationReturn={citationReturn}
          onSelectRange={selectRange}
          onSelectDate={selectDate}
          onHover={setHoverDate}
        />
        <div className="stock-sidebar">
          <div className="stock-tabs" role="tablist" aria-label="研究面板" onKeyDown={navigateTabs}>
            {researchTabs.map((tab) => (
              <button key={tab.name} id={tab.id} type="button" role="tab" aria-controls={tab.target} aria-selected={panel === tab.name}
                tabIndex={panel === tab.name ? 0 : -1} onClick={() => selectPanel(tab.name)}>{tab.label}</button>
            ))}
          </div>
          <div id={researchTabs[0].target} role="tabpanel" aria-labelledby={researchTabs[0].id} hidden={panel !== 'news'} tabIndex={0}>
            <StockNewsPanel instrument={instrument} news={news} newsMeta={newsMeta} />
          </div>
          <div id={briefTarget} ref={briefPanel} role="tabpanel" aria-labelledby={researchTabs[1].id} hidden={panel !== 'brief'} tabIndex={0}>
            <StockBrief overview={overview} state={brief.state} switching={switching} refreshing={brief.refreshing} refreshed={refreshed}
              onGenerate={openBrief} onRefresh={() => void refreshBrief()} onSelectEvidence={selectEvidence} />
          </div>
        </div>
      </div>
    </>
  );
}

function InstrumentResearch({ overview, latestQuote }: InstrumentDetail) {
  const [panel, setPanel] = useState<ResearchPanel>('news');
  // 数据刷新会重新挂载 StockOverview，刷新反馈跟随当前标的。
  const [refreshed, setRefreshed] = useState(false);
  return (
    <StockOverview key={overview.snapshotId} overview={overview} latestQuote={latestQuote} panel={panel} onSelectPanel={setPanel}
      refreshed={refreshed} setRefreshed={setRefreshed} />
  );
}

export function StockDetailPage() {
  const detail = useLoaderData<InstrumentDetail>();
  return <InstrumentResearch key={detail.overview.instrument.id} {...detail} />;
}
