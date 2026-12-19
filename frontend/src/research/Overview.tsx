import { useEffect, useId, useState } from 'react';
import type { ReactNode } from 'react';
import { ArrowDown, ArrowDownRight, ArrowUp, ArrowUpRight, CalendarDays, ChartNoAxesCombined, ChevronDown, Sparkles } from 'lucide-react';
import { Link, useLoaderData, useLocation, useSearchParams } from 'react-router';
import { TrendLine } from '../shared/TrendLine';
import { AssetIcon, instrumentNames } from '../shared/AssetIcon';
import { BrandIcon } from '../shared/brand-icon';
import type { BrandIconName } from '../shared/brand-icon';
import { FixtureBadge, UtcTime } from '../shared/display';
import { PageHeading } from '../shared/page-heading';
import { StatePanel } from '../shared/states';
import { TableFrame } from '../shared/surfaces';
import { stockPath } from '../stocks/contract';
import type { loadEvidence, loadHistory, loadOverview, loadRadar, loadReport } from './api';
import { readOverview, readResearchStatus, writeResearch } from './api';
import { comparisonPath } from './comparison';
import type { Evidence, Mark, Period, Report, ScreenerRow, Signal } from './contract';
import type { Companion } from './DashboardPrefs';
import { DashboardPrefs, companionFor, savedCompanion, savedFavorites, savedQuotes, visibleFavorites } from './DashboardPrefs';
import { savedPriority, viewPriority, views } from './dashboardViews';
import type { Priority } from './dashboardViews';
import { PersonalHeader } from './DashboardActions';
import { DashboardQuote } from './DashboardQuote';
import { CashflowGlance, CurrencyPanel, HomeFinance } from './FinancePanels';
import { MarketTrend, useReportTrends } from './MarketTrend';
import { reportPath } from './researchActions';
import {
  ArchiveForm, ArchivePager, CalendarList, Claims, DataTable, EventList, EvidenceLinks, EvidenceRow, Feedback, MethodLabel,
  NewResearchNotice, Panel, SourcesTable, ThesisReviewDetails, archiveClearPath, formatNumber, labelSymbol,
  modelDiagnosticLabel, periodLabel, signed, sourceLabel, useResearchAction,
} from './ui';
import { useVisibleResearch } from './useVisibleResearch';
import './dashboard.css';

const kinds: Record<string, string> = {
  price: '量价异动', volume: '成交量', relative: '相对强弱', divergence: '跨市场背离', probability: '隐含概率',
  thesis: '投资逻辑', event: '事件线索', derivative: '衍生品', arbitrage: '盘口价差',
};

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

function markDestination(mark: Mark): string | null {
  if (mark.category === 'equity' || mark.category === 'crypto') {
    return stockPath(mark.id.replace(/:intraday$/, ''));
  }
  if (mark.category === 'probability') {
    const conditionId = mark.id.split(':')[0];
    return conditionId.startsWith('0x') ? `/prediction-markets/${encodeURIComponent(conditionId)}` : '/prediction-markets';
  }
  if (mark.category === 'macro') return `/macro?${new URLSearchParams({ series: mark.id })}`;
  return null;
}

function MarkFreshness({ mark, compact }: { mark: Mark; compact?: boolean }) {
  const status = mark.currentStatus ?? mark.status;
  return (
    <span className="research-tile-name">
      <span className={`dash-dot is-${status}`} aria-hidden="true" />
      <span><span className={compact ? 'sr-only' : undefined}>{mark.currentStatus ? '当前' : '报告'} · </span>{sourceLabel[status] ?? status}</span>
    </span>
  );
}

function MarkTime({ mark }: { mark: Mark }) {
  return mark.asOf ? <UtcTime value={mark.asOf} /> : mark.date ?? '—';
}

function Tile({ mark, report, row, quotes }: { mark: Mark; report: Report; row?: ScreenerRow; quotes: boolean }) {
  const showQuote = quotes && mark.source !== 'demo' && !mark.id.endsWith(':intraday')
    && (mark.category === 'equity' || mark.category === 'crypto');
  const contextId = useId();
  const probability = mark.category === 'probability';
  const change = report.changes.find(item => item.id === mark.id);
  const move = probability ? change?.delta ?? null : mark.move;
  const unit = probability ? 'pp' : mark.moveUnit;
  const direction = move ? move < 0 ? 'down' : 'up' : undefined;
  const changeLabel = probability ? '较上次' : report.period === 'weekly' ? '周涨跌'
    : mark.id.endsWith(':intraday') ? '盘中' : row ? '收盘涨跌' : '本期变动';
  const to = markDestination(mark);
  const status = mark.currentStatus ?? mark.status;
  const currency = mark.unit === 'USD';
  const history = row && row.closeHistory.length > 1 ? row.closeHistory.slice(-31) : undefined;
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
      <EvidenceLinks ids={[mark.evidenceId]} evidence={report.evidence} reportId={report.id} iconOnly />
    </div>
    <div className="research-tile-value">
      <div className="research-tile-price">
        <strong>{currency && '$'}{formatNumber(mark.value)}{mark.unit === '%' && '%'}</strong>
        {!currency && mark.unit !== '%' && <small>{mark.unit}</small>}
      </div>
      <div className="tile-movement">
        {move !== null && <span className="research-delta delta-badge" data-direction={direction} title={changeLabel}>
          {direction === 'up' && <ArrowUpRight size={14} aria-hidden="true" />}
          {direction === 'down' && <ArrowDownRight size={14} aria-hidden="true" />}
          {signed(move, unit)}
        </span>}
        {status !== 'fresh' && mark.source !== 'demo'
          ? <span className="tile-delay">{sourceLabel[status] ?? status}</span>
          : <span>{move !== null ? changeLabel : mark.date ?? '暂无变动'}</span>}
      </div>
      {history && <div className="tile-trend" data-down={history.at(-1)!.close < history[0].close}>
        <TrendLine bars={history} />
        <small>近 {history.length - 1} 日</small>
      </div>}
      {probability && <div className="tile-probability" aria-hidden="true">
        <div className="dash-prob-meter"><span style={{ width: `${Math.max(0, Math.min(mark.value, 100))}%` }} /></div>
      </div>}
    </div>
    {showQuote && <DashboardQuote mark={mark} />}
    <span className="sr-only" id={contextId}>
      {subtitle}，{formatNumber(mark.value)} {mark.unit}，{changeLabel} {signed(move, unit)}，
      <MarkTime mark={mark} />，{sourceLabel[mark.source] ?? mark.source}，<MarkFreshness mark={mark} compact />
      {history && <>近 {history.length} 个收盘价</>}
    </span>
  </li>;
}

function MarketHighlights({ report, highlights, quotes }: { report: Report; highlights: Mark[]; quotes: boolean }) {
  const hasDaily = report.marks.some(mark => (mark.category === 'equity' || mark.category === 'crypto')
    && !mark.id.endsWith(':intraday'));
  const trends = useReportTrends(hasDaily ? report.id : null);
  const series = new Map(trends.rows?.map(row => [row.instrumentId, row]));
  function rowFor(mark: Mark) {
    const row = series.get(mark.id);
    return row?.evidenceId === mark.evidenceId ? row : undefined;
  }
  return <>
    <ul className="research-tiles" aria-label="主要市场观察">
      {highlights.map(mark => <Tile key={mark.id} mark={mark} report={report} row={rowFor(mark)} quotes={quotes} />)}
    </ul>
    {hasDaily && <div className="dash-hero">
      <MarketTrend {...trends} reportId={report.id} />
      <MarketMoves report={report} rowFor={rowFor} />
    </div>}
  </>;
}

function MarketMatrix({ report }: { report: Report }) {
  const { state } = useLocation();
  const [query, setQuery] = useSearchParams();
  const requested = query.get('asset');
  const categories = [...new Set(report.marks.map((mark) => mark.category))];
  const filter = categories.find((category) => category === requested);
  const rows = filter ? report.marks.filter((mark) => mark.category === filter) : report.marks;
  function setFilter(category?: Mark['category']) {
    if ((category ?? null) === requested) return;
    const next = new URLSearchParams(query);
    if (category) next.set('asset', category);
    else next.delete('asset');
    setQuery(next, { preventScrollReset: true, state });
  }
  const action = categories.length > 1 ? (
    <div className="segmented-control dash-filter-pills" role="group" aria-label="资产类别筛选">
      <button className="segmented-option" type="button" aria-pressed={!filter} onClick={() => setFilter()}>全部 <span>{report.marks.length}</span></button>
      {categories.map((cat) => (
        <button className="segmented-option" key={cat} type="button" aria-pressed={filter === cat} onClick={() => setFilter(cat)}>
          {categoryLabels[cat]} <span>{report.marks.filter((mark) => mark.category === cat).length}</span>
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
                <th scope="col" className="table-number">最新读数</th>
                <th scope="col" className="table-number">本期变动</th>
                <th scope="col">状态</th>
                <th scope="col">来源 / 引用</th>
              </tr>
            </thead>
            <tbody key={filter ?? 'all'}>
              {rows.map((mark) => {
                const change = report.changes.find((item) => item.id === mark.id);
                const move = mark.category === 'probability' ? change?.delta ?? null : mark.move;
                const unit = mark.category === 'probability' ? 'pp' : mark.moveUnit;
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
                          <span className="dash-tile-category">{categoryLabels[mark.category]}</span>
                        </div>
                      </div>
                    </th>
                    <td className="table-number">
                      <strong>{formatNumber(mark.value)}</strong> <span className="research-muted">{mark.unit}</span>
                    </td>
                    <td className="table-number"><span className="research-delta" data-direction={dir}>{signed(move, unit)}</span></td>
                    <td>
                      <span className="research-tile-name">
                        <span className={`dash-dot is-${status}`} aria-hidden="true" />
                        <span className="research-muted">{sourceLabel[status] ?? status}</span>
                      </span>
                    </td>
                    <td>
                      <span className="research-muted">{sourceLabel[mark.source] ?? mark.source}</span>
                      <EvidenceLinks ids={[mark.evidenceId]} evidence={report.evidence} reportId={report.id} />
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

function MarketMoves({ report, rowFor }: { report: Report; rowFor: (mark: Mark) => ScreenerRow | undefined }) {
  const headingId = useId();
  const [ascending, setAscending] = useState(false);
  const moves = report.marks.flatMap(mark =>
    mark.moveUnit === 'percent' && mark.move !== null && !mark.id.endsWith(':intraday') &&
      (mark.category === 'equity' || mark.category === 'crypto')
      ? [{ mark, move: mark.move }] : []);
  if (!moves.length) return null;
  const largest = moves.sort((a, b) => Math.abs(b.move) - Math.abs(a.move)).slice(0, 8);
  const sameUnit = largest.every(({ mark }) => mark.unit === largest[0].mark.unit);
  const SortArrow = ascending ? ArrowUp : ArrowDown;
  const basis = report.period === 'weekly' ? '周累计' : '最近完整日线';
  const dates = largest.flatMap(({ mark }) => mark.date ? [mark.date] : []).sort();
  const firstDate = dates[0];
  const lastDate = dates.at(-1);
  const up = largest.filter(item => item.move > 0).length;
  const down = largest.filter(item => item.move < 0).length;
  const stale = largest.filter(({ mark }) => mark.source !== 'demo' && (mark.currentStatus ?? mark.status) !== 'fresh').length;
  const demo = largest.some(item => item.mark.source === 'demo');

  return <section className="research-panel dash-moves" aria-labelledby={headingId}>
    <div className="research-panel-heading">
      <h2 id={headingId}>市场涨跌</h2>
      <span className="dash-moves-meta">
        {basis}{moves.length > largest.length && ` · 幅度前 ${largest.length} 项`}{demo && ' · 含样例'}
      </span>
    </div>
    <div className="dash-moves-plot">
      <div className="dash-moves-axis">
        <span>标的</span>
        <span>近 20 日</span>
        <span>收盘价{sameUnit && ` · ${largest[0].mark.unit}`}</span>
        <button type="button" title={ascending ? '涨幅优先' : '跌幅优先'} aria-label={ascending ? '按涨跌幅降序排列' : '按涨跌幅升序排列'}
          onClick={() => setAscending(!ascending)}>涨跌幅<SortArrow size={13} aria-hidden="true" /></button>
      </div>
      <ul className="dash-moves-list" role="list">
        {largest.sort((a, b) => ascending ? a.move - b.move : b.move - a.move).map(({ mark, move }, index) => {
          const detailId = `${headingId}-mark-${index}`;
          const direction = move > 0 ? 'up' : move < 0 ? 'down' : undefined;
          const history = rowFor(mark)?.closeHistory.slice(-21);
          const status = mark.currentStatus ?? mark.status;
          return <li key={mark.id}>
            <Link className="dash-move-row" to={stockPath(mark.id)} aria-describedby={detailId}>
              <span className="dash-move-name"><AssetIcon symbol={mark.name} size={25} />
                <strong>{mark.name}</strong>
                {status !== 'fresh' && mark.source !== 'demo' && <span className={`dash-dot is-${status}`} title={sourceLabel[status]} />}
              </span>
              <span className="dash-move-spark" data-down={history && history.at(-1)!.close < history[0].close} aria-hidden="true">
                {history && <TrendLine bars={history} />}
              </span>
              <span className="dash-move-price">{formatNumber(mark.value)}{!sameUnit && ` ${mark.unit}`}</span>
              <span className="dash-move-value research-delta delta-badge" data-direction={direction}>{signed(move)}</span>
            </Link>
            <span className="dash-move-detail dash-moves-meta" id={detailId}>
              {mark.name} · <MarkTime mark={mark} /> · {sourceLabel[mark.source] ?? mark.source} · {sourceLabel[status]}
            </span>
          </li>;
        })}
      </ul>
      <div className="dash-moves-dates dash-moves-meta">
        <span>{firstDate ?? '—'}{lastDate !== firstDate && ` 至 ${lastDate}`}{stale > 0 && ` · ${stale} 项已过期`}</span>
        <span className="dash-breadth">
          <span data-direction="up">{up} 涨</span>
          {up + down < largest.length && <span>{largest.length - up - down} 平</span>}
          <span data-direction="down">{down} 跌</span>
        </span>
      </div>
    </div>
  </section>;
}

function SignalList({ signals, evidence, reportId }: { signals: Signal[]; evidence: Evidence[]; reportId: string }) {
  const fixtures = new Set(evidence.filter((item) => item.source === 'demo').map((item) => item.id));
  return <ul className="research-list">{signals.map((signal) => (
    <li key={signal.id} className="research-list-item">
      <div className="research-row-title"><h3>{signal.title}</h3>
        <div className="research-meta"><span className="research-tag">{kinds[signal.kind] ?? signal.kind}</span>
          {signal.evidenceIds.some((id) => fixtures.has(id)) && <FixtureBadge />}</div></div>
      <p className="source-text">{signal.detail}<EvidenceLinks ids={signal.evidenceIds} evidence={evidence} reportId={reportId} /></p>
    </li>
  ))}</ul>;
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

function ReportContent({ report, archived = false, selection = [], priority = 'market', quotes = false, companion }: {
  report: Report; archived?: boolean; selection?: string[]; priority?: Priority; quotes?: boolean; companion?: Companion;
}) {
  const intraday = report.marks.find((mark) => mark.id === 'XNAS:QQQ:intraday');
  const availableIntraday = intraday && (intraday.currentStatus ?? intraday.status) === 'fresh' ? intraday : undefined;
  const highlights = visibleFavorites(report.marks, selection);
  const events = archived ? report.events : report.events.slice(0, 4);
  const theses = archived ? report.theses : report.theses.slice(0, 5);
  const radarPath = `/radar?${new URLSearchParams({ reportId: report.id })}`;
  const probabilitySignal = report.signals.find((signal) => signal.kind === 'probability');
  const prioritySignals = probabilitySignal
    ? [probabilitySignal, ...report.signals.filter((signal) => signal.kind !== 'probability').slice(0, 2)]
    : report.signals.slice(0, 3);

  return <div className="research-stack research-report">
    {highlights.length > 0 && <MarketHighlights key={report.id} report={report} highlights={highlights} quotes={quotes && !archived} />}
    {!archived && priority === 'market' && <HomeFinance report={report} cashflow={companion === 'cashflow'} />}
    <section className="research-lead" aria-labelledby="research-lead-title">
      <div className="research-lead-primary">
        <div className="research-meta">
          <span className="research-lead-period"><Sparkles size={16} aria-hidden="true" />{periodLabel[report.period]}研判</span>
          <MethodLabel method={report.method} />
          {report.model && <span>{report.model}</span>}
          {report.marks.some((mark) => mark.source === 'demo') && <FixtureBadge />}
        </div>
        <h2 id="research-lead-title">{report.reading.headline}</h2>
        <Claims items={report.reading.summary} evidence={report.evidence} reportId={report.id} section="summary" />
        {report.method === 'rules' && report.modelDiagnostic && <p className="research-note">
          {report.modelDiagnostic.model && <>{report.modelDiagnostic.model} · </>}{modelDiagnosticLabel(report.modelDiagnostic)}
        </p>}
        {!!report.reading.pendingJudgments?.length && <section className="research-subsection">
          <h3>待验证判断</h3><Claims items={report.reading.pendingJudgments} evidence={report.evidence} reportId={report.id} />
        </section>}
      </div>
      <aside className="research-lead-aside" aria-label="报告概况">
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
          {report.period === 'intraday' && <div className="dash-telemetry-item">
            <dt>{report.freshnessCheckedAt ? '当前盘中' : '报告时盘中'}</dt>
            <dd>{availableIntraday ? `QQQ ${signed(availableIntraday.move)}` : intraday ? '盘中行情已过期' : '暂无可用盘中'}</dd>
          </div>}
          <div className="dash-telemetry-item">
            <dt>研究焦点</dt>
            <dd>
              {report.focus.length ? report.focus.join('、') : '暂无'}
            </dd>
          </div>
          <div className="dash-telemetry-item"><dt>报告生成</dt><dd><UtcTime value={report.createdAt} /></dd></div>
          {report.freshnessCheckedAt && <div className="dash-telemetry-item"><dt>时效核对</dt><dd><UtcTime value={report.freshnessCheckedAt} /></dd></div>}
        </dl>
      </aside>
      {!archived && <ResearchShortcuts />}
    </section>

    <div className="dash-bento">
      <div className="dash-col">
        <MarketMatrix report={report} />
        <Panel title="最新情报" action={<Link className="text-link" to="/intelligence">查看情报 ↗</Link>}>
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
        <CrossMarket report={report} action={<Link className="text-link" to={radarPath}>机会雷达 ↗</Link>} />
        {prioritySignals.length > 0 && (
          <Panel
            title="重点规则信号"
            action={<Link className="text-link" to={radarPath}>全部 {report.signals.length} 条 ↗</Link>}
          >
            <SignalList signals={prioritySignals} evidence={report.evidence} reportId={report.id} />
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
        <Panel title="下一步核对"><Claims items={report.reading.nextChecks} evidence={report.evidence} reportId={report.id} section="nextChecks" />
          {report.reading.risks.length > 0 && <div className="research-subsection"><h3>风险与不确定性</h3><Claims items={report.reading.risks} evidence={report.evidence} reportId={report.id} /></div>}
        </Panel>
      </div>
    </div>

    <details className="research-details research-extra"><summary>全部行情、数据源状态与研究局限</summary>
      <DataTable caption="本轮全部市场观测" labels={['标的或指标', '最新值', '本期变化', '来源', '数据时点', '时效', '引用']} numericColumns={[1, 2]}>
        {report.marks.map((mark) => <tr key={mark.id}><th scope="row">{mark.name}</th><td className="table-number">{formatNumber(mark.value)} {mark.unit}</td>
          <td className="table-number">{signed(mark.move, mark.moveUnit)}</td><td>{sourceLabel[mark.source] ?? mark.source}</td>
          <td>{mark.date && mark.asOf && <>{mark.date}<br /></>}<MarkTime mark={mark} /></td><td><MarkFreshness mark={mark} /></td>
          <td><EvidenceLinks ids={[mark.evidenceId]} evidence={report.evidence} reportId={report.id} /></td></tr>)}
      </DataTable>
      <SourcesTable items={report.sources} />
      <ul className="research-claims">{report.limitations.map((limit) => <li key={limit}>{limit}</li>)}</ul>
    </details>
  </div>;
}

function useLatestReport(initial: { report: Report | null; runningPeriod?: Period | null }, period: Period | null, paused = false) {
  return useVisibleResearch(initial, async (current, options) => {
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
    return { report: { ...report, marks, freshnessCheckedAt }, runningPeriod };
  }, paused);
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
  const [selection, setSelection] = useState(savedFavorites);
  const [preferred, setPriority] = useState(savedPriority);
  const [companion, setCompanion] = useState(savedCompanion);
  const [quotes, setQuotes] = useState(savedQuotes);
  const [ledgerVersion, setLedgerVersion] = useState(0);
  const live = settings.dataMode === 'live';
  const [query, setQuery] = useSearchParams();
  const priority = viewPriority(query.get('view')) ?? preferred;
  const cashflow = companionFor(priority, companion) === 'cashflow';
  useEffect(() => { document.title = `${views[priority]} · richman`; }, [priority]);
  const requested = query.get('period') as Period | null;
  const task = useResearchAction();
  const { report, runningPeriod } = useLatestReport(initial, requested, task.busy);
  const period = requested ?? report?.period ?? runningPeriod ?? 'intraday';
  const busy = task.busy || Boolean(runningPeriod);
  const pending = task.busy || runningPeriod === period;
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
  const status = report ? <div className="dash-status-strip">
    <span><CalendarDays aria-hidden="true" size={14} /><span className="dash-timestamp-label">研究更新于</span><UtcTime value={report.createdAt} /></span>
    <span>{report.marks.length} 项观测</span>
    <span><Link to="/sources">{new Set(report.marks.map(mark => mark.source.split(':')[0])).size} 个数据源</Link></span>
    {realCount > 0 && <span>{freshCount}/{realCount} 项可用</span>}
  </div> : null;
  const periods = <div className="research-periods" role="group" aria-label="研究时段">
    {(Object.entries(periodLabel) as [Period, string][]).map(([value, label]) => <button key={value} type="button"
      aria-pressed={period === value} disabled={task.busy} onClick={() => setQuery(current => {
        const next = new URLSearchParams(current);
        next.set('period', value);
        return next;
      }, { preventScrollReset: true })}>{label}</button>)}
  </div>;
  const config = <DashboardPrefs report={report} selection={selection}
    priority={priority} quotes={live ? quotes : null} companion={companion}
    onSave={(items, first, active, card) => {
      setSelection(items); setPriority(first); setQuotes(active); setCompanion(card);
      if (query.has('view')) {
        const next = new URLSearchParams(query);
        next.delete('view');
        setQuery(next, { replace: true, preventScrollReset: true });
      }
    }} />;
  const generate = <button className={priority === 'market' ? 'research-primary' : 'secondary-button'}
    type="button" aria-busy={busy} disabled={busy} onClick={() => void task.execute(async () => {
      await writeResearch('/run', { period });
      await task.refresh();
    }, '报告已更新。')}>{busy ? '正在研究…' : <><Sparkles size={16} aria-hidden="true" />生成研究</>}</button>;

  return <div className="dashboard-overview" data-demo={sampleCount > 0 && !realCount}>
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
        <HomeFinance key={priority} report={report ?? undefined} wealth={priority === 'wealth'} cashflow={cashflow}
          ledgerVersion={ledgerVersion} />
      </div>
      <header className="dash-market-head">
        <div><div className="heading-line"><h2>市场行情</h2>{sample}</div>{status}</div>
        {periods}{generate}
      </header>
    </>}
    <Feedback {...task} />
    <NewResearchNotice reportId={report?.id} initialId={initial.report?.id} />
    {report ? <ReportContent report={report} selection={selection} priority={priority} quotes={live && quotes}
      companion={companionFor(priority, companion)} /> :
      <div className="research-stack research-report">
        <div className={priority === 'market' ? 'finance-panels dash-no-report' : 'dash-no-report'}>
          <div className="dash-empty">
            {pending ? <PendingReport period={period} /> :
              <StatePanel title={`暂无${periodLabel[period]}报告`}
                description={runningPeriod ? `正在生成${periodLabel[runningPeriod]}报告，完成后可为当前时段生成研究。`
                  : '点击「生成研究」，查看这一时段的行情、新闻和研究判断。'}
                actions={requested && <Link className="secondary-button" to={query.has('view') ? `/?view=${priority}` : '/'}>查看最新报告</Link>} />}
            <ResearchShortcuts />
          </div>
          {priority === 'market' && (cashflow ? <CashflowGlance /> : <CurrencyPanel />)}
        </div>
      </div>}
  </div>;
}

export function RadarPage() {
  const initial = useLoaderData<typeof loadRadar>();
  const { report } = useLatestReport(initial, null, initial.archived);
  const [query, setQuery] = useSearchParams();
  const kind = query.get('kind') ?? '';
  const signals = report ? (kind ? report.signals.filter((signal) => signal.kind === kind) : report.signals) : [];
  function selectKind(value: string) {
    const next = new URLSearchParams(query);
    if (value) next.set('kind', value);
    else next.delete('kind');
    setQuery(next, { preventScrollReset: true });
  }

  return <><PageHeading title="机会雷达" description="从量价异动、跨市场背离和事件线索中筛选值得核对的变化。">
      <Link className="research-ghost-link" to="/workspace/radar">主动预警</Link>
    {initial.archived && <Link className="research-ghost-link" to="/radar">查看最新信号</Link>}
    <Link className="research-ghost-link" to={initial.archived && report ? `/screener?reportId=${encodeURIComponent(report.id)}` : '/screener'}>标的筛选</Link>
  </PageHeading>
    <NewResearchNotice reportId={report?.id} initialId={initial.report?.id} />
    {report ? <div className="research-grid research-grid-wide">
      <Panel title={initial.archived ? '归档信号' : '最新信号'} action={<div className="research-meta">
        <span>{periodLabel[report.period]} · <UtcTime value={report.createdAt} /></span>
        <Link className="text-link" to={reportPath(report.id)}>查看原报告</Link>
      </div>}>
        <div className="research-filter-row">
          <label className="research-field research-filter-select"><span>信号类型</span><select value={kind}
            onChange={(event) => selectKind(event.target.value)}>
            <option value="">全部信号</option>{Object.entries(kinds).map(([id, label]) => <option value={id} key={id}>{label}</option>)}
          </select></label>
          <span className="research-tag" data-tone="quiet">{signals.length} 条信号</span>
        </div>
        <div className="research-feed">
          {signals.length ? <SignalList signals={signals} evidence={report.evidence} reportId={report.id} /> :
            <StatePanel layout="compact" title={kind ? '该类别暂无匹配信号' : '本轮暂无规则信号'}
              actions={kind && <button type="button" className="button-quiet" onClick={() => selectKind('')}>查看全部信号</button>} />}
        </div>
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
          <p className="research-meta"><span>{periodLabel[report.period]} · <UtcTime value={report.createdAt} /></span></p>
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
