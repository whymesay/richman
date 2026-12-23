import { useQuoteDisplay } from '../shared/QuoteDisplay';
import { formatPrice } from '../shared/price';
import { useCallback, useEffect, useId, useMemo, useRef, useState } from 'react';
import type { ReactNode } from 'react';
import { ArrowDown, ArrowDownRight, ArrowUp, ArrowUpRight, CalendarDays, ChartNoAxesCombined, ChevronDown, Sparkles } from 'lucide-react';
import { Link, useLoaderData, useLocation, useNavigation, useOutletContext, useSearchParams } from 'react-router';
import { TrendLine } from '../shared/TrendLine';
import { AssetIcon, instrumentNames } from '../shared/AssetIcon';
import { BrandIcon } from '../shared/brand-icon';
import type { BrandIconName } from '../shared/brand-icon';
import { FixtureBadge, UtcTime } from '../shared/display';
import { PageHeading } from '../shared/page-heading';
import { StatePanel } from '../shared/states';
import { useMarketSession } from '../shared/SessionClock';
import { TableFrame } from '../shared/surfaces';
import { stockPath } from '../stocks/contract';
import type { loadEvidence, loadHistory, loadOverview, loadRadar, loadReport, ReportScope } from './api';
import { readOverview, readResearchStatus, writeResearch } from './api';
import { useWatchMarket } from './boards/useWatchMarket';
import type { MarketMark } from './boards/useWatchMarket';
import { comparisonPath } from './comparison';
import type { Mark, Period, Report, ScreenerRow } from './contract';
import type { Companion } from './DashboardPrefs';
import { DashboardPrefs, companionFor, savedCompanion, savedFavorites, visibleFavorites } from './DashboardPrefs';
import { savedPriority, viewPriority, views } from './dashboardViews';
import type { Priority } from './dashboardViews';
import { PersonalHeader } from './DashboardActions';
import { DashboardQuote, DashboardQuotes, isDailyMarket, regularMark, useDashboardQuotes } from './DashboardQuote';
import { CashflowGlance, CurrencyPanel, HomeFinance } from './FinancePanels';
import { MarketTrend, useMarketPeriod, useReportTrends } from './MarketTrend';
import { MarketSparkline } from './MarketSparkline';
import type { Phase } from '../stocks/sessionSeries';
import { PeriodFocus } from './PeriodFocus';
import { QuoteConnections } from './QuoteConnections';
import { markDestination, radarPath } from './marketLinks';
import { SignalExplorer, SignalList } from './SignalList';
import { RadarBrief } from './signals/RadarInbox';
import type { Inbox } from './signals/contract';
import { reportPath, reportTasksPath } from './researchActions';
import {
  ArchiveForm, ArchivePager, CalendarList, Claims, DataTable, EventList, EvidenceLinks, EvidenceRow, Feedback, MethodLabel,
  NewResearchNotice, Panel, SourcesTable, ThesisReviewDetails, archiveClearPath, formatNumber, labelSymbol,
  modelDiagnosticLabel, periodLabel, signed, sourceLabel, useResearchAction,
} from './ui';
import { RefreshNotice, usePageRefresh } from '../shared/pageRefresh';
import './dashboard.css';

const categoryLabels: Record<Mark['category'], string> = {
  equity: '股票', crypto: '加密', probability: '概率', macro: '宏观', derivative: '衍生',
};

const categoryIcons: Record<Mark['category'], BrandIconName> = {
  equity: 'stocks', crypto: 'crypto', probability: 'polymarket', macro: 'macro', derivative: 'derivative',
};

function MarketCategoryIcon({ category }: { category: Mark['category'] }) {
  return <span className="dash-tile-symbol" aria-hidden="true">
    <BrandIcon name={categoryIcons[category]} />
  </span>;
}

function MarkFreshness({ mark, compact }: { mark: MarketMark; compact?: boolean }) {
  const status = mark.currentStatus ?? mark.status;
  return (
    <span className="research-tile-name">
      <span className={`dash-dot is-${status}`} aria-hidden="true" />
      <span><span className={compact ? 'sr-only' : undefined}>{mark.currentStatus ? '当前' : '报告'} · </span>{sourceLabel[status] ?? status}</span>
    </span>
  );
}

function MarkTime({ mark }: { mark: MarketMark }) {
  return mark.asOf ? <UtcTime value={mark.asOf} /> : mark.date ?? '—';
}

function displayValue(mark: MarketMark, price: number | null) {
  return mark.category === 'equity' || mark.category === 'crypto' ? formatPrice(price) : formatNumber(price);
}

function marketValue(mark: MarketMark, report: Report | undefined, quotes: ReturnType<typeof useDashboardQuotes>) {
  const reading = quotes.get(mark.id);
  if (reading) return { reading, price: reading.price, move: reading.move, unit: 'percent' as const };
  const probability = mark.category === 'probability';
  const move = probability ? report?.changes.find(item => item.id === mark.id)?.delta ?? null : mark.move;
  return { reading, price: mark.value, move, unit: probability ? 'pp' as const : mark.moveUnit };
}

function Tile({ mark, report, row, selected, showChart, phase }: {
  phase?: Phase;
  mark: MarketMark; report?: Report; row?: ScreenerRow; selected: boolean; showChart: (id: string) => void;
}) {
  const { price, move, unit, reading } = marketValue(mark, report, useDashboardQuotes());
  const contextId = useId();
  const probability = mark.category === 'probability';
  const direction = move ? move < 0 ? 'down' : 'up' : undefined;
  const changeLabel = reading ? '日涨跌' : probability ? '较上次' : report?.period === 'weekly' ? '周涨跌'
    : mark.id.endsWith(':intraday') ? '盘中' : row ? '收盘涨跌' : '本期变动';
  const to = markDestination(mark);
  const status = mark.currentStatus ?? mark.status;
  const currency = mark.unit === 'USD';
  const history = row && row.closeHistory.length > 1 ? row.closeHistory : undefined;
  const subtitle = instrumentNames[mark.name] ?? categoryLabels[mark.category];
  const identity = <>
    <AssetIcon symbol={probability ? 'probability' : mark.name} size={30} />
    <span className="tile-identity-copy">
      <strong>{mark.name}</strong>
      {!probability && <small>{subtitle}</small>}
    </span>
  </>;
  return <li className="research-tile" data-category={mark.category}>
    <div className="research-tile-top">
      {to ? <Link className="dash-tile-identity dash-tile-link" to={to} aria-label={mark.name}
        aria-describedby={contextId} title={mark.name}>{identity}</Link> : <div className="dash-tile-identity">{identity}</div>}
      {report && mark.evidenceId ? <EvidenceLinks ids={[mark.evidenceId]} evidence={report.evidence} reportId={report.id} iconOnly />
        : <Link to="/watchlist" className="tile-watch-link" title="来自自选看板">自选</Link>}
    </div>
    <div className="research-tile-value" data-quotes={reading ? true : undefined}>
      <div className="research-tile-price">
        <strong>{currency && price != null && '$'}{displayValue(mark, price)}{mark.unit === '%' && '%'}</strong>
        {!currency && mark.unit !== '%' && <small>{mark.unit}</small>}
      </div>
      <div className="tile-movement">
        {move !== null && <span className="research-delta delta-badge" data-direction={direction} title={changeLabel}>
          {reading?.session === 'afterhours' ? <span>日</span> :
            direction === 'up' ? <ArrowUpRight size={14} aria-hidden="true" /> :
              direction === 'down' && <ArrowDownRight size={14} aria-hidden="true" />}
          {signed(move, unit)}
        </span>}
        {reading ? <DashboardQuote reading={reading} /> : status !== 'fresh' && mark.source !== 'demo'
          ? <span className="tile-delay">{sourceLabel[status] ?? status}</span>
          : <span>{move !== null ? changeLabel : mark.date ?? '暂无变动'}</span>}
      </div>
      {(history || reading) && <MarketSparkline id={mark.id} name={mark.name} history={history}
        selected={selected} showChart={showChart}
        phase={reading && phase ? mark.category === 'crypto' ? 'utc' : phase : undefined} />}
      {probability && <div className="tile-probability" aria-hidden="true">
        <div className="dash-prob-meter"><span style={{ width: `${Math.max(0, Math.min(mark.value, 100))}%` }} /></div>
      </div>}
    </div>
    <span className="sr-only" id={contextId}>
      {subtitle}，{displayValue(mark, price)} {mark.unit}，
      {move !== null && <>{changeLabel} {signed(move, unit)}，</>}
      {reading ? <>{reading.label}，{reading.provider ? <><UtcTime value={reading.time} seconds />，{reading.provider}</> : reading.price == null ? '暂无报价' : `${reading.time ?? '归档'} 收盘`}</> :
        <><MarkTime mark={mark} />，{sourceLabel[mark.source] ?? mark.source}，<MarkFreshness mark={mark} compact /></>}
    </span>
  </li>;
}

function MarketHighlights({ report, period, marks, selection }: {
  report?: Report; period: Period; marks: MarketMark[]; selection: string[];
}) {
  const timing = useMarketPeriod(period);
  const { instrument: picked, select } = timing;
  const chart = useRef<HTMLElement>(null);
  const highlights = visibleFavorites(marks, selection);
  const hasDaily = marks.some(isDailyMarket);
  const reportSeries = report?.marks.some(isDailyMarket) ? report.id : null;
  const trends = useReportTrends(reportSeries);
  const rows = useMemo(() => {
    const extra = marks.flatMap(mark => 'watch' in mark && mark.watch.closeHistory.length > 1 ? [mark.watch] : []);
    if (!reportSeries) return extra;
    if (!trends.rows) return extra.length ? extra : undefined;
    const evidence = new Map(marks.map(mark => [mark.id, mark.evidenceId]));
    return [...trends.rows.filter(row => row.evidenceId && row.evidenceId === evidence.get(row.instrumentId)), ...extra];
  }, [marks, reportSeries, trends.rows]);
  const series = new Map(rows?.map(row => [row.instrumentId, row]));
  function rowFor(mark: MarketMark) {
    return series.get(mark.id);
  }
  const canSelect = (mark: MarketMark) => series.has(mark.id) || (isDailyMarket(mark) && mark.source !== 'demo');
  const instrument = (picked && (series.has(picked) || marks.some(mark => mark.id === picked && canSelect(mark)))
    ? picked : highlights.find(canSelect)?.id)
    ?? rows?.[0]?.instrumentId;
  const showChart = useCallback((id: string) => {
    select(id);
    chart.current?.scrollIntoView({ block: 'nearest' });
  }, [select]);
  return <>
    <ul className="research-tiles" aria-label="主要市场观察">
      {highlights.map(mark => <Tile key={mark.id} mark={mark} report={report} row={rowFor(mark)}
        phase={timing.sessionView ? timing.phase : undefined} selected={mark.id === instrument} showChart={showChart} />)}
    </ul>
    {hasDaily && <div className="dash-hero">
      <MarketTrend {...trends} rows={rows} reportId={report?.id ?? null} marks={marks} chart={chart}
        instrument={instrument} timing={timing} />
      <MarketMoves marks={marks} report={report} rowFor={rowFor} />
    </div>}
  </>;
}

function MarketMatrix({ report, marks }: { report: Report; marks: MarketMark[] }) {
  const quotes = useDashboardQuotes();
  const { state } = useLocation();
  const [query, setQuery] = useSearchParams();
  const requested = query.get('asset');
  const categories = [...new Set(marks.map((mark) => mark.category))];
  const filter = categories.find((category) => category === requested);
  const rows = filter ? marks.filter((mark) => mark.category === filter) : marks;
  function setFilter(category?: Mark['category']) {
    if ((category ?? null) === requested) return;
    const next = new URLSearchParams(query);
    if (category) next.set('asset', category);
    else next.delete('asset');
    setQuery(next, { preventScrollReset: true, state });
  }
  const action = categories.length > 1 ? (
    <div className="segmented-control dash-filter-pills" role="group" aria-label="资产类别筛选">
      <button className="segmented-option" type="button" aria-pressed={!filter} onClick={() => setFilter()}>全部 <span>{marks.length}</span></button>
      {categories.map((cat) => (
        <button className="segmented-option" key={cat} type="button" aria-pressed={filter === cat} onClick={() => setFilter(cat)}>
          {categoryLabels[cat]} <span>{marks.filter((mark) => mark.category === cat).length}</span>
        </button>
      ))}
    </div>
  ) : undefined;

  return (
    <Panel title="市场观测矩阵" action={action}>
      {rows.length > 0 ? (
        <TableFrame label="市场观测矩阵">
          <table className="ui-table dash-matrix" data-sticky="first">
            <thead>
              <tr>
                <th scope="col">标的 / 指标</th>
                <th scope="col" className="table-number">{quotes.size ? '行情 / 读数' : '报告读数'}</th>
                <th scope="col" className="table-number">{quotes.size ? '变动' : '本期变动'}</th>
                <th scope="col">状态</th>
                <th scope="col">来源 / 报告证据</th>
              </tr>
            </thead>
            <tbody key={filter ?? 'all'}>
              {rows.map((mark) => {
                const { price, move, unit, reading } = marketValue(mark, report, quotes);
                const dir = move && move < 0 ? 'down' : move && move > 0 ? 'up' : undefined;
                const status = mark.currentStatus ?? mark.status;
                const to = markDestination(mark);
                return (
                  <tr key={mark.id}>
                    <th scope="row">
                      <div className="dash-asset-cell">
                        {mark.category === 'equity' || mark.category === 'crypto'
                          ? <AssetIcon symbol={mark.name} size={26} /> : <MarketCategoryIcon category={mark.category} />}
                        <div className="dash-tile-identity-text">
                          {to ? <Link className="dash-asset-link" to={to}>{mark.name}</Link> : <span>{mark.name}</span>}
                          <span className="dash-tile-category">{mark.id.endsWith(':intraday') ? '报告留档 · 分钟线' : categoryLabels[mark.category]}</span>
                        </div>
                      </div>
                    </th>
                    <td className="table-number">
                      <strong>{displayValue(mark, price)}</strong> <span className="research-muted">{mark.unit}</span>
                    </td>
                    <td className="table-number"><span className="research-delta" data-direction={dir} title={reading ? '日涨跌' : undefined}>{signed(move, unit)}</span></td>
                    <td>
                      {reading ? <DashboardQuote reading={reading} /> : <span className="research-tile-name">
                        <span className={`dash-dot is-${status}`} aria-hidden="true" />
                        <span className="research-muted">{sourceLabel[status] ?? status} · <MarkTime mark={mark} /></span>
                      </span>}
                    </td>
                    <td>
                      <span className="research-muted">{reading?.provider ?? reading?.closeSource ?? sourceLabel[mark.source] ?? mark.source}</span>
                      {mark.evidenceId ? <EvidenceLinks ids={[mark.evidenceId]} evidence={report.evidence} reportId={report.id} /> :
                        <Link to="/watchlist" className="text-link">自选行情</Link>}
                    </td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        </TableFrame>
      ) : <StatePanel layout="compact" title="暂无市场观测数据" />}
    </Panel>
  );
}

function MarketMoves({ marks, report, rowFor }: {
  marks: MarketMark[]; report?: Report; rowFor: (mark: MarketMark) => ScreenerRow | undefined;
}) {
  const headingId = useId();
  const [ascending, setAscending] = useState(false);
  const [expanded, setExpanded] = useState(false);
  const [query, setQuery] = useSearchParams();
  const session = useMarketSession();
  const quotes = useDashboardQuotes();
  const all = marks.filter(isDailyMarket).flatMap(mark => {
    const { price, move, reading, unit } = marketValue(mark, report, quotes);
    if (unit !== 'percent' || (!reading && (move === null || quotes.size))) return [];
    return [{ mark, price, move, reading }];
  });
  if (!all.length) return null;
  const hasStocks = all.some(({ mark }) => mark.category === 'equity');
  const split = hasStocks && all.some(({ mark }) => mark.category === 'crypto');
  const canCompare = hasStocks && session?.extended === 'afterhours' && quotes.size > 0;
  const scopes = [{ id: 'all', label: split ? '全部资产' : '日涨跌' }];
  if (split) scopes.push({ id: 'equity', label: '美股' }, { id: 'crypto', label: '加密资产' });
  if (canCompare) scopes.push({ id: 'afterhours', label: '盘后变动' });
  const scope = scopes.find(item => item.id === query.get('moves'))?.id ?? 'all';
  const post = scope === 'afterhours';
  const moves = post ? all.filter(({ mark }) => mark.category === 'equity').map(item => {
    const quote = item.reading?.session === 'afterhours' && item.reading.state === 'live' ? item.reading : undefined;
    return { ...item, price: quote?.price ?? null, move: quote?.afterHours?.pct ?? null };
  }) : all.filter(({ mark }) => scope === 'all' || mark.category === scope);
  // Missing changes stay below ranked instruments, in either sort direction.
  const magnitude = (move: number | null) => move === null ? -1 : Math.abs(move);
  const limit = 8;
  const showAll = expanded && moves.length > limit;
  const listed = showAll ? moves : moves.sort((a, b) => magnitude(b.move) - magnitude(a.move)).slice(0, limit);
  listed.sort((a, b) => {
    if (a.move === null || b.move === null) return magnitude(b.move) - magnitude(a.move);
    return ascending ? a.move - b.move : b.move - a.move;
  });
  const sameUnit = listed.every(({ mark }) => mark.unit === listed[0].mark.unit);
  const SortArrow = ascending ? ArrowUp : ArrowDown;
  const basis = quotes.size ? '日涨跌' : report?.period === 'weekly' ? '周累计' : '最近完整日线';
  const dates = listed.flatMap(({ mark, reading }) => {
    const day = reading?.time?.slice(0, 10) ?? mark.date;
    return day ? [day] : [];
  }).sort();
  const firstDate = dates[0];
  const lastDate = dates.at(-1);
  const up = moves.filter(item => item.move !== null && item.move > 0).length;
  const down = moves.filter(item => item.move !== null && item.move < 0).length;
  const flat = moves.filter(item => item.move === 0).length;
  const missing = moves.length - up - down - flat;
  const stale = listed.filter(({ mark, reading }) => reading ? reading.state === 'stale'
    : mark.source !== 'demo' && (mark.currentStatus ?? mark.status) !== 'fresh').length;
  const latest = listed.flatMap(({ reading, price }) =>
    price != null && reading?.provider && reading.time ? [reading.time] : []).sort().at(-1);
  const demo = listed.some(item => item.mark.source === 'demo');

  return <section className="research-panel dash-moves" aria-labelledby={headingId}>
    <div className="research-panel-heading">
      <div className="heading-line">
        <h2 id={headingId}>市场涨跌</h2>
        <QuoteConnections marks={marks} />
      </div>
      <span className="dash-moves-meta dash-moves-basis" data-live={quotes.size > 0}>
        {quotes.size ? moves.length > listed.length && `幅度前 ${listed.length} 项`
          : <>{basis}{moves.length > listed.length && ` · 幅度前 ${listed.length} 项`}{demo && ' · 含样例'}</>}
      </span>
      {moves.length > limit && <button type="button" className="text-link dash-moves-toggle"
        aria-expanded={showAll} aria-controls={`${headingId}-list`} onClick={() => setExpanded(!showAll)}>
        {showAll ? '收起' : `全部 ${moves.length} 项`}<ChevronDown size={14} aria-hidden="true" />
      </button>}
    </div>
    {scopes.length > 1 && <div className="segmented-control dash-move-filter" role="group" aria-label="涨跌榜范围">
      {scopes.map(({ id, label }) => <button className="segmented-option" type="button" key={id} aria-pressed={id === scope}
        aria-controls={`${headingId}-list`} onClick={() => {
          if (id === scope) return;
          const next = new URLSearchParams(query);
          if (id === 'all') next.delete('moves');
          else next.set('moves', id);
          setExpanded(false);
          setQuery(next, { preventScrollReset: true });
        }}>{label}</button>)}
    </div>}
    <div className="dash-moves-plot" data-post={post || undefined}>
      <div className="dash-moves-axis">
        <span>标的</span>
        <span>{post ? <><span>当日</span>收盘</> : '近 20 日'}</span>
        <span>{post ? '盘后价' : latest ? '最新价' : '收盘价'}{sameUnit && ` · ${listed[0].mark.unit}`}</span>
        <button type="button" title={ascending ? '涨幅优先' : '跌幅优先'} aria-label={ascending ? '按涨跌幅降序排列' : '按涨跌幅升序排列'}
          onClick={() => setAscending(!ascending)}>{post ? '较收盘' : quotes.size ? '日涨跌' : '涨跌幅'}<SortArrow size={13} aria-hidden="true" /></button>
      </div>
      <ul id={`${headingId}-list`} className="dash-moves-list" role="list" data-expanded={showAll}>
        {listed.map(({ mark, move, price, reading }) => {
          const detailId = `${headingId}-mark-${mark.id}`;
          const direction = move ? move > 0 ? 'up' : 'down' : undefined;
          const history = rowFor(mark)?.closeHistory.slice(-21);
          const status = mark.currentStatus ?? mark.status;
          const close = reading?.afterHours?.close ?? (post && price == null ? regularMark(mark, session?.lastClose)?.price : null);
          return <li key={mark.id}>
            <Link className="dash-move-row" to={stockPath(mark.id, post ? 'afterhours' : undefined)} aria-describedby={detailId}>
              <span className="dash-move-name"><AssetIcon symbol={mark.name} size={25} />
                <strong>{mark.name}</strong>
                {post ? move === null && <small className="dash-move-state">{price == null ? '待报价' : '待收盘价'}</small> :
                  reading ? (reading.session || reading.state !== 'live') && <small className="dash-move-state" data-state={reading.state}>
                  {reading.session ? reading.label : reading.state === 'stale' ? '延迟' :
                    reading.label === '尾盘成交' ? '尾盘' : reading.price == null ? '待报价' : '收盘'}
                </small> : status !== 'fresh' && mark.source !== 'demo' &&
                  <span className={`dash-dot is-${status}`} title={sourceLabel[status]} />}
              </span>
              {post ? <span className="dash-move-close">{formatPrice(close)}</span> :
                <span className="dash-move-spark" data-down={!!history?.length && history.at(-1)!.close < history[0].close} aria-hidden="true">
                {history && history.length > 1 && <TrendLine bars={history} />}
              </span>}
              <span className="dash-move-price">{displayValue(mark, price)}{!sameUnit && ` ${mark.unit}`}</span>
              <span className="dash-move-value research-delta delta-badge" data-direction={direction}>{signed(move)}</span>
            </Link>
            <span className="dash-move-detail dash-moves-meta" id={detailId}>
              {mark.name} · {post && price == null ? '等待有效盘后报价' : reading ? <>
                {post && reading.afterHours && <>收盘 {formatPrice(reading.afterHours.close)} · </>}
                {reading.provider ?? reading.closeSource ?? sourceLabel[mark.source] ?? mark.source} · <DashboardQuote reading={reading} /></>
                : <><MarkTime mark={mark} /> · {sourceLabel[mark.source] ?? mark.source} · {sourceLabel[status]}</>}
            </span>
          </li>;
        })}
      </ul>
      <div className="dash-moves-dates dash-moves-meta">
        <span>{latest ? <time dateTime={latest}>更新于 {latest.slice(11, 19)} UTC</time>
          : post ? '等待盘后报价' : <>{firstDate ?? '—'}{lastDate !== firstDate && ` 至 ${lastDate}`}</>}
          {stale > 0 && ` · ${stale} 项${quotes.size ? '延迟' : '已过期'}`}</span>
        <span className="dash-breadth" title={`统计全部 ${moves.length} 项`}>
          {moves.length > limit && <span>共 {moves.length} 项</span>}
          <span data-direction="up">{up} 涨</span>
          {flat > 0 && <span>{flat} 平</span>}
          <span data-direction="down">{down} 跌</span>
          {missing > 0 && <span>{missing} 暂缺</span>}
        </span>
      </div>
    </div>
  </section>;
}

function CrossMarket({ report, action }: { report: Report; action?: ReactNode }) {
  const tracked = report.marks.find((mark) => mark.category === 'probability');
  const trackedTo = tracked ? markDestination(tracked) : null;
  return <Panel title="跨市场关联" action={action}>
    {tracked && (
      <div className="dash-prob-card">
        <div className="dash-prob-head">
          <strong>{trackedTo ? <Link className="dash-asset-link" to={trackedTo}>{tracked.name}</Link> : tracked.name}</strong>
          <span className="dash-prob-pct">{formatNumber(tracked.value)}{tracked.unit}</span>
        </div>
        <div className="dash-prob-meter" aria-hidden="true">
          <span style={{ width: `${Math.max(0, Math.min(100, tracked.value))}%` }} />
        </div>
        <p className="research-muted">
          {tracked.liquidity ?? '流动性数据暂缺'} · {tracked.quality === 'indicative' ? '报价仅供参考' : '盘口中点'}
          {tracked.source === 'demo' && <> · <FixtureBadge /></>}
          <EvidenceLinks ids={[tracked.evidenceId]} evidence={report.evidence} reportId={report.id} />
        </p>
      </div>
    )}
    {report.relationships.length > 0 ? (
      <div className="dash-corr-list" role="group" aria-label="同日收益相关性">
        <p className="research-muted">同日收益相关性 · −1 至 +1</p>
        {report.relationships.map((relation) => {
          const corr = relation.correlation;
          const polarity = corr === null ? '—' : corr > 0 ? '正相关' : corr < 0 ? '负相关' : '零相关';
          return (
            <div className="dash-corr-row" key={`${relation.left}-${relation.right}`}>
              <div className="dash-corr-pair">
                <strong>{relation.observations > 1 ?
                  <Link className="dash-pair-link" to={comparisonPath(report.id, [relation.left, relation.right])}
                    aria-label={`对比 ${labelSymbol(relation.left)} 与 ${labelSymbol(relation.right)} 的走势`}>
                    {labelSymbol(relation.left)} / {labelSymbol(relation.right)} ↗
                  </Link> : `${labelSymbol(relation.left)} / ${labelSymbol(relation.right)}`}
                </strong>
                <span>{relation.observations} 样本 · {relation.asOf ?? '—'}</span>
              </div>
              <div className="dash-corr-track" aria-hidden="true">
                <span className="dash-corr-zero" />
                {corr !== null && <span className={`dash-corr-fill ${corr < 0 ? 'is-neg' : 'is-pos'}`}
                  style={{ width: `${Math.abs(corr) * 50}%` }} />}
              </div>
              <div className="dash-corr-reading">
                <strong>{corr !== null && corr > 0 ? '+' : ''}{formatNumber(corr)}</strong>
                {corr !== null && <small>{polarity}</small>}
              </div>
            </div>
          );
        })}
      </div>
    ) : <p className="research-muted">暂无可对齐的行情样本。</p>}
    {report.analogues.length > 0 && <details className="research-details"><summary>走势相近的历史日期</summary>
      <p className="research-muted">参照最近共同交易日的价格方向与涨跌幅。</p>
      <ul className="research-list">{report.analogues.map((match) => <li className="research-list-item" key={match.date}>
        <strong>{match.date}</strong> · {match.assets.map((asset, index) => `${labelSymbol(asset)} ${signed(match.moves[index] ?? null)}`).join(' / ')}
      </li>)}</ul>
    </details>}
  </Panel>;
}

function ResearchShortcuts() {
  return <nav className="dash-tools" aria-label="常用研究工具">
    <Link className="text-link" to="/watchlist"><BrandIcon name="watchlist" />自选看板</Link>
    <Link className="text-link" to="/daily"><BrandIcon name="daily" />每日摘要</Link>
    <Link className="text-link" to="/screener"><BrandIcon name="search" />标的筛选</Link>
    <Link className="text-link" to="/workspace"><BrandIcon name="workspace" />AI 研究工作台</Link>
    <Link className="text-link" to="/history"><BrandIcon name="history" />研究历史</Link>
  </nav>;
}

function ReportTiming({ report }: { report: Pick<Report, 'period' | 'createdPhase'> }) {
  const phase = report.createdPhase;
  if (!phase || report.period === 'weekly' || phase === report.period) return null;
  return <span className="report-timing">{phase === 'close' ? '休市时' : periodLabel[phase]}生成</span>;
}

function ReportContent({ report, marks = report.marks, archived = false, selection = [], priority = 'market', companion, switching }: {
  report: Report; marks?: MarketMark[]; archived?: boolean; selection?: string[]; priority?: Priority; companion?: Companion; switching?: Period;
}) {
  const inbox = useOutletContext<Inbox | undefined>();
  const intraday = report.marks.filter(mark => mark.id.endsWith(':intraday'));
  const events = archived ? report.events : report.events.slice(0, 4);
  const theses = archived ? report.theses : report.theses.slice(0, 5);
  const probabilitySignal = report.signals.find((signal) => signal.kind === 'probability');
  const prioritySignals = probabilitySignal
    ? [probabilitySignal, ...report.signals.filter((signal) => signal.kind !== 'probability').slice(0, 2)]
    : report.signals.slice(0, 3);

  const highlights = marks.length > 0 && <MarketHighlights key={`markets-${report.period}`} report={report} marks={marks}
    selection={selection} period={report.period} />;
  const statistics = <>
    <dl className="dash-kpis">
      <div className="dash-kpi"><dt>观测标的</dt><dd>{report.marks.length}</dd></div>
      <div className="dash-kpi"><dt>规则信号</dt><dd>{report.signals.length}</dd></div>
      <div className="dash-kpi"><dt>收录情报</dt><dd>{report.events.length}</dd></div>
    </dl>
    <dl className="research-list">
      <div className="dash-telemetry-item">
        <dt>{report.period === 'weekly' ? '周累计状态' : '日线状态'}</dt>
        <dd>{report.dailyStatusLabel ?? report.statusLabel}</dd>
      </div>
      {intraday.length > 0 && <div className="dash-telemetry-item">
        <dt>生成时的分钟线</dt>
        <dd>{intraday.length === 1 ? `${labelSymbol(intraday[0].id.replace(/:intraday$/, ''))} ${signed(intraday[0].move)}` :
          `${intraday.length} 项`} · 延迟行情</dd>
      </div>}
      <div className="dash-telemetry-item">
        <dt>研究焦点</dt>
        <dd>
          {report.focus.length ? report.focus.join('、') : '暂无'}
        </dd>
      </div>
      {!archived && <div className="dash-telemetry-item"><dt>报告生成</dt><dd><UtcTime value={report.createdAt} /></dd></div>}
      {report.freshnessCheckedAt && <div className="dash-telemetry-item"><dt>时效核对</dt><dd><UtcTime value={report.freshnessCheckedAt} /></dd></div>}
    </dl>
  </>;
  const checks = <>
    {report.reading.risks.length > 0 && <section className="research-subsection"><h3>风险与不确定性</h3>
      <Claims items={report.reading.risks} evidence={report.evidence} reportId={report.id} /></section>}
    {report.reading.nextChecks.length > 0 && <section className="research-subsection"><h3>下一步核对</h3>
      <Claims items={report.reading.nextChecks} evidence={report.evidence} reportId={report.id} section="nextChecks" /></section>}
  </>;
  return <div className="research-stack research-report">
    {!archived && <PeriodFocus key={report.period} report={report} period={report.period} marks={marks} switching={switching} />}
    {!archived && highlights}
    {!archived && <RadarBrief inbox={inbox} />}
    {!archived && priority === 'market' && <HomeFinance report={report} marks={marks} cashflow={companion === 'cashflow'} />}
    <section className="research-lead" data-archived={archived} aria-labelledby="research-lead-title">
      <div className="research-lead-primary">
        <div className="research-meta">
          <span className="research-lead-period"><Sparkles size={16} aria-hidden="true" />{archived ? '研究结论' : periodLabel[report.period] + '研判'}</span>
          {archived && <UtcTime value={report.createdAt} />}
          <ReportTiming report={report} />
          <MethodLabel method={report.method} />
          {report.model && <span>{report.model}</span>}
          {report.marks.some((mark) => mark.source === 'demo') && <FixtureBadge />}
        </div>
        <h2 id="research-lead-title">{report.reading.headline}</h2>
        {archived && report.reading.summary.length > 0 && <h3 className="report-basis">关键依据</h3>}
        <Claims items={report.reading.summary} evidence={report.evidence} reportId={report.id} section="summary" />
        {Object.keys(report.stockSelections ?? {}).length > 0 && <Link className="text-link"
          to={`/screener?reportId=${encodeURIComponent(report.id)}&asset=equity&sort=selection`}>查看本期美股选股分与指数成分 →</Link>}
        {report.method === 'rules' && report.modelDiagnostic && <p className="research-note">
          {report.modelDiagnostic.model && <>{report.modelDiagnostic.model} · </>}{modelDiagnosticLabel(report.modelDiagnostic)}
          {!archived && report.modelDiagnostic.status !== 'no_evidence' && <>
            本期采用本地规则。<Link className="text-link" to="/settings?section=models">检查研究模型</Link>
          </>}
        </p>}
        {!!report.reading.pendingJudgments?.length && <section className="research-subsection">
          <h3>待验证判断</h3><Claims items={report.reading.pendingJudgments} evidence={report.evidence} reportId={report.id} />
        </section>}
      </div>
      <aside className="research-lead-aside" aria-label="报告概况">
        {archived && checks}
        {archived ? <details className="research-details"><summary>报告概况</summary>{statistics}</details> : statistics}
      </aside>
      {!archived && <ResearchShortcuts />}
    </section>
    {archived && highlights}

    <div className="dash-bento">
      <div className="dash-col">
        <MarketMatrix report={report} marks={marks} />
        <Panel title="报告收录情报" action={<Link className="text-link" to="/intelligence">查看最新情报 ↗</Link>}>
          <EventList events={events} reportId={report.id} thesisActions />
        </Panel>
        <Panel title="投资逻辑" action={<Link className="text-link" to="/thesis">投资主题 ↗</Link>}>
          {!theses.length ? <p className="research-muted">建立投资主题后，报告会追踪新材料和待验证假设。</p> :
            <ul className="research-list">{theses.map((thesis) => <li key={thesis.thesisId} className="research-list-item" id={`thesis-${thesis.thesisId}`} tabIndex={-1}>
              <h3><Link className="text-link" to={`/thesis?id=${thesis.thesisId}`}>{thesis.title}</Link></h3>
              <ThesisReviewDetails review={thesis} evidence={report.evidence} reportId={report.id} />
            </li>)}</ul>}
        </Panel>
        <Panel title="经济事件日历" action={<Link className="text-link" to="/macro">宏观数据 ↗</Link>}><CalendarList releases={report.calendar.slice(0, 5)} /></Panel>
      </div>
      <div className="dash-col">
        <CrossMarket report={report} action={<Link className="text-link" to={radarPath(report.id)}>机会雷达 ↗</Link>} />
        {prioritySignals.length > 0 && (
          <Panel
            title="重点规则信号"
            action={<Link className="text-link" to={radarPath(report.id)}>全部 {report.signals.length} 条 ↗</Link>}
          >
            <SignalList signals={prioritySignals} report={report} preview />
          </Panel>
        )}
        <Panel title="与上一次研究比较" action={report.previousId && <Link className="text-link" to={`/history/${report.previousId}`}>上次报告 ↗</Link>}>
          {report.changes.length ? <ul className="research-list">{report.changes.slice(0, 8).map((change) => <li className="research-list-item research-row-title" key={change.id}>
            <span>{change.name}</span>
            <span className="research-delta" data-direction={change.delta > 0 ? 'up' : change.delta < 0 ? 'down' : undefined}>
              {signed(change.delta, change.unit)}
              <EvidenceLinks ids={[change.previousEvidenceId, change.evidenceId]} evidence={report.evidence} reportId={report.id} />
            </span>
          </li>)}</ul> : <p className="research-muted">{report.previousId ? '本轮暂无同源、可比较的数据变动。' : '首份报告将作为后续比较的基准。'}</p>}
        </Panel>
        {!archived && <Panel title="下一步核对"><Claims items={report.reading.nextChecks} evidence={report.evidence} reportId={report.id} section="nextChecks" />
          {report.reading.risks.length > 0 && <div className="research-subsection"><h3>风险与不确定性</h3><Claims items={report.reading.risks} evidence={report.evidence} reportId={report.id} /></div>}
        </Panel>}
      </div>
    </div>

    <details className="research-details research-extra"><summary>全部行情、数据源状态与研究局限</summary>
      <DataTable caption="本轮全部市场观测" labels={['标的或指标', '最新值', '本期变化', '来源', '数据时点', '时效', '引用']} numericColumns={[1, 2]}>
        {report.marks.map((mark) => <tr key={mark.id}><th scope="row">{mark.name}</th><td className="table-number">{displayValue(mark, mark.value)} {mark.unit}</td>
          <td className="table-number">{signed(mark.move, mark.moveUnit)}</td><td>{sourceLabel[mark.source] ?? mark.source}</td>
          <td>{mark.date && mark.asOf && <>{mark.date}<br /></>}<MarkTime mark={mark} /></td><td><MarkFreshness mark={mark} /></td>
          <td><EvidenceLinks ids={[mark.evidenceId]} evidence={report.evidence} reportId={report.id} /></td></tr>)}
      </DataTable>
      <SourcesTable items={report.sources} />
      <ul className="research-claims">{report.limitations.map((limit) => <li key={limit}>{limit}</li>)}</ul>
    </details>
  </div>;
}

function useLatestReport(initial: { report: Report | null; runningPeriod?: Period | null }, period: ReportScope, paused = false) {
  return usePageRefresh(initial, async (current, signal) => {
    const options = { signal, cache: 'no-store' } as const;
    const { reportId, freshnessCheckedAt, markStatuses, runningPeriod } = await readResearchStatus(period, options);
    if (options.signal?.aborted) return current;
    const { report } = current;
    if (reportId !== (report?.id ?? null)) {
      return { report: reportId === null ? null : await readOverview(period, options), runningPeriod };
    }
    if (!report) return runningPeriod === current.runningPeriod ? current : { report, runningPeriod };
    const marks = report.marks.map((mark) => {
      const currentStatus = markStatuses[mark.id] ?? null;
      return mark.currentStatus === currentStatus ? mark : { ...mark, currentStatus };
    });
    if (runningPeriod === current.runningPeriod && freshnessCheckedAt?.slice(0, 16) === report.freshnessCheckedAt?.slice(0, 16)
        && marks.every((mark, index) => mark === report.marks[index])) return current;
    return { report: { ...report, marks, freshnessCheckedAt }, runningPeriod };
  }, paused ? 0 : 5_000);
}

function PendingReport({ period }: { period: Period }) {
  return <section className="ui-state dash-pending" role="status">
    <span className="dash-progress-icon" aria-hidden="true"><ChartNoAxesCombined size={24} /></span>
    <div className="ui-state-copy">
      <h2>正在生成{periodLabel[period]}报告</h2>
      <div className="ui-state-description">后台正在汇总行情和研究资料。完成后这里会自动更新。</div>
    </div>
  </section>;
}

export function OverviewPage() {
  const initial = useLoaderData<typeof loadOverview>();
  const { settings } = initial;
  const inbox = useOutletContext<Inbox | undefined>();
  const navigation = useNavigation();
  const [selection, setSelection] = useState(savedFavorites);
  const [preferred, setPriority] = useState(savedPriority);
  const [companion, setCompanion] = useState(savedCompanion);
  const quotes = useQuoteDisplay();
  const [ledgerVersion, setLedgerVersion] = useState(0);
  const live = settings.dataMode === 'live';
  const [query, setQuery] = useSearchParams();
  const priority = viewPriority(query.get('view')) ?? preferred;
  const cashflow = companionFor(priority, companion) === 'cashflow';
  useEffect(() => { document.title = `${views[priority]} · richman`; }, [priority]);
  const session = useMarketSession();
  const requested = query.get('period') as Period | 'auto' | null;
  const manual = requested === 'auto' ? null : requested;
  const task = useResearchAction();
  const refresh = useLatestReport(initial, manual ?? 'auto', task.busy);
  const { report, runningPeriod } = refresh.data;
  const period = manual ?? report?.period ?? (live ? session?.phase : null) ?? runningPeriod ?? 'intraday';
  const target = navigation.location?.pathname === '/' ? new URLSearchParams(navigation.location.search).get('period') : null;
  const switching = target && target !== period && Object.hasOwn(periodLabel, target) ? target as Period : undefined;
  const busy = task.busy || Boolean(runningPeriod);
  const pending = task.busy || runningPeriod === period;
  const watch = useWatchMarket(live && quotes, report, settings.instruments ?? []);
  const { marks } = watch;
  const sampleCount = report?.marks.filter((mark) => mark.source === 'demo').length ?? 0;
  const realCount = (report?.marks.length ?? 0) - sampleCount;
  const freshCount = report?.marks.filter((mark) => mark.source !== 'demo' && (mark.currentStatus ?? mark.status) === 'fresh').length ?? 0;
  const sample = sampleCount > 0 ? realCount > 0 ? <span className="fixture-badge">含 {sampleCount} 项样例</span>
    : <FixtureBadge /> : settings.dataMode === 'demo' && <FixtureBadge />;
  const heading = <div className="heading-line">
    <div className="ui-select-trigger dash-view">
      <h1 tabIndex={-1}>{views[priority]}</h1><ChevronDown size={17} aria-hidden="true" />
      <select aria-label="切换首页视图" title="临时切换首页视图。可在自定义看板中保存默认选择。" value={priority}
        onChange={event => {
          const next = new URLSearchParams(query);
          next.set('view', event.currentTarget.value);
          setQuery(next, { preventScrollReset: true });
        }}>
        {Object.entries(views).map(([value, name]) => <option key={value} value={value}>{name}</option>)}
      </select>
    </div>
    {priority === 'market' && sample}
  </div>;
  const priorReport = live && session && report && period === session.phase && (period === 'premarket'
    ? report.createdAt.slice(0, 10) < session.opensAt.slice(0, 10)
    : Date.parse(report.createdAt) < Date.parse(period === 'close' ? session.lastClose : session.opensAt));
  const status = report ? <div className="dash-status-strip">
    <span><Link to={reportPath(report.id)} className="dash-report-link" title="查看这份报告的归档快照">
      <CalendarDays aria-hidden="true" size={14} /><span>{priorReport && '上期'}<span className="dash-timestamp-label">{periodLabel[period]}</span>报告</span><UtcTime value={report.createdAt} />
      {live && <ReportTiming report={report} />}
    </Link></span>
    <span>{realCount > 0 ? `报告观测 ${freshCount}/${realCount} 项可用` : `${report.marks.length} 项观测`}</span>
    <span><Link to="/sources">{new Set(report.marks.map(mark => mark.source.split(':')[0])).size} 个数据源</Link></span>
  </div> : null;
  const periods = <div className="research-periods" role="group" aria-label="研究时段" data-auto={live}>
    {live && <button type="button" className="dash-auto" aria-pressed={!manual} disabled={task.busy}
      title={manual ? '按美股交易日历切换盘前、盘中和盘后' : `停止自动跟随，固定在${periodLabel[period]}`} aria-label="自动跟随美股交易时段"
      onClick={() => {
        const next = new URLSearchParams(query);
        if (manual) {
          next.delete('period');
          next.delete('chart');
          next.delete('days');
        }
        else next.set('period', period);
        setQuery(next, { preventScrollReset: true });
      }}>自动</button>}
    {(Object.entries(periodLabel) as [Period, string][]).map(([value, label]) => <button key={value} type="button"
      aria-pressed={period === value} aria-busy={switching === value} disabled={task.busy} onClick={() => setQuery(current => {
        const next = new URLSearchParams(current);
        next.set('period', value);
        if (value !== period) {
          next.delete('chart');
          next.delete('days');
        }
        return next;
      }, { preventScrollReset: true })}>{label}</button>)}
  </div>;
  const config = <DashboardPrefs marks={marks} selection={selection}
    priority={priority} quotes={live ? quotes : null} companion={companion}
    onSave={(items, first, card) => {
      setSelection(items); setPriority(first); setCompanion(card);
      if (query.has('view')) {
        const next = new URLSearchParams(query);
        next.delete('view');
        setQuery(next, { replace: true, preventScrollReset: true });
      }
    }} />;
  const generate = <button className={priority === 'market' ? 'research-primary' : 'secondary-button'}
    title={live && session && period !== 'weekly' && period !== session.phase
      ? `将用当前可用的资料生成${periodLabel[period]}研究，并记录实际生成时段` : undefined}
    type="button" aria-busy={busy} disabled={busy || !!switching} onClick={() => void task.execute(async () => {
      await writeResearch('/run', { period });
      await task.refresh();
    }, '报告已更新。')}>{busy ? '正在研究…' : <><Sparkles size={16} aria-hidden="true" />生成研究</>}</button>;

  return <div className="dashboard-overview" data-demo={sampleCount > 0 && !realCount}>
    <DashboardQuotes enabled={live} marks={watch.pricing} period={period}>
    {priority === 'market' ? <header className="page-heading dash-heading">
      <div className="page-heading-content">
        {heading}
        {status ?? <p>跨市场行情、研究信号与可追溯证据</p>}
      </div>
      {periods}
      <div className="dash-actions">{config}{generate}</div>
    </header> : <>
      <PersonalHeader key={priority} priority={priority} heading={heading} config={config} demo={!live}
        refresh={() => setLedgerVersion(value => value + 1)} />
      <div className="research-report">
        <HomeFinance key={priority} report={report ?? undefined} marks={marks} wealth={priority === 'wealth'} cashflow={cashflow}
          ledgerVersion={ledgerVersion} />
      </div>
      <header className="dash-market-head">
        <div><div className="heading-line"><h2>市场行情</h2>{sample}</div>{status}</div>
        {periods}{generate}
      </header>
    </>}
    <Feedback {...task} />
    <RefreshNotice subject="研究状态" refresh={refresh} />
    {watch.failed && !!marks.length && <RefreshNotice subject="自选行情" refresh={watch.refresh} />}
    <span className="sr-only" role="status">{switching ? `正在读取${periodLabel[switching]}报告` :
      report ? `已显示${periodLabel[report.period]}报告` : ''}</span>
    {report ? <ReportContent report={report} marks={marks} switching={switching} selection={selection}
      priority={priority} companion={companionFor(priority, companion)} /> :
      <div className="research-stack research-report">
        {live && quotes && <PeriodFocus key={period} period={period} marks={marks} switching={switching} />}
        {live && quotes && <section className="watch-glance" aria-label="自选行情">
          <div className="research-row-title"><h2>自选行情</h2>
            <Link className="text-link" to="/watchlist">查看全部自选</Link>
          </div>
          {watch.loading ? <span role="status">正在读取自选行情…</span> :
            !marks.length && !watch.failed && <span>添加自选标的后即可查看行情。</span>}
          {watch.failed && !marks.length && <div role="status">暂时无法读取自选。
            <button type="button" className="text-link" disabled={watch.refresh.retrying || watch.refresh.paused}
              onClick={watch.refresh.retry}>重试自选行情</button>
          </div>}
          {!!marks.length && <MarketHighlights key={period} marks={marks} selection={selection} period={period} />}
        </section>}
        <div className={priority === 'market' ? 'finance-panels dash-no-report' : 'dash-no-report'}>
          <div className="dash-empty">
            {pending ? <PendingReport period={period} /> :
              <StatePanel title={`暂无${periodLabel[period]}报告`}
                description={runningPeriod ? `正在生成${periodLabel[runningPeriod]}报告，完成后可为当前时段生成研究。`
                  : '点击「生成研究」，查看这一时段的行情、新闻和研究判断。'}
                actions={live ? <Link className="secondary-button" to="/history">浏览历史报告</Link> :
                  manual && <Link className="secondary-button" to={query.has('view') ? `/?view=${priority}` : '/'}>查看最新报告</Link>} />}
            <ResearchShortcuts />
          </div>
          {priority === 'market' && (cashflow ? <CashflowGlance /> : <CurrencyPanel />)}
        </div>
        <RadarBrief inbox={inbox} />
      </div>}
    </DashboardQuotes>
  </div>;
}

export function RadarPage() {
  const initial = useLoaderData<typeof loadRadar>();
  const refresh = useLatestReport(initial, null, initial.archived);
  const { report } = refresh.data;
  return <><PageHeading title="机会雷达" description="从量价异动、跨市场背离和事件线索中筛选值得核对的变化。">
      <Link className="research-ghost-link" to="/workspace/radar">主动预警</Link>
    {initial.archived && <Link className="research-ghost-link" to="/radar">查看最新信号</Link>}
    <Link className="research-ghost-link" to={initial.archived && report ? `/screener?reportId=${encodeURIComponent(report.id)}` : '/screener'}>标的筛选</Link>
  </PageHeading>
    <RefreshNotice subject="研究状态" refresh={refresh} />
    <NewResearchNotice reportId={report?.id} initialId={initial.report?.id} />
    {report ? <div className="research-grid research-grid-wide">
      <Panel title={initial.archived ? '归档信号' : '最新信号'} action={<div className="research-meta">
        <span>{periodLabel[report.period]} · <UtcTime value={report.createdAt} /></span>
        <ReportTiming report={report} />
        <Link className="text-link" to={reportPath(report.id)}>查看原报告</Link>
      </div>}>
        <SignalExplorer report={report} />
      </Panel>
      <CrossMarket report={report} />
    </div> : <StatePanel title="暂无研究信号" description="生成一份市场报告后，可在这里查看已触发的规则信号。"
      actions={<Link to="/" className="research-ghost-link">前往市场总览</Link>} />}
  </>;
}

export function HistoryPage() {
  const { items: reports, instruments, theses, monitors, previousCursor, nextCursor } = useLoaderData<typeof loadHistory>();
  const [query] = useSearchParams();
  const filtered = ['start', 'end', 'instrument', 'thesis', 'task', 'cursor'].some((key) => Boolean(query.get(key)));
  const countLabel = `本页 ${reports.length} 份`;
  return <><PageHeading title="研究历史" description="按日期、标的、主题或任务查找归档，并重新打开报告当时的证据。">
    <Link className="research-ghost-link" to="/workspace/history">AI 研究历史</Link>
  </PageHeading>
    <div className="research-stack">
      <Panel title="筛选报告"><ArchiveForm instruments={instruments} theses={theses} monitors={monitors} /></Panel>
      <Panel title="已保存的报告" headingId="archive-reports-heading" action={!(previousCursor || nextCursor) &&
        <span className="research-tag" data-tone="quiet">{countLabel}</span>}>
        {reports.length ? <div className="research-feed"><ol className="research-list">{reports.map((report) => <li className="research-list-item" key={report.id}>
          <div className="research-row-title">
            <h3><Link className="text-link" to={reportPath(report.id)} state={{ historySearch: query.toString() }}>{report.headline}</Link></h3><MethodLabel method={report.method} />
          </div>
          <p className="research-meta"><span>{periodLabel[report.period]} · <UtcTime value={report.createdAt} /></span>
            <ReportTiming report={report} />
            {report.modelDiagnostic && !['ok', 'not_configured'].includes(report.modelDiagnostic.status) &&
              <span>{modelDiagnosticLabel(report.modelDiagnostic)}</span>}
          </p>
        </li>)}</ol></div> : <StatePanel layout="compact"
          title={filtered ? '暂无匹配报告' : '暂无研究归档'}
          description={filtered ? '调整日期、标的或其他筛选条件，再查看已保存的报告。' : '在市场总览生成研究后，可在此打开报告及原始证据。'}
          actions={filtered ? <Link className="secondary-button" to={archiveClearPath(query)}>清除筛选</Link> :
            <Link className="secondary-button" to="/">前往市场总览</Link>} />}
        <ArchivePager previousCursor={previousCursor} nextCursor={nextCursor} countLabel={countLabel} resultsHeading="archive-reports-heading" />
      </Panel>
    </div>
  </>;
}

export function ReportPage() {
  const report = useLoaderData<typeof loadReport>();
  const { state } = useLocation();
  const search = typeof state?.historySearch === 'string' ? state.historySearch : '';
  return <><PageHeading title={`${periodLabel[report.period]}研究记录`} description="归档保留报告生成时的判断、行情和证据版本。">
    <Link className="research-ghost-link" to={reportTasksPath(report.id)}>查看本期自主研究</Link>
    <Link className="research-ghost-link" to={`/screener?reportId=${encodeURIComponent(report.id)}`}>筛选本期标的</Link>
    <Link className="research-ghost-link" to={{ pathname: '/history', search }}>返回研究历史</Link>
  </PageHeading><ReportContent report={report} archived /></>;
}

export function EvidencePage() {
  const { item, reportId } = useLoaderData<typeof loadEvidence>();
  return <><PageHeading title="研究证据" description="核对取证时点、原始来源与计算输入。">
    {reportId && <Link className="research-ghost-link" to={reportPath(reportId)}>查看原报告</Link>}
    <Link className="research-ghost-link" to="/history">研究历史</Link>
  </PageHeading><Panel title="证据详情">
    <ul className="research-list"><EvidenceRow item={item} reportId={reportId ?? undefined} /></ul>
  </Panel></>;
}
