import { Link, useLoaderData, useSearchParams } from 'react-router';
import { FixtureBadge, UtcTime } from '../shared/display';
import type { loadEvidence, loadHistory, loadOverview, loadRadar, loadReport } from './api';
import { readOverview, readResearchStatus, writeResearch } from './api';
import type { Evidence, Mark, Period, Report, Signal } from './contract';
import { reportPath } from './researchActions';
import {
  ArchiveForm, ArchivePager, CalendarList, Claims, DataTable, Empty, EventList, EvidenceLinks, EvidenceRow, Feedback, LocalTime, MethodLabel,
  NewResearchNotice, PageHeading, Panel, SourcesTable, ThesisReviewDetails, formatNumber, labelSymbol,
  modelDiagnosticLabel, periodLabel, signed, sourceLabel, useResearchAction,
} from './ui';
import { useVisibleResearch } from './useVisibleResearch';

const kinds: Record<string, string> = {
  price: '量价异动', volume: '成交量', relative: '相对强弱', divergence: '跨市场背离', probability: '隐含概率',
  thesis: '投资逻辑', event: '事件线索', derivative: '衍生品', arbitrage: '盘口价差',
};

function MarkFreshness({ mark }: { mark: Mark }) {
  return <span>{mark.currentStatus ? '当前时效' : '报告时效'} · {sourceLabel[mark.currentStatus ?? mark.status]}</span>;
}

function MarkTime({ mark }: { mark: Mark }) {
  return mark.asOf ? <UtcTime value={mark.asOf} /> : mark.date ?? '—';
}

function Tile({ mark, report }: { mark: Mark; report: Report }) {
  const change = report.changes.find((item) => item.id === mark.id);
  const move = mark.category === 'probability' ? change?.delta ?? null : mark.move;
  const unit = mark.category === 'probability' ? 'pp' : mark.moveUnit;
  return (
    <li className="research-tile">
      <div className="research-tile-top"><span>{mark.name}</span>{mark.source === 'demo' ? <FixtureBadge /> : <span className="research-muted">{sourceLabel[mark.source] ?? mark.source}</span>}</div>
      <div className="research-tile-value"><strong>{formatNumber(mark.value)}</strong><span>{mark.unit}</span></div>
      <div className="research-tile-bottom">
        <span className="research-delta" data-direction={move && move < 0 ? 'down' : move && move > 0 ? 'up' : undefined}>{signed(move, unit)}</span>
        <MarkFreshness mark={mark} />
        <EvidenceLinks ids={[mark.evidenceId]} evidence={report.evidence} reportId={report.id} />
      </div>
      <p className="research-muted">数据时点 <MarkTime mark={mark} /></p>
    </li>
  );
}

function SignalList({ signals, evidence, reportId }: { signals: Signal[]; evidence: Evidence[]; reportId: string }) {
  if (!signals.length) return <p className="research-muted">本轮暂无规则信号。</p>;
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

function CrossMarket({ report }: { report: Report }) {
  const tracked = report.marks.find((mark) => mark.category === 'probability');
  return <Panel title="跨市场关联" action={<Link className="text-link" to="/radar">机会雷达 ↗</Link>}>
    {tracked && <p className="research-note">{tracked.name}，{tracked.liquidity ?? '流动性数据暂缺'}。{tracked.quality === 'indicative' ? '报价仅供参考。' : '报价为盘口中点。'}
      <EvidenceLinks ids={[tracked.evidenceId]} evidence={report.evidence} reportId={report.id} />
    </p>}
    {report.relationships.length > 0 ? <DataTable caption="同日收益相关性" labels={['标的', '样本数', '相关系数', '截至日期']}>
      {report.relationships.map((relation) => <tr key={`${relation.left}-${relation.right}`}>
        <th scope="row">{labelSymbol(relation.left)} / {labelSymbol(relation.right)}</th><td>{relation.observations}</td>
        <td>{formatNumber(relation.correlation)}</td><td>{relation.asOf ?? '—'}</td>
      </tr>)}
    </DataTable> : <p className="research-muted">暂无可对齐的行情样本。</p>}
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
  const probabilitySignals = report.signals.filter((signal) => signal.kind === 'probability');
  return <div className="research-stack">
    <section className="research-lead" aria-labelledby="research-lead-title">
      <div className="research-lead-primary">
        <div className="research-meta"><span>{periodLabel[report.period]}报告</span><MethodLabel method={report.method} />
          {report.model && <span>{report.model}</span>}
          {report.marks.some((mark) => mark.source === 'demo') && <FixtureBadge />}</div>
        <h2 id="research-lead-title">{report.reading.headline}</h2>
        {report.method === 'rules' && report.modelDiagnostic && <p className="research-muted">
          {report.modelDiagnostic.model && <>{report.modelDiagnostic.model} · </>}{modelDiagnosticLabel(report.modelDiagnostic)}
        </p>}
        <Claims items={report.reading.summary} evidence={report.evidence} reportId={report.id} section="summary" />
        {!!report.reading.pendingJudgments?.length && <section className="research-subsection">
          <h3>待验证判断</h3><Claims items={report.reading.pendingJudgments} evidence={report.evidence} reportId={report.id} />
        </section>}
      </div>
      <dl className="research-lead-aside">
        <div><dt>{report.period === 'weekly' ? '周累计状态' : '完整日线状态'}</dt><dd>{report.dailyStatusLabel ?? report.statusLabel}</dd></div>
        {report.period === 'intraday' && <div>
          <dt>{report.freshnessCheckedAt ? '当前盘中' : '报告时盘中'}</dt>
          <dd>{availableIntraday ? `QQQ ${signed(availableIntraday.move)}` : intraday ? '盘中行情已过期' : '暂无可用盘中行情'}</dd>
        </div>}
        <div><dt>研究焦点</dt><dd>{report.focus.length ? report.focus.join(' / ') : '等待有效线索'}</dd></div>
        <div><dt>报告生成</dt><dd><UtcTime value={report.createdAt} /></dd></div>
        {report.freshnessCheckedAt && <div><dt>时效核对</dt><dd><UtcTime value={report.freshnessCheckedAt} /></dd></div>}
      </dl>
    </section>
    {highlights.length > 0 && <ul className="research-tiles" aria-label="主要市场观察">{highlights.map((mark) => <Tile key={mark.id} mark={mark} report={report} />)}</ul>}
    {probabilitySignals.length > 0 && <Panel title="盘口信号">
      <SignalList signals={probabilitySignals} evidence={report.evidence} reportId={report.id} />
    </Panel>}
    <div className="research-grid">
      <Panel title="与上一次研究比较" action={report.previousId && <Link className="text-link" to={`/history/${report.previousId}`}>上次报告 ↗</Link>}>
        {report.changes.length ? <ul className="research-list">{report.changes.slice(0, 8).map((change) => <li className="research-list-item research-row-title" key={change.id}>
          <span>{change.name}</span><span>{signed(change.delta, change.unit)}<EvidenceLinks ids={[change.previousEvidenceId, change.evidenceId]} evidence={report.evidence} reportId={report.id} /></span>
        </li>)}</ul> : <p className="research-muted">{report.previousId ? '本轮暂无同源、可比较的数据变动。' : '首份报告将作为后续比较的基准。'}</p>}
      </Panel>
      <Panel title="下一步核对"><Claims items={report.reading.nextChecks} evidence={report.evidence} reportId={report.id} section="nextChecks" />
        {report.reading.risks.length > 0 && <div className="research-subsection"><h3>风险与不确定性</h3><Claims items={report.reading.risks} evidence={report.evidence} reportId={report.id} /></div>}
      </Panel>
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
      <CrossMarket report={report} />
      <Panel title="经济事件日历" action={<Link className="text-link" to="/macro">宏观数据 ↗</Link>}><CalendarList releases={report.calendar.slice(0, 5)} /></Panel>
    </div>
    <details className="research-details research-extra"><summary>全部行情、来源和研究局限</summary>
      <DataTable caption="本轮全部市场观测" labels={['标的或指标', '最新值', '本期变化', '来源', '数据时点', '时效', '引用']}>
        {report.marks.map((mark) => <tr key={mark.id}><th scope="row">{mark.name}</th><td>{formatNumber(mark.value)} {mark.unit}</td>
          <td>{signed(mark.move, mark.moveUnit)}</td><td>{sourceLabel[mark.source] ?? mark.source}</td>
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
  return <>
    <PageHeading title="市场总览"><Link className="text-link" to="/history">研究历史</Link>
      <button className="research-primary" type="button" disabled={task.busy} onClick={() => void task.execute(async () => {
        await writeResearch('/run', { period });
        await task.refresh();
      }, '报告已更新。')}>{task.busy ? '正在研究…' : '生成研究'}</button>
    </PageHeading>
    <div className="research-periods" role="group" aria-label="研究时段">
      {(Object.entries(periodLabel) as [Period, string][]).map(([value, label]) => <button key={value} type="button"
        aria-pressed={period === value} onClick={() => setQuery({ period: value })}>{label}</button>)}
    </div>
    <Feedback {...task} />
    <NewResearchNotice reportId={report?.id} initialId={initial.report?.id} />
    {report ? <ReportContent report={report} /> : <Empty title={`暂无${periodLabel[period]}报告`}>
      <p>{settings.automatic && !requested ? '启动时会自动生成研究。也可以手动发起。' : '生成研究以刷新行情、新闻和已配置的数据源。'}</p>
    </Empty>}
  </>;
}

export function RadarPage() {
  const initial = useLoaderData<typeof loadRadar>();
  const report = useLatestReport(initial, null);
  const [query, setQuery] = useSearchParams();
  const kind = query.get('kind') ?? '';
  return <><PageHeading title="机会雷达" description="按可复核的规则筛选值得研究的变化。" />
    <NewResearchNotice reportId={report?.id} initialId={initial.report?.id} />
    <label className="research-field research-filter-select"><span>信号类型</span><select value={kind} onChange={(event) => setQuery(event.target.value ? { kind: event.target.value } : {})}>
      <option value="">全部信号</option>{Object.entries(kinds).map(([id, label]) => <option value={id} key={id}>{label}</option>)}
    </select></label>
    {report ? <div className="research-stack"><Panel title="本轮信号" action={<LocalTime value={report.createdAt} />}>
      <SignalList signals={report.signals.filter((signal) => !kind || signal.kind === kind)} evidence={report.evidence} reportId={report.id} />
    </Panel><CrossMarket report={report} /></div> : <Empty title="暂无研究信号"><Link to="/" className="text-link">生成市场研究</Link></Empty>}
  </>;
}

export function HistoryPage() {
  const { items: reports, instruments, theses, monitors, previousCursor, nextCursor } = useLoaderData<typeof loadHistory>();
  return <><PageHeading title="研究历史" />
    <ArchiveForm instruments={instruments} theses={theses} monitors={monitors} />
    {reports.length ? <Panel title="已保存的报告"><ul className="research-list">{reports.map((report) => <li className="research-list-item" key={report.id}>
      <div className="research-row-title"><Link className="text-link" to={`/history/${report.id}`}>{report.headline}</Link><MethodLabel method={report.method} /></div>
      <p className="research-meta">{periodLabel[report.period]} · <UtcTime value={report.createdAt} /></p>
    </li>)}</ul><ArchivePager previousCursor={previousCursor} nextCursor={nextCursor} /></Panel>
      : <Empty title="暂无匹配报告"><Link className="text-link" to="/">前往市场总览</Link></Empty>}
  </>;
}

export function ReportPage() {
  const report = useLoaderData<typeof loadReport>();
  return <><PageHeading title={`${periodLabel[report.period]}研究记录`}><Link className="text-link" to="/history">返回研究历史</Link></PageHeading><ReportContent report={report} archived /></>;
}

export function EvidencePage() {
  const { item, reportId } = useLoaderData<typeof loadEvidence>();
  return <><PageHeading title="研究证据">
    {reportId && <Link className="text-link" to={reportPath(reportId)}>查看原报告</Link>}
    <Link className="text-link" to="/history">研究历史</Link>
  </PageHeading><ul className="research-list"><EvidenceRow item={item} reportId={reportId ?? undefined} /></ul></>;
}
