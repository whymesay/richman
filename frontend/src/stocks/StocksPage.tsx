import { companyPath, supportsCompany } from '../research/company/contract';
import { useEffect, useLayoutEffect, useMemo, useRef, useState } from 'react';
import type { ReactNode } from 'react';
import { ArrowDown, ArrowLeft, ArrowUpRight, Sparkles } from 'lucide-react';
import {
  Link, Navigate, Outlet, isRouteErrorResponse, useLoaderData, useMatches, useNavigate, useNavigation, useOutletContext,
  useRevalidator, useRouteError,
} from 'react-router';
import { UtcTime } from '../shared/display';
import { PageHeading } from '../shared/page-heading';
import { RetryButton, StatePanel } from '../shared/states';
import { TabList } from '../shared/tabs';
import type { LiveStatus } from '../shared/useLiveFeed';
import { newerQuote } from './latestQuote';
import { instrumentLivePath } from './api';
import type { InstrumentDetail, loadInstruments } from './api';
import { barsInRange } from './chartRange';
import type { ChartRange, DailyView } from './chartRange';
import { cryptoPath, stockPath } from './contract';
import type { Evidence, Instrument, LatestQuote, Overview } from './contract';
import { InstrumentPicker } from './InstrumentPicker';
import { StockShortcuts } from './StockShortcuts';
import { StockBrief, useStockBrief } from './StockBrief';
import { StockDaily, StockQuote } from './StockDaily';
import { useAutoRefresh } from '../shared/useAutoRefresh';
import { useInstrumentQuote } from './useInstrumentQuote';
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
  useAutoRefresh(5 * 60_000, !activeInstrument);
  const crypto = matches.some(({ pathname }) => pathname === cryptoPath);
  const navigation = useNavigation();
  const navigate = useNavigate();
  const pickerInstruments = crypto ? instruments.filter(({ assetClass }) => assetClass === 'crypto') : instruments;
  const selected = pickerInstruments.find(({ id }) => stockPath(id) === navigation.location?.pathname)
    ?? pickerInstruments.find(({ id }) => id === activeInstrument);

  return (
    <>
      <PageHeading title={crypto ? '加密货币' : '行情研究'}>
        {selected && selected.id === activeInstrument && <StockShortcuts key={selected.id} instrument={selected} />}
        {pickerInstruments.length > 0 && (
          <InstrumentPicker instruments={pickerInstruments} discovery={!crypto} selected={selected} onSelect={({ id }) => void navigate(stockPath(id))} />
        )}
      </PageHeading>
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
    : <StatePanel title="暂无可选标的" layout="panel" />;
}

export function StockRouteError({ detail = false }: { detail?: boolean }) {
  const error = useRouteError();
  const revalidator = useRevalidator();
  const missing = detail && isRouteErrorResponse(error) && error.status === 404;
  return <StatePanel kind={missing ? 'missing' : 'error'} layout={detail ? 'panel' : 'page'}
    title={missing ? '找不到该标的' : detail ? '无法加载概览' : '无法加载标的列表'}
    description={missing ? '请从列表中选择其他标的。' : '请确认本地后端已启动，再重试。'}
    actions={!missing && <RetryButton onRetry={() => void revalidator.revalidate()} pending={revalidator.state !== 'idle'} />} />;
}

function StockNewsPanel({ instrument, news, newsMeta, retryAction }: Pick<Overview, 'instrument' | 'news' | 'newsMeta'> & { retryAction: ReactNode }) {
  const isCrypto = instrument.assetClass === 'crypto';
  const hasNoNewsFeed = isCrypto && news.length === 0 && newsMeta.status === 'empty' && !newsMeta.fetchedAt;
  const unavailable = newsMeta.status === 'unavailable';

  return (
    <section className="stock-news" aria-labelledby="stock-news-title">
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
                  {href ? <a className="text-link" href={href} target="_blank" rel="noreferrer">{article.title} <ArrowUpRight size={14} aria-hidden="true" /></a> : article.title}
                </h3>
                <p className="stock-news-byline">{article.publisher} · <UtcTime value={article.publishedAt} /></p>
                {article.providerSentiment && <p className="stock-news-sentiment" data-sentiment={article.providerSentiment}>来源情绪 {sentiments[article.providerSentiment]}</p>}
              </li>
            );
          })}
        </ul>
      ) : <StatePanel layout="compact" kind={unavailable ? 'error' : 'empty'}
        title={hasNoNewsFeed ? '该交易对暂未接入新闻' : unavailable ? '新闻暂不可用' : '近 7 天暂无新闻'}
        actions={unavailable ? retryAction : undefined} />}
    </section>
  );
}

function focusAndScroll(target: HTMLElement | null, block: ScrollLogicalPosition) {
  if (!target?.isConnected || target.hidden) return;
  target.focus({ preventScroll: true });
  target.scrollIntoView({ block });
}

function StockOverview({ overview, quote, liveStatus, panel, onSelectPanel, refreshed, setRefreshed }: {
  overview: Overview;
  quote: LatestQuote | null;
  liveStatus: LiveStatus | null;
  panel: ResearchPanel;
  onSelectPanel: (panel: ResearchPanel) => void;
  refreshed: boolean;
  setRefreshed: (refreshed: boolean) => void;
}) {
  const switching = useNavigation().state !== 'idle';
  const revalidator = useRevalidator();
  const { instrument, bars, indicators, marketMeta, news, newsMeta } = overview;
  const quoteCurrency = instrument.quote ?? instrument.currency;
  const [view, setView] = useState<DailyView>({ range: '3m' });
  const [hoverDate, setHoverDate] = useState<string | null>(null);
  const [citation, setCitation] = useState<{ targetId: string; source: HTMLButtonElement } | null>(null);
  const returnFocus = useRef<HTMLButtonElement | null>(null);
  const researchPanel = useRef<HTMLElement>(null);
  const briefPanel = useRef<HTMLDivElement>(null);
  const brief = useStockBrief(overview, switching);
  const retryAction = <RetryButton onRetry={() => void revalidator.revalidate()} pending={revalidator.state !== 'idle'} disabled={switching} />;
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

  const citationReturn = citation && panel === 'brief' && !switching && brief.state.kind === 'ready' ? {
    targetId: citation.targetId,
    button: (
      <button className="stock-citation stock-citation-return" type="button" onClick={returnToCitation}>
        <ArrowLeft size={15} aria-hidden="true" /> 返回引用
      </button>
    ),
  } : null;

  return (
    <div className="stock-overview">
      <StockQuote
        instrument={instrument}
        marketMeta={marketMeta}
        quoteCurrency={quoteCurrency}
        quote={quote}
        liveStatus={liveStatus}
        reading={reading}
        previewing={reading?.sessionDate !== selectedBar?.sessionDate}
        values={reading ? indicatorsByDate.get(reading.sessionDate) : undefined}
        citationReturn={citationReturn}
        action={(
          <div className="stock-quote-actions">
            {instrument.assetClass !== 'crypto' && supportsCompany(instrument.id) &&
              <Link className="secondary-button" to={companyPath(instrument.id)}>公司研究</Link>}
            <button className="stock-primary-button" type="button" aria-controls={briefTarget} onClick={openBrief}
              aria-busy={brief.state.kind === 'loading'} disabled={switching || brief.refreshing || brief.state.kind === 'loading'}>
              {brief.state.kind !== 'loading' && <Sparkles size={16} aria-hidden="true" />}
              {brief.state.kind === 'loading' ? '正在生成…' : brief.state.kind === 'ready' ? '重新生成解读' : brief.state.kind === 'stale' ? '查看解读状态' : '生成解读'}
            </button>
            <button className="secondary-button stock-research-jump" type="button" aria-controls="stock-research-panel"
              onClick={() => focusAndScroll(researchPanel.current, 'start')}>
              研究面板 <ArrowDown size={15} aria-hidden="true" />
            </button>
          </div>
        )}
      />
      <div className="stock-grid">
        <StockDaily
          bars={rangeBars}
          chartBars={bars}
          quote={quote}
          indicators={indicatorsByDate}
          instrument={instrument}
          marketMeta={marketMeta}
          quoteCurrency={quoteCurrency}
          view={view}
          selectedBar={selectedBar}
          reading={reading}
          citationReturn={citationReturn}
          retryAction={retryAction}
          onSelectRange={selectRange}
          onSelectDate={selectDate}
          onHover={setHoverDate}
        />
        <aside className="stock-sidebar" id="stock-research-panel" ref={researchPanel} tabIndex={-1} aria-labelledby="stock-research-title">
          <h2 id="stock-research-title" className="sr-only">研究面板</h2>
          <TabList label="研究面板" tabs={researchTabs} selected={panel} onSelect={selectPanel} />
          <div id={researchTabs[0].target} role="tabpanel" aria-labelledby={researchTabs[0].id} hidden={panel !== 'news'} tabIndex={0}>
            <StockNewsPanel instrument={instrument} news={news} newsMeta={newsMeta} retryAction={retryAction} />
          </div>
          <div id={briefTarget} ref={briefPanel} role="tabpanel" aria-labelledby={researchTabs[1].id} hidden={panel !== 'brief'} tabIndex={0}>
            <StockBrief overview={overview} state={brief.state} switching={switching} refreshing={brief.refreshing} refreshed={refreshed}
              onGenerate={openBrief} onRefresh={() => void refreshBrief()} onSelectEvidence={selectEvidence} />
          </div>
        </aside>
      </div>
    </div>
  );
}

function InstrumentResearch({ overview, latestQuote }: InstrumentDetail) {
  // Quotes belong to the instrument and can outlive a refresh of its daily snapshot.
  const path = overview.marketMeta.source === 'demo' ? null : instrumentLivePath(overview.instrument.id);
  const [initialQuote, setInitialQuote] = useState<LatestQuote | null>(null);
  useEffect(() => {
    if (!latestQuote) return;
    let active = true;
    void latestQuote.then((result) => {
      if (active) setInitialQuote((previous) => newerQuote(previous, result));
    });
    return () => { active = false; };
  }, [latestQuote]);
  const { data: quote, status } = useInstrumentQuote({ instrumentId: overview.instrument.id, path, initial: initialQuote });
  const [panel, setPanel] = useState<ResearchPanel>('news');
  // 数据刷新会重新挂载 StockOverview，刷新反馈跟随当前标的。
  const [refreshed, setRefreshed] = useState(false);
  return (
    <StockOverview key={overview.snapshotId} overview={overview} quote={quote} liveStatus={path ? status : null}
      panel={panel} onSelectPanel={setPanel}
      refreshed={refreshed} setRefreshed={setRefreshed} />
  );
}

export function StockDetailPage() {
  const detail = useLoaderData<InstrumentDetail>();
  const { instrument, marketMeta } = detail.overview;
  useAutoRefresh(60_000, marketMeta.source !== 'demo');
  return <InstrumentResearch key={`${instrument.id}:${marketMeta.source === 'demo'}`} {...detail} />;
}
