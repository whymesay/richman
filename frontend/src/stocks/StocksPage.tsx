import { QuoteDisplayNotice, useQuoteDisplay } from '../shared/QuoteDisplay';
import { companyPath, supportsCompany } from '../research/company/contract';
import { useEffect, useLayoutEffect, useMemo, useRef, useState } from 'react';
import { ArrowDown, ArrowLeft, ChartNoAxesCombined, Sparkles } from 'lucide-react';
import {
  Link, Outlet, useLoaderData, useLocation, useMatches, useNavigate, useNavigation,
  useRevalidator, useSearchParams,
} from 'react-router';
import { useMarketSession } from '../shared/SessionClock';
import { PageHeading } from '../shared/page-heading';
import { RetryButton } from '../shared/states';
import { TabList } from '../shared/tabs';
import { quoteAfter } from './latestQuote';
import type { InstrumentDetail, loadInstruments } from './api';
import { barsInRange } from './chartRange';
import type { ChartRange, DailyView } from './chartRange';
import { chartParam, cryptoPath, stockPath, stocksPath } from './contract';
import type { Evidence } from './contract';
import { comparePair, comparisonUrl, directoryUrl } from './boardNavigation';
import { InstrumentPicker } from './InstrumentPicker';
import { StockShortcuts } from './StockShortcuts';
import { StockBrief, useStockBrief } from './StockBrief';
import { StockDaily, StockQuote } from './StockDaily';
import { RefreshNotice, usePageRefresh } from '../shared/pageRefresh';
import { readInstruments, readStockDetail } from './api';
import { useInstrumentQuote } from './useInstrumentQuote';
import { StockNewsPanel } from './StockNewsPanel';
import { barTarget, briefTarget, indicatorTarget } from './display';
import './stocks.css';

const researchTabs = [
  { name: 'news', label: '新闻', id: 'stock-news-tab', target: 'stock-news-panel' },
  { name: 'brief', label: 'Agent 解读', id: 'stock-brief-tab', target: briefTarget },
] as const;
type ResearchPanel = typeof researchTabs[number]['name'];

export function StockLayout() {
  const initial = useLoaderData<typeof loadInstruments>();
  const matches = useMatches();
  const activeInstrument = matches.at(-1)?.params.instrumentId;
  const catalog = usePageRefresh(initial, (_, signal) => readInstruments(signal), activeInstrument ? 0 : 5 * 60_000);
  const instruments = catalog.data;
  const crypto = matches.some(({ pathname }) => pathname === cryptoPath);
  const navigation = useNavigation();
  const navigate = useNavigate();
  const [query] = useSearchParams();
  const { state, search } = useLocation();
  const directory = crypto ? cryptoPath : stocksPath;
  const filters = !activeInstrument ? search : state?.directory === directory && typeof state.filters === 'string' ? state.filters : '';
  const post = useMarketSession()?.extended === 'afterhours' && query.get('period') === 'post' && !crypto;
  const comparing = !activeInstrument && query.has('compare');
  const pair = !activeInstrument && !comparing && comparePair(instruments, crypto, undefined, query);
  const backLabel = crypto ? '返回加密货币行情' : '返回美股行情';
  const pickerInstruments = crypto ? instruments.filter(({ assetClass }) => assetClass === 'crypto') : instruments;
  const selected = pickerInstruments.find(({ id }) => stockPath(id) === navigation.location?.pathname)
    ?? pickerInstruments.find(({ id }) => id === activeInstrument);

  return (
    <>
      <PageHeading title={comparing ? crypto ? '加密货币对比' : '美股对比' : crypto ? '加密货币' : activeInstrument ? '行情研究' : '美股行情'}
        leading={activeInstrument && <Link to={{ pathname: directory, search: filters }} className="icon-control stock-page-back"
          aria-label={backLabel} title={backLabel} onClick={event => {
            if (!state?.fromDirectory || state.directory !== directory || event.button !== 0 ||
                event.shiftKey || event.metaKey || event.ctrlKey || event.altKey) return;
            event.preventDefault();
            void navigate(-1);
          }}><ArrowLeft size={18} aria-hidden="true" /></Link>}>
        {selected && selected.id === activeInstrument && <StockShortcuts key={selected.id} instrument={selected} />}
        {comparing && <Link className="secondary-button stock-list-return" to={directoryUrl(directory, query)}>
          <ArrowLeft size={16} aria-hidden />{query.get('view') === 'heat' ? '返回热力图' : '返回列表'}
        </Link>}
        {pair && <Link to={comparisonUrl(pair, post ? 'afterhours' : undefined, query)}
          className="secondary-button stock-compare" aria-label="对比走势" title="对比走势">
          <ChartNoAxesCombined size={16} aria-hidden /><span>对比走势</span></Link>}
        {!comparing && pickerInstruments.length > 0 && (
          <InstrumentPicker instruments={pickerInstruments} discovery={!crypto} selected={selected}
            onSelect={({ id }) => void navigate(stockPath(id, chartParam(query)), {
              state: { directory, filters, fromDirectory: !activeInstrument },
            })} />
        )}
      </PageHeading>
      <RefreshNotice subject="标的目录" refresh={catalog} />
      <Outlet context={instruments} />
    </>
  );
}

function focusAndScroll(target: HTMLElement | null, block: ScrollLogicalPosition) {
  if (!target?.isConnected || target.hidden) return;
  target.focus({ preventScroll: true });
  target.scrollIntoView({ block });
}

function InstrumentResearch({ overview }: InstrumentDetail) {
  const display = useQuoteDisplay();
  const live = overview.marketMeta.source !== 'demo';
  const [visible, setVisible] = useState(() => !document.hidden);
  useEffect(() => {
    const update = () => setVisible(!document.hidden);
    document.addEventListener('visibilitychange', update);
    return () => document.removeEventListener('visibilitychange', update);
  }, []);
  const session = useMarketSession();
  const equity = overview.instrument.assetClass !== 'crypto';
  const lastClose = equity && session && !session.isOpen ? session.lastClose : undefined;
  const extended = equity ? session?.extended ?? undefined : undefined;
  const settled = !extended && lastClose && overview.bars.at(-1)?.sessionDate === lastClose.slice(0, 10);
  const enabled = live && display && visible && (!equity || !!session) && !settled;
  const { data, status, polled, delayed, retry } = useInstrumentQuote({ instrumentId: overview.instrument.id, enabled, lastClose, extended, reset: !display });
  const quote = enabled ? quoteAfter(data, overview.marketMeta.through, overview.bars.at(-1)?.sessionDate) : null;
  const [panel, setPanel] = useState<ResearchPanel>('news');
  const [refreshed, setRefreshed] = useState(false);
  const switching = useNavigation().state !== 'idle';
  const revalidator = useRevalidator();
  const { instrument, bars, indicators, marketMeta } = overview;
  const quoteCurrency = instrument.quote ?? instrument.currency;
  const [view, setView] = useState<DailyView>({ range: '3m' });
  const [hoverDate, setHoverDate] = useState<string | null>(null);
  const [selection, setCitation] = useState<{ snapshotId: string; targetId: string; source: HTMLButtonElement } | null>(null);
  const citation = selection?.snapshotId === overview.snapshotId ? selection : null;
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
    const date = barsInRange(bars, range).some(({ sessionDate }) => sessionDate === view.date) ? view.date : undefined;
    setView({ range, date });
  }

  function selectDate(date: string) {
    setHoverDate(null);
    setView({ range: rangeBars.some(({ sessionDate }) => sessionDate === date) ? view.range : 'all',
      date: date === bars.at(-1)?.sessionDate ? undefined : date });
  }

  function selectEvidence(evidence: Exclude<Evidence, { kind: 'news' }>, source: HTMLButtonElement) {
    const date = evidence.sessionDate;
    setHoverDate(null);
    setView({ range: rangeBars.some(({ sessionDate }) => sessionDate === date) ? view.range : 'all', date });
    setCitation({ snapshotId: overview.snapshotId, targetId: evidence.kind === 'bar' ? barTarget : indicatorTarget(evidence.metric), source });
  }

  function returnToCitation() {
    if (!citation) return;
    returnFocus.current = citation.source;
    setCitation(null);
  }

  function selectPanel(next: ResearchPanel) {
    if (next === 'news') setCitation(null);
    setPanel(next);
  }

  function openBrief() {
    setCitation(null);
    setRefreshed(false);
    setPanel('brief');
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
      {live && !display && <QuoteDisplayNotice />}
      <StockQuote
        instrument={instrument}
        marketMeta={marketMeta}
        quoteCurrency={quoteCurrency}
        quote={quote}
        delayed={!!quote && delayed}
        liveStatus={enabled ? status : null}
        retry={enabled && (!quote || delayed || (extended && !quote.session)) ? retry : undefined}
        polled={polled}
        bars={bars}
        closeMove={indicatorsByDate.get(bars.at(-1)?.sessionDate ?? '')?.dayChangePct ?? null}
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
          quote={delayed ? null : quote}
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
            <StockNewsPanel active={panel === 'news'} overview={overview} retryAction={retryAction} />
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

export function StockDetailPage() {
  const initial = useLoaderData<InstrumentDetail>();
  const refresh = usePageRefresh(initial, async (current, signal) => {
    const next = await readStockDetail(current.overview.instrument.id, signal);
    const before = current.overview.bars.at(-1);
    const after = next.overview.bars.at(-1);
    if (before && (!after || after.sessionDate < before.sessionDate)) throw new Error('old_daily_series');
    return next;
  }, initial.overview.marketMeta.source === 'demo' ? 0 : 60_000);
  const { instrument, marketMeta } = refresh.data.overview;
  return <>
    <RefreshNotice subject="日线与新闻" refresh={refresh} />
    <InstrumentResearch key={`${instrument.id}:${marketMeta.source === 'demo'}`} {...refresh.data} />
  </>;
}
