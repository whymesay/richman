import { useId, useState } from 'react';
import type { PointerEvent, ReactNode } from 'react';
import { Link, useLoaderData, useLocation, useSearchParams } from 'react-router';
import { BrandIcon } from '../shared/brand-icon';
import type { BrandIconName } from '../shared/brand-icon';
import { FixtureBadge, UtcTime } from '../shared/display';
import { PageArt, PageHero } from '../shared/page-art';
import { LoadingSkeleton, StatePanel } from '../shared/states';
import { TableFrame } from '../shared/surfaces';
import { stockPath } from '../stocks/contract';
import type { loadEvidence, loadHistory, loadOverview, loadRadar, loadReport } from './api';
import { readOverview, readResearchStatus, writeResearch } from './api';
import { comparisonPath } from './comparison';
import type { Evidence, Mark, Period, Report, Signal } from './contract';
import { reportPath } from './researchActions';
import {
  ArchiveForm, ArchivePager, CalendarList, Claims, DataTable, EventList, EvidenceLinks, EvidenceRow, Feedback, LocalTime, MethodLabel,
  NewResearchNotice, PageHeading, Panel, SourcesTable, ThesisReviewDetails, archiveClearPath, formatNumber, labelSymbol,
  modelDiagnosticLabel, periodLabel, signed, sourceLabel, useResearchAction,
} from './ui';
import { useVisibleResearch } from './useVisibleResearch';
import './dashboard-brand.css';
import './dashboard.css';

const brandAssetPath = `${import.meta.env.BASE_URL}brand/`;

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
    <BrandIcon name={categoryIcons[category]} size={24} />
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
  if (mark.category === 'macro') return '/macro';
  return null;
}

function MarkFreshness({ mark }: { mark: Mark }) {
  const status = mark.currentStatus ?? mark.status;
  return (
    <span className="research-tile-name">
      <span className={`dash-dot is-${status}`} aria-hidden="true" />
      <span>{mark.currentStatus ? '当前' : '报告'} · {sourceLabel[status] ?? status}</span>
    </span>
  );
}

function MarkTime({ mark }: { mark: Mark }) {
  return mark.asOf ? <UtcTime value={mark.asOf} /> : mark.date ?? '—';
}

function Tile({ mark, report }: { mark: Mark; report: Report }) {
  const contextId = useId();
  const [pressedPointer, setPressedPointer] = useState<number | null>(null);
  const change = report.changes.find((item) => item.id === mark.id);
  const move = mark.category === 'probability' ? change?.delta ?? null : mark.move;
  const unit = mark.category === 'probability' ? 'pp' : mark.moveUnit;
  const direction = move && move < 0 ? 'down' : move && move > 0 ? 'up' : undefined;
  const to = markDestination(mark);
  const identity = <>
    <MarketCategoryIcon category={mark.category} />
    <span className="dash-tile-identity-text">
      <strong className="dash-tile-label">{mark.name}</strong>
      <span className="dash-tile-context" id={contextId}>
        <span className="dash-tile-category">{categoryLabels[mark.category]}</span>
        {mark.source === 'demo' ? <FixtureBadge /> : <span className="dash-tile-source">{sourceLabel[mark.source] ?? mark.source}</span>}
      </span>
    </span>
  </>;
  function releasePress(event: PointerEvent<HTMLLIElement>) {
    if (event.pointerId === pressedPointer) setPressedPointer(null);
  }
  return (
    <li className="research-tile" data-category={mark.category} data-pressed={pressedPointer !== null ? '' : undefined}
      onPointerDown={(event) => {
        if (event.isPrimary && event.pointerType !== 'mouse') setPressedPointer(event.pointerId);
      }}
      onPointerUp={releasePress} onPointerCancel={releasePress} onLostPointerCapture={releasePress}>
      <span className="dash-tile-light" aria-hidden="true" />
      <div className="research-tile-top">
        {to ? <Link className="dash-tile-identity dash-tile-link" to={to} aria-label={mark.name}
          aria-describedby={contextId}>{identity}</Link>
          : <div className="dash-tile-identity">{identity}</div>}
      </div>
      <div className="research-tile-value">
        <div className="research-tile-price">
          <strong>{formatNumber(mark.value)}</strong>{' '}
          <span>{mark.unit}</span>
        </div>
        {move !== null && <span className="research-delta-pill" data-direction={direction}>
          <span className="sr-only">本期变动 </span>
          {direction && <span aria-hidden="true">{direction === 'up' ? '↗' : '↘'}</span>}{signed(move, unit)}
        </span>}
      </div>
      <div className="research-tile-bottom">
        <MarkFreshness mark={mark} />
        <div className="research-tile-meta"><MarkTime mark={mark} />
          <EvidenceLinks ids={[mark.evidenceId]} evidence={report.evidence} reportId={report.id} />
        </div>
      </div>
    </li>
  );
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
                      <div className="dash-asset-cell" data-category={mark.category}>
                        <MarketCategoryIcon category={mark.category} />
                        <div className="dash-tile-identity-text">
                          {to ? <Link className="dash-asset-link" to={to}>{mark.name}</Link> : <span>{mark.name}</span>}
                          <span className="dash-tile-category">{categoryLabels[mark.category]}</span>
                        </div>
                      </div>
                    </th>
                    <td className="table-number">
                      <strong>{formatNumber(mark.value)}</strong> <span className="research-muted">{mark.unit}</span>
                    </td>
                    <td className="table-number">
                      <div className="dash-delta-cell">
                        <span className="research-delta-pill" data-direction={dir}>{signed(move, unit)}</span>
                      </div>
                    </td>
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

function MarketMoves({ report, archived = false }: { report: Report; archived?: boolean }) {
  const headingId = useId();
  const moves = report.marks.flatMap((mark) =>
    mark.moveUnit === 'percent' && mark.move !== null && !mark.id.endsWith(':intraday') &&
      (mark.category === 'equity' || mark.category === 'crypto')
      ? [{ mark, move: mark.move }] : []);
  if (archived && !moves.length) return null;

  const largest = moves.sort((a, b) => Math.abs(b.move) - Math.abs(a.move)).slice(0, 8);
  const extent = Math.max(1, Math.ceil(Math.abs(largest[0]?.move ?? 0)));
  const compare = largest.length > 1;
  const basis = report.period === 'weekly' ? '周累计' : '最近完整日线';
  const samples = largest.filter(({ mark }) => mark.source === 'demo').length;
  const dates = largest.flatMap(({ mark }) => mark.date ? [mark.date] : []).sort();
  const firstDate = dates[0];
  const lastDate = dates.at(-1);

  return <section className="research-panel dash-moves" aria-labelledby={headingId}>
    <div className="research-panel-heading">
      <h2 id={headingId}>市场涨跌</h2>
      <span className="dash-moves-meta">
        <span>{basis}</span>{moves.length > largest.length && ` · 幅度前 ${largest.length} 项`}
        {samples > 0 && <> · {samples === largest.length ? sourceLabel.demo : `含 ${samples} 项样例`}</>}
      </span>
    </div>
    {largest.length ? <div className="dash-moves-plot">
      {compare && <div className="dash-moves-axis" aria-hidden="true">
        <div><span>−{extent}%</span><span>0</span><span>+{extent}%</span></div>
      </div>}
      <ul className="dash-moves-list" role="list">
        {largest.sort((a, b) => b.move - a.move).map(({ mark, move }, index) => {
          const detailId = `${headingId}-mark-${index}`;
          const direction = move > 0 ? 'up' : move < 0 ? 'down' : undefined;
          return <li key={mark.id}>
            <Link className="dash-move-row" to={stockPath(mark.id)} aria-describedby={detailId}>
              <span>{mark.name}</span>
              {compare && <span className="dash-move-track" aria-hidden="true">
                {direction && <span data-direction={direction} style={{ inlineSize: `${Math.abs(move) / extent * 50}%` }} />}
              </span>}
              <span className="dash-move-value">{signed(move)}</span>
            </Link>
            <span className="dash-move-detail dash-moves-meta" id={detailId}>
              <MarkTime mark={mark} /> · {sourceLabel[mark.source] ?? mark.source}
            </span>
          </li>;
        })}
      </ul>
      <p className="dash-moves-dates dash-moves-meta"><span>
        观测日期 {firstDate ?? '—'}{lastDate !== firstDate && ` 至 ${lastDate}`}
      </span></p>
    </div> : <p className="research-muted">暂无可比较的涨跌数据</p>}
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
          const direction = corr === null || corr === 0 ? undefined : corr > 0 ? 'up' : 'down';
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
              <span className="dash-corr-val research-delta" data-direction={direction}>
                {direction === 'up' ? '+' : ''}{formatNumber(corr)}
              </span>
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

function ReportContent({ report, archived = false }: { report: Report; archived?: boolean }) {
  const intraday = report.marks.find((mark) => mark.id === 'XNAS:QQQ:intraday');
  const availableIntraday = intraday && (intraday.currentStatus ?? intraday.status) === 'fresh' ? intraday : undefined;
  const headlineMarks = [availableIntraday ?? report.marks.find((mark) => mark.id === 'XNAS:QQQ') ?? intraday,
    report.marks.find((mark) => mark.id === 'CRYPTO:BTC-USD'),
    report.marks.find((mark) => mark.category === 'probability') ?? report.marks.find((mark) => mark.id === 'DGS10') ?? report.marks.find((mark) => mark.id === 'XNAS:SOXX')];
  const highlights = [...new Map(headlineMarks.filter((mark) => mark !== undefined).map((mark) => [mark.id, mark])).values()];
  if (!highlights.length) highlights.push(...report.marks.slice(0, 3));
  const events = archived ? report.events : report.events.slice(0, 4);
  const theses = archived ? report.theses : report.theses.slice(0, 5);
  const radarPath = `/radar?${new URLSearchParams({ reportId: report.id })}`;
  const probabilitySignals = report.signals.filter((signal) => signal.kind === 'probability');
  const prioritySignals = probabilitySignals.length > 0 ? probabilitySignals : report.signals.slice(0, 3);

  return <div className="research-stack research-report">
    {highlights.length > 0 && <ul className="research-tiles" aria-label="主要市场观察">{highlights.map((mark) => <Tile key={mark.id} mark={mark} report={report} />)}</ul>}
    <section className="research-lead" aria-labelledby="research-lead-title">
      <div className="research-lead-primary">
        <div className={archived ? undefined : 'dashboard-report-heading'}>
          {!archived && <img className="dashboard-report-icon" src={`${brandAssetPath}dashboard-research-v2.webp`} width={48} height={48}
            alt="" loading="lazy" decoding="async" />}
          <div>
            <div className="research-meta">
              <span className="research-tag">{periodLabel[report.period]}研判</span>
              <MethodLabel method={report.method} />
              {report.model && <span>{report.model}</span>}
              {report.marks.some((mark) => mark.source === 'demo') && <FixtureBadge />}
            </div>
            <h2 id="research-lead-title">{report.reading.headline}</h2>
          </div>
        </div>
        {report.method === 'rules' && report.modelDiagnostic && <p className="research-note">
          {report.modelDiagnostic.model && <>{report.modelDiagnostic.model} · </>}{modelDiagnosticLabel(report.modelDiagnostic)}
        </p>}
        <Claims items={report.reading.summary} evidence={report.evidence} reportId={report.id} section="summary" />
        {!!report.reading.pendingJudgments?.length && <section className="research-subsection">
          <h3>待验证判断</h3><Claims items={report.reading.pendingJudgments} evidence={report.evidence} reportId={report.id} />
        </section>}
      </div>
      <aside className="research-lead-aside" aria-label="研究遥测">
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
              {report.focus.length ? (
                <div className="dash-focus-chips">
                  {report.focus.map((item) => <span className="dash-focus-chip" key={item}>{item}</span>)}
                </div>
              ) : '等待有效线索'}
            </dd>
          </div>
          <div className="dash-telemetry-item"><dt>报告生成</dt><dd><UtcTime value={report.createdAt} /></dd></div>
          {report.freshnessCheckedAt && <div className="dash-telemetry-item"><dt>时效核对</dt><dd><UtcTime value={report.freshnessCheckedAt} /></dd></div>}
        </dl>
      </aside>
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
      </div>
      <div className="dash-col">
        {archived && <MarketMoves report={report} archived />}
        <CrossMarket report={report} action={<Link className="text-link" to={radarPath}>机会雷达 ↗</Link>} />
        {prioritySignals.length > 0 && (
          <Panel
            title={probabilitySignals.length > 0 ? '盘口信号' : '重点规则信号'}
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
        <Panel title="经济事件日历" action={<Link className="text-link" to="/macro">宏观数据 ↗</Link>}><CalendarList releases={report.calendar.slice(0, 5)} /></Panel>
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

function useLatestReport(initial: { report: Report | null }, period: Period | null, paused = false) {
  return useVisibleResearch(initial, async (current, options) => {
    const { reportId, freshnessCheckedAt, markStatuses } = await readResearchStatus(period, options);
    if (options.signal?.aborted) return current;
    const { report } = current;
    if (reportId !== (report?.id ?? null)) {
      return { report: reportId === null ? null : await readOverview(period, options) };
    }
    if (!report) return current;
    const marks = report.marks.map((mark) => {
      const currentStatus = markStatuses[mark.id] ?? null;
      return mark.currentStatus === currentStatus ? mark : { ...mark, currentStatus };
    });
    return { report: { ...report, marks, freshnessCheckedAt } };
  }, paused).report;
}

export function OverviewPage() {
  const initial = useLoaderData<typeof loadOverview>();
  const { settings } = initial;
  const [query, setQuery] = useSearchParams();
  const requested = query.get('period') as Period | null;
  const task = useResearchAction();
  const report = useLatestReport(initial, requested, task.busy);
  const period = requested ?? report?.period ?? 'intraday';
  const sampleCount = report?.marks.filter((mark) => mark.source === 'demo').length ?? 0;
  const realCount = (report?.marks.length ?? 0) - sampleCount;
  const freshCount = report?.marks.filter((mark) => mark.source !== 'demo' && (mark.currentStatus ?? mark.status) === 'fresh').length ?? 0;
  return <div className="dashboard-overview">
    <div className="dash-hero">
      <div className="dash-hero-intro">
        <header className="dash-hero-heading">
          <h1 tabIndex={-1}>市场总览</h1>
          <p>跨市场行情、研究信号与可追溯证据</p>
          <button className="research-primary" type="button" aria-busy={task.busy} disabled={task.busy} onClick={() => void task.execute(async () => {
            await writeResearch('/run', { period });
            await task.refresh();
          }, '报告已更新。')}>{task.busy ? '正在研究…' : '生成研究'}</button>
        </header>
        <div className="research-periods" role="group" aria-label="研究时段">
          {(Object.entries(periodLabel) as [Period, string][]).map(([value, label]) => <button key={value} type="button"
            aria-pressed={period === value} onClick={() => setQuery((current) => {
              const next = new URLSearchParams(current);
              next.set('period', value);
              return next;
            }, { preventScrollReset: true })}>{label}</button>)}
        </div>
      </div>
      {report && <MarketMoves report={report} />}
    </div>
    <div className="dash-toolbar">
      {report && <div className="dash-status-strip">
        {realCount > 0 && <span>真实观测可用 {freshCount}/{realCount}</span>}
        {sampleCount > 0 && <span>样例观测 {sampleCount} 项</span>}
        <span>数据源 {report.sources.length}</span>
      </div>}
      <nav className="dash-tools" aria-label="常用研究工具">
        <Link className="text-link" to="/screener">标的筛选</Link>
        <Link className="text-link" to="/workspace">AI 研究工作台</Link>
        <Link className="text-link" to="/history">研究历史</Link>
      </nav>
    </div>
    <Feedback {...task} />
    <NewResearchNotice reportId={report?.id} initialId={initial.report?.id} />
    {report ? <ReportContent report={report} /> : task.busy ? <LoadingSkeleton variant="overview" label="正在生成研究报告…" /> :
      <StatePanel title={`暂无${periodLabel[period]}报告`}
        description={settings.automatic && !requested ? '启动时会自动生成研究，也可以手动发起。' : '生成研究后，这里会显示行情、新闻和研究判断。'} />}
  </div>;
}

export function RadarPage() {
  const initial = useLoaderData<typeof loadRadar>();
  const report = useLatestReport(initial, null, initial.archived);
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
              illustration={<PageArt theme="radar" kind="empty" />}
              actions={kind && <button type="button" className="button-quiet" onClick={() => selectKind('')}>查看全部信号</button>} />}
        </div>
      </Panel>
      <CrossMarket report={report} />
    </div> : <StatePanel title="暂无研究信号" description="生成一份市场报告后，可在这里查看已触发的规则信号。"
      illustration={<PageArt theme="radar" kind="empty" />}
      actions={<Link to="/" className="research-ghost-link">前往市场总览</Link>} />}
  </>;
}

export function HistoryPage() {
  const { items: reports, instruments, theses, monitors, previousCursor, nextCursor } = useLoaderData<typeof loadHistory>();
  const [query] = useSearchParams();
  const filtered = ['start', 'end', 'instrument', 'thesis', 'task', 'cursor'].some((key) => Boolean(query.get(key)));
  const countLabel = `本页 ${reports.length} 份`;
  return <><PageHero theme="history" title="研究历史" description="按日期、标的、主题或任务查找归档，并重新打开报告当时的证据。" />
    <div className="research-stack">
      <Panel title="筛选报告"><ArchiveForm instruments={instruments} theses={theses} monitors={monitors} /></Panel>
      <Panel title="已保存的报告" headingId="archive-reports-heading" action={!(previousCursor || nextCursor) &&
        <span className="research-tag" data-tone="quiet">{countLabel}</span>}>
        {reports.length ? <div className="research-feed"><ol className="research-list">{reports.map((report) => <li className="research-list-item" key={report.id}>
          <div className="research-row-title">
            <h3><Link className="text-link" to={reportPath(report.id)} state={{ historySearch: query.toString() }}>{report.headline}</Link></h3><MethodLabel method={report.method} />
          </div>
          <p className="research-meta"><span>{periodLabel[report.period]} · <UtcTime value={report.createdAt} /></span></p>
        </li>)}</ol></div> : <StatePanel layout="compact" illustration={<PageArt theme="history" kind="empty" />}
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
