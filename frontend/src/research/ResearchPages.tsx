import { QuoteDisplaySetting } from '../shared/QuoteDisplay';
import { formatPrice } from '../shared/price';
import { useEffect, useRef, useState } from 'react';
import type { FormEvent } from 'react';
import {
  ArrowUpRight, BellRing, Bot, CalendarDays, ChartNoAxesCombined, CircleDot, History, KeyRound, Landmark,
  Layers, Newspaper, Plus, Send, Server, SlidersHorizontal, Timer, ToggleRight, TrendingUpDown,
} from 'lucide-react';
import { Form, Link, useActionData, useLoaderData, useLocation, useNavigate, useNavigation, useSearchParams } from 'react-router';
import { readMarketDetail } from '../prediction-markets/api';
import { canTrackMarket, marketDetailPath } from '../prediction-markets/contract';
import type { MarketDetail } from '../prediction-markets/contract';
import { DateInput } from '../shared/date-field';
import { UtcTime, safeSourceUrl } from '../shared/display';
import { PageHeading } from '../shared/page-heading';
import { WatchlistPanel } from './WatchlistPanel';
import { LoadingSkeleton, StatePanel } from '../shared/states';
import { Notice } from '../shared/surfaces';
import type { Instrument } from '../stocks/contract';
import type { loadEvents, loadInstrumentSettings, loadMacro, loadMonitors, loadSettings, loadTheses, loadWorkspace } from './api';
import type { submitWorkspace } from './agents/api';
import { readMacroPage, readResearch, readTasks, syncCpi, writeResearch } from './api';
import { WorkspaceDates } from './WorkspaceDates';
import { AnswerList } from './AnswerHistory';
import { MacroCalendar, MacroDetailsButton, MacroExplorer } from './MacroExplorer';
import { RefreshReport } from './boards/RefreshReport';
import { CredentialEditor } from './CredentialEditor';
import { DeploymentReference, IntegrationEditor } from './IntegrationEditor';
import './settings.css';
import './workspace.css';
import { FeedRoutes } from './FeedRoutes';
import { AlphaPilotHistory } from './AlphaPilotHistory';
import { EventFeed } from './EventFeed';
import type {
  CalendarSubscription, CounterEvidenceDecision, CpiSync, Evidence, FinancialEvent, Hypothesis, MacroSeries,
  Monitor, MonitorDraft, Period,
  Report, Stance, Thesis, ThesisDraft, ThesisEvidence, ThesisStatus, Trigger, WorkspaceResult,
} from './contract';
import { fredProvider, getMacroSource, hasMacroProvider, macroSeries, macroStatusLabel, macroUnit } from './macroSources';
import { citedInstruments, claimPath, correlationDraft, dispositionLabel, eventDraftPath, reportPath, thesisPath } from './researchActions';
import { AgentQueuePanel, AgentTaskAnswer } from './AgentTasks';
import { MonitorPreview } from './MonitorPreview';
import { useWorkspaceEvidence } from './WorkspaceEvidence';
import {
  ArchiveForm, ArchivePager, ArchivedClaim, Claims, CounterEvidenceActions, DataTable, EvidenceLinks,
  Feedback, InstrumentOptions, MethodLabel, NewResearchNotice, Panel, SourcesTable,
  ThesisReviewDetails, archiveClearPath, formatNumber, periodLabel, sourceLabel, thesisLabel, triggerLabel,
  useResearchAction,
} from './ui';
import { RefreshNotice, usePageRefresh } from '../shared/pageRefresh';

const splitLines = (value: string) => value.split(/[\n,，]/).map((line) => line.trim()).filter(Boolean);
const statusOptions = Object.entries(thesisLabel).map(([value, label]) => <option value={value} key={value}>{label}</option>);
const emptyHypothesis: Hypothesis = { text: '', status: 'watch', indicators: [], invalidation: [], nextCheck: null };
const emptyThesis: ThesisDraft = { title: '', description: null, keywords: [], instruments: [], hypotheses: [emptyHypothesis],
  status: 'watch', evidence: [], updateNote: null };
const stanceLabel: Record<Stance, string> = { support: '支持证据', oppose: '反对证据', unclassified: '待核对' };
const emptyMonitor: MonitorDraft = { name: '', prompt: null, trigger: 'interval', period: 'intraday', intervalMinutes: 240, instruments: [],
  conditionId: null, probabilityOutcome: 'Yes', thresholdPp: 8, thesisId: null, notify: false, enabled: true };
const runReason: Record<string, string> = {
  probability_upstream_unavailable: '盘口上游暂时不可用',
  probability_baseline_initialized: '首次建立盘口基线',
  probability_below_threshold: '盘口变动未达阈值',
  probability_window_already_alerted: '本轮盘口变化已提醒',
  probability_market_closed: '合约已关闭或到期',
  probability_unavailable: '暂无合格盘口',
  no_new_signal: '本轮暂无新信号', run_interrupted: '服务中断', research_failed: '研究执行失败',
  outside_market_session: '已错过交易时段，跳过本次检查',
};
const deliveryLabel = { pending: '待发送', sent: '已送达', retry: '待重试' };

export function IntelligencePage() {
  const { items: events, instruments, theses, monitors, previousCursor, nextCursor } = useLoaderData<typeof loadEvents>();
  const [query] = useSearchParams();
  const filtered = [...query].some(([name, value]) => name !== 'limit' && name !== 'cursor' && Boolean(value));
  const countLabel = `本页 ${events.length} 条`;
  return <><PageHeading title="情报中心" description="按发布时间排列。点击标题查看原文，展开事件核对证据与影响。">
    <Link className="secondary-button" to="/intelligence/news"><Newspaper size={16} aria-hidden="true" />新闻档案</Link>
  </PageHeading>
    <div className="research-grid intelligence-layout">
      <Panel title="筛选情报">
        <ArchiveForm instruments={instruments} theses={theses} monitors={monitors} eventFilters />
      </Panel>
      <Panel title="归并事件" headingId="archive-events-heading" action={
        <span className="research-tag" data-tone="quiet">{countLabel}</span>}>
        {events.length ? <EventFeed events={events} /> :
          <StatePanel layout="compact" title={filtered ? '暂无匹配情报' : '暂无已归档情报'}
            description={filtered ? '可以缩短关键词或清除筛选，再查看归档事件。' : '研究任务采集到相关事件后，会收录在这里。'}
            actions={filtered && <Link className="secondary-button" to={archiveClearPath(query)}>清除筛选</Link>} />}
        <ArchivePager previousCursor={previousCursor} nextCursor={nextCursor} countLabel={countLabel} resultsHeading="archive-events-heading" />
      </Panel>
    </div>
  </>;
}

function thesisEvidenceKey(item: ThesisEvidence) {
  return JSON.stringify([item.evidenceId, item.reportId ?? null]);
}

function ThesisEditor({ thesis, initial, instruments, evidence, latest, decision, cancelTo }: {
  thesis?: Thesis; initial: ThesisDraft; instruments: Instrument[]; evidence: Evidence[]; latest: Report | null;
  decision?: CounterEvidenceDecision; cancelTo?: string;
}) {
  const [hypotheses, setHypotheses] = useState(initial.hypotheses.length);
  const [fixedEvidence, setFixedEvidence] = useState(initial.evidence);
  const task = useResearchAction();
  const navigate = useNavigate();
  function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const data = new FormData(event.currentTarget);
    const value = (name: string) => String(data.get(name) ?? '').trim();
    const terms = (name: string, original: string[]) => value(name) === original.join('，') ? original : splitLines(value(name));
    const candidate = value('candidate');
    const candidateReportId = latest?.evidence.some((item) => item.id === candidate) ? latest.id : undefined;
    const draft: ThesisDraft = {
      title: value('title'), description: value('description') || null, keywords: terms('keywords', initial.keywords),
      instruments: data.getAll('instruments').map(String), status: value('status') as ThesisStatus,
      hypotheses: Array.from({ length: hypotheses }, (_, index) => {
        const original = initial.hypotheses[index] ?? emptyHypothesis;
        return { text: value(`hypothesis-${index}`), status: value(`status-${index}`) as ThesisStatus,
          indicators: terms(`indicators-${index}`, original.indicators), invalidation: terms(`invalidation-${index}`, original.invalidation),
          nextCheck: value(`next-${index}`) || null };
      }),
      evidence: candidate ? [...fixedEvidence, { evidenceId: candidate, reportId: candidateReportId,
        stance: value('stance') as Stance, note: value('note') || null }] : fixedEvidence,
      updateNote: value('updateNote') || null,
    };
    void task.execute(async () => {
      const result = thesis ? await writeResearch<Thesis>(`/theses/${encodeURIComponent(thesis.id)}`,
        { ...draft, revision: thesis.revision, counterEvidenceDecision: decision }, 'PUT') : await writeResearch<Thesis>('/theses', draft);
      if (!thesis || cancelTo) await navigate(thesisPath(result.id), { replace: !!cancelTo });
      else await task.refresh();
    }, '主题与研究版本已保存。');
  }
  return <form className="research-form" onSubmit={submit} onChange={task.clearProblem}>
    <div className="research-fields"><label className="research-field"><span>主题名称</span><input name="title" required maxLength={240} defaultValue={initial.title} placeholder="例如：存储芯片周期" /></label>
      <label className="research-field"><span>研究状态</span><select name="status" defaultValue={initial.status}>{statusOptions}</select></label></div>
    <label className="research-field"><span>研究说明</span><textarea name="description" maxLength={240} defaultValue={initial.description ?? ''} /></label>
    <div className="research-fields"><label className="research-field"><span>匹配关键词（逗号分隔）</span><input name="keywords" defaultValue={initial.keywords.join('，')} placeholder="HBM，DRAM，库存" /></label>
      <label className="research-field"><span>关联标的（可多选）</span><select name="instruments" multiple size={5} defaultValue={initial.instruments}><InstrumentOptions items={instruments} /></select></label></div>
    {Array.from({ length: hypotheses }, (_, index) => {
      const hypothesis = initial.hypotheses[index] ?? emptyHypothesis;
      return <fieldset className="research-fieldset" key={index}><legend>假设 {index + 1}</legend>
        <div className="research-fields"><label className="research-field"><span>核心假设</span><input name={`hypothesis-${index}`} defaultValue={hypothesis.text} required maxLength={240} /></label>
          <label className="research-field"><span>验证状态</span><select name={`status-${index}`} defaultValue={hypothesis.status}>{statusOptions}</select></label>
          <label className="research-field"><span>跟踪指标（逗号分隔）</span><input name={`indicators-${index}`} defaultValue={hypothesis.indicators.join('，')} /></label>
          <label className="research-field"><span>失效条件（逗号分隔）</span><input name={`invalidation-${index}`} defaultValue={hypothesis.invalidation.join('，')} /></label></div>
        <label className="research-field"><span>下一步验证</span><input name={`next-${index}`} defaultValue={hypothesis.nextCheck ?? ''} maxLength={240} /></label>
      </fieldset>;
    })}
    <div className="research-actions">
      <button className="secondary-button" type="button" disabled={hypotheses >= 12} onClick={() => setHypotheses((count) => count + 1)}>添加假设</button>
      {hypotheses > 1 && <button className="secondary-button" type="button" onClick={() => setHypotheses((count) => count - 1)}>移除最后一项</button>}
    </div>
    {fixedEvidence.length > 0 && <fieldset className="research-fieldset"><legend>关联证据</legend>
      <ul className="research-list">{fixedEvidence.map((item) => <li className="research-list-item research-row-title" key={thesisEvidenceKey(item)}>
        <span>{stanceLabel[item.stance]} {evidence.find((entry) => entry.id === item.evidenceId)?.title ?? ''} {item.note ?? ''}
          <EvidenceLinks ids={[item.evidenceId]} evidence={evidence} reportId={item.reportId ?? undefined} /></span>
        <button className="secondary-button" type="button" onClick={() => setFixedEvidence((items) => items.filter((entry) => entry !== item))}>移除引用</button>
      </li>)}</ul>
    </fieldset>}
    {evidence.length > 0 && <fieldset className="research-fieldset"><legend>添加证据</legend>
      <div className="research-fields"><label className="research-field"><span>研究证据</span><select name="candidate"><option value="">请选择</option>
        {evidence.filter((item) => !fixedEvidence.some((entry) => entry.evidenceId === item.id)).slice(0, 100).map((item) => <option value={item.id} key={item.id}>{item.title}</option>)}</select></label>
        <label className="research-field"><span>证据立场</span><select name="stance"><option value="unclassified">待核对</option><option value="support">支持</option><option value="oppose">反对</option></select></label></div>
      <label className="research-field"><span>核对备注</span><input name="note" maxLength={240} /></label>
    </fieldset>}
    <label className="research-field"><span>本次修订说明</span><input name="updateNote" maxLength={240} defaultValue={initial.updateNote ?? ''} /></label>
    <div className="research-actions"><button className="research-primary" type="submit" aria-busy={task.busy} disabled={task.busy}>
      {task.busy ? '正在保存…' : cancelTo ? '确认保存主题修订' : '保存主题'}</button>
      {cancelTo && !task.busy && <Link className="text-link" to={cancelTo} replace>取消草稿</Link>}
    </div>
    <Feedback {...task} />
  </form>;
}

function eventThesisDraft(event: FinancialEvent, reportId: string | undefined, current?: Thesis): ThesisDraft {
  const title = event.title.trim().slice(0, 240);
  const freshAnalysis = event.analysis && !event.analysisPending;
  const initial: ThesisDraft = current ?? { ...emptyThesis, title,
    description: freshAnalysis ? event.reasoning.trim().slice(0, 240) || null : null,
    keywords: event.topics.slice(0, 16), hypotheses: [{ ...emptyHypothesis,
      text: freshAnalysis ? event.expectation.trim().slice(0, 240) || title : title,
      nextCheck: event.nextCheck.trim().slice(0, 240) || null }] };
  const references = new Map(initial.evidence.map((item) => [thesisEvidenceKey(item), item]));
  for (const { id: evidenceId } of event.evidence) {
    const item: ThesisEvidence = { evidenceId, reportId, stance: 'unclassified', note: null };
    const key = thesisEvidenceKey(item);
    if (!references.has(key)) references.set(key, item);
  }
  return { ...initial, evidence: [...references.values()],
    instruments: [...new Set([...initial.instruments, ...event.instruments])], updateNote: `加入情报「${title}」`.slice(0, 240) };
}

function counterThesisDraft(thesis: Thesis, source: NonNullable<Awaited<ReturnType<typeof loadTheses>>['counterDraft']>): ThesisDraft | null {
  const { decision, match, hypothesis, label, report } = source;
  const { hypothesisIndex } = decision.source;
  const current = thesis.hypotheses[hypothesisIndex];
  if (current?.text !== hypothesis.text || !current.invalidation.includes(match.text)) return null;
  const initial = { ...thesis, updateNote: `${label}「${match.text}」`.slice(0, 240) };
  if (decision.disposition !== 'confirmed') return initial;
  const references = new Map(thesis.evidence.map((item) => [thesisEvidenceKey(item), item]));
  for (const evidenceId of match.evidenceIds) {
    const item: ThesisEvidence = { evidenceId, reportId: report.id, stance: 'oppose', note: null };
    references.set(thesisEvidenceKey(item), item);
  }
  return { ...initial, hypotheses: thesis.hypotheses.map((item, index) => index === hypothesisIndex && item.status !== 'invalidated'
    ? { ...item, status: 'challenged' } : item), evidence: [...references.values()] };
}

function CounterEvidenceHistory({ thesis }: { thesis: Thesis }) {
  return <Panel title="反证处置记录"><ul className="research-list">{thesis.counterEvidenceDecisions.map(({ source, disposition, match, hypothesisText }) => (
    <li className="research-list-item" key={`${source.reportId}-${source.hypothesisIndex}-${source.matchIndex}`}>
      <div className="research-row-title"><strong>{dispositionLabel[disposition]}</strong>
        <Link className="text-link" to={`${reportPath(source.reportId)}#thesis-${thesis.id}`}>查看原报告</Link></div>
      <p>{hypothesisText} · {match.text}<EvidenceLinks ids={match.evidenceIds} reportId={source.reportId} /></p>
      {disposition === 'deferred' && <CounterEvidenceActions thesisId={thesis.id} source={source} dispositions={['confirmed', 'dismissed']} />}
    </li>
  ))}</ul></Panel>;
}

export function ThesisPage() {
  const { theses, instruments, latest, selected, revisions, events, eventDraft, counterDraft } = useLoaderData<typeof loadTheses>();
  const [query] = useSearchParams();
  const isNew = query.has('new');
  const review = latest?.theses.find((item) => item.thesisId === selected?.id);
  const sourceEvidence = eventDraft?.event.evidence ?? counterDraft?.report.evidence ?? [];
  const evidence = [...new Map([...events.flatMap((event) => event.evidence), ...(latest?.evidence ?? []), ...sourceEvidence]
    .map((item) => [item.id, item])).values()];
  const initial = counterDraft && selected ? counterThesisDraft(selected, counterDraft)
    : eventDraft ? eventThesisDraft(eventDraft.event, eventDraft.reportId, selected) : selected ?? emptyThesis;
  const eventPath = eventDraft?.reportId ? `${reportPath(eventDraft.reportId)}#event-${eventDraft.event.id}` : '/intelligence';
  const cancelTo = counterDraft && selected ? thesisPath(selected.id) : eventDraft ? eventPath : undefined;
  const title = counterDraft ? `反证处置草稿 · ${counterDraft.label}` : eventDraft ? '情报入题草稿' : selected?.title ?? '新建主题';
  return <><PageHeading title="投资主题" description="记录投资假设和失效条件，持续核对支持与反对证据。">
    <Link className="research-primary" to="/thesis?new=1">新建主题</Link>
  </PageHeading>
    <div className="research-grid research-grid-sidebar">
      <Panel title={eventDraft ? '选择加入的主题' : '跟踪列表'}
        action={<span className="research-tag" data-tone="quiet">{theses.length} 个主题</span>}>
        {eventDraft && <p className="research-note"><Link className="text-link" to={eventDraftPath(eventDraft.event.id, eventDraft.reportId)}>从这条情报新建主题</Link></p>}
        {theses.length ? <ul className="research-list research-index-list">{theses.map((thesis) => <li key={thesis.id}>
          <Link className="research-index-link" aria-current={selected?.id === thesis.id ? 'page' : undefined}
            to={eventDraft ? eventDraftPath(eventDraft.event.id, eventDraft.reportId, thesis.id) : thesisPath(thesis.id)}>
            <span>{thesis.title}</span><span className="research-tag" data-tone={thesis.status === 'invalidated' ? 'danger' : thesis.status === 'challenged' ? 'warn' : 'quiet'}>
              {thesisLabel[thesis.status]}
            </span>
          </Link>
        </li>)}</ul> : <StatePanel layout="compact" title="尚未添加主题" />}
      </Panel>
      <div className="research-stack">
        {(eventDraft || counterDraft || selected || isNew) && <Panel title={title}>
          {eventDraft && <div className="research-origin"><p>{eventDraft.event.title}
            <EvidenceLinks ids={eventDraft.event.evidence.map((item) => item.id)} evidence={eventDraft.event.evidence} reportId={eventDraft.reportId} /></p>
            <Link className="text-link" to={eventPath}>{eventDraft.reportId ? '查看原报告中的情报' : '查看情报中心'}</Link></div>}
          {counterDraft && <div className="research-origin"><p>{counterDraft.hypothesis.text}</p>
            <p>失效条件「{counterDraft.match.text}」<EvidenceLinks ids={counterDraft.match.evidenceIds} evidence={sourceEvidence} reportId={counterDraft.report.id} /></p>
            <Link className="text-link" to={`${reportPath(counterDraft.report.id)}#thesis-${selected?.id}`}>查看原报告</Link></div>}
          {initial ? <ThesisEditor key={JSON.stringify([selected?.revision, query.toString()])} thesis={selected} initial={initial} instruments={instruments}
            evidence={evidence} latest={latest} decision={counterDraft?.decision} cancelTo={cancelTo} /> : <>
            <Notice tone="warning" announce="polite">原假设或失效条件已更新，请核对当前修订。</Notice>
            <Link className="text-link" to={cancelTo ?? '/thesis'} replace>返回当前主题</Link>
          </>}
        </Panel>}
        {selected && <Panel title="研究进展">
          {review ? <ThesisReviewDetails review={review} evidence={latest?.evidence ?? []} reportId={latest?.id} /> : <p>生成下一轮研究后，将匹配本主题相关的新材料。</p>}
          <Link className="text-link" to={`/intelligence?thesis=${encodeURIComponent(selected.id)}`}>打开主题情报</Link>
        </Panel>}
        {!selected && !isNew && !eventDraft && <StatePanel layout="panel" title="选择主题或建立新研究"
          description="先写下要验证的判断，或从情报中心选择一条事件加入主题。"
          actions={<Link className="secondary-button" to="/intelligence">前往情报中心</Link>} />}
        {!!selected?.counterEvidenceDecisions?.length && <CounterEvidenceHistory thesis={selected} />}
        {revisions.length > 0 && <Panel title="修订时间线"><ol className="research-list">{revisions.map((version) => <li className="research-list-item" key={version.revision}>
          <details className="research-details"><summary>版本 {version.revision} · <UtcTime value={version.updatedAt} /> · {thesisLabel[version.status]}</summary>
            <p>{version.updateNote ?? version.description}</p>
            <ul className="research-claims">{version.hypotheses.map((hypothesis, index) => <li key={index}>{hypothesis.text} · {thesisLabel[hypothesis.status]}
              {hypothesis.nextCheck && ` · ${hypothesis.nextCheck}`}</li>)}</ul>
            {version.evidence.map((item) => <EvidenceLinks key={thesisEvidenceKey(item)} ids={[item.evidenceId]} evidence={evidence} reportId={item.reportId ?? undefined} />)}
          </details>
        </li>)}</ol></Panel>}
      </div>
    </div>
  </>;
}

const probabilityModeLabel = { adjacent: '相邻两次报价', rolling_hour: '滚动一小时累计变化' } as const;

function MonitorEditor({ draft, instruments, theses, market, onSaved, onCancel }: {
  draft: MonitorDraft | Monitor; instruments: Instrument[]; theses: Thesis[]; market?: MarketDetail | null;
  onSaved: () => void | Promise<void>; onCancel: () => void;
}) {
  const task = useResearchAction();
  const tracking = draft.polymarketTracking;
  const [trigger, setTrigger] = useState(draft.trigger);
  const [period, setPeriod] = useState(draft.period);
  const [interval, setIntervalText] = useState(String(draft.intervalMinutes));
  const [enabled, setEnabled] = useState(draft.enabled);
  const repeated = ['interval', 'probability', 'signal', 'intraday'].includes(trigger);
  const [mode, setMode] = useState(tracking?.mode ?? 'adjacent');
  const limit = tracking && mode === 'rolling_hour' ? 60 : trigger === 'intraday' ? 390 : 10080;
  const [withAssociation, setWithAssociation] = useState(draft.instruments.length > 0);
  const [outcome, setOutcome] = useState(draft.probabilityOutcome);
  const [loadedOutcomes, setLoadedOutcomes] = useState<string[] | null>(null);
  const lookupCondition = tracking && !market ? draft.conditionId : null;
  const outcomeOptions = tracking
    ? [...new Set([...(market?.outcomeLabels ?? loadedOutcomes ?? []), draft.probabilityOutcome])]
    : ['Yes', 'No'];

  useEffect(() => {
    if (!lookupCondition) return;
    const controller = new AbortController();
    void readMarketDetail(lookupCondition, controller.signal).then((detail) => {
      if (!controller.signal.aborted) setLoadedOutcomes(detail.outcomeLabels);
    }).catch(() => {
      if (!controller.signal.aborted) setLoadedOutcomes([]);
    });
    return () => controller.abort();
  }, [lookupCondition]);

  function save(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const data = new FormData(event.currentTarget);
    const request: MonitorDraft = {
      name: String(data.get('name')), prompt: String(data.get('taskPrompt') ?? '').trim() || null,
      trigger, period,
      intervalMinutes: Number(data.get('intervalMinutes') ?? draft.intervalMinutes), instruments: data.getAll('instruments').map(String),
      conditionId: String(data.get('conditionId') ?? '').trim() || null,
      probabilityOutcome: trigger === 'probability' ? outcome : 'Yes',
      thresholdPp: Number(data.get('thresholdPp') ?? 8), thesisId: String(data.get('thesisId') ?? '') || null,
      enabled: data.has('enabled'), notify: data.has('notify'), sourceClaim: draft.sourceClaim,
    };
    if (tracking) {
      request.polymarketTracking = { mode, marketEndUtc: tracking.marketEndUtc ?? null,
        associationReason: String(data.get('associationReason') ?? '').trim() || null };
    }
    void task.execute(async () => {
      if ('id' in draft) await writeResearch(`/monitors/${draft.id}`, { ...request, revision: draft.revision }, 'PUT');
      else await writeResearch('/monitors', request);
      await onSaved();
      await task.refresh();
    });
  }
  return <form className="research-form" onSubmit={save} onChange={task.clearProblem}>
    <div className="research-fields">
      <label className="research-field"><span>任务名称</span><input name="name" required maxLength={240} defaultValue={draft.name} /></label>
      <label className="research-field"><span>触发方式</span><select value={trigger} disabled={!!tracking} onChange={(event) => {
        const value = event.target.value as Trigger;
        setTrigger(value);
        if (value === 'intraday' || value === 'premarket' || value === 'close' || value === 'weekly') setPeriod(value);
      }}>
        {Object.entries(triggerLabel).map(([value, label]) => <option value={value} key={value}>{label}</option>)}</select></label>
      <label className="research-field"><span>报告类型</span><select name="period" value={period} onChange={event => setPeriod(event.target.value as Period)}>
        {Object.entries(periodLabel).map(([value, label]) => <option value={value} key={value}>{label}</option>)}</select></label>
      {repeated && <label className="research-field"><span>检查间隔（分钟）</span>
        <input name="intervalMinutes" type="number" min={15} max={limit} value={interval} onChange={event => setIntervalText(event.target.value)} required />
      </label>}
      {!tracking && <label className="research-field"><span>标的（可多选）</span><select name="instruments" multiple size={4} defaultValue={draft.instruments}><InstrumentOptions items={instruments} /></select></label>}
      <label className="research-field"><span>关联主题</span><select name="thesisId" defaultValue={draft.thesisId ?? ''}><option value="">未关联</option>
        {theses.map((thesis) => <option key={thesis.id} value={thesis.id}>{thesis.title}</option>)}</select></label>
    </div>
    {trigger !== 'probability' && <MonitorPreview key={trigger + interval} trigger={trigger}
      minutes={repeated ? Number(interval) : draft.intervalMinutes} enabled={enabled} />}
    <label className="research-field"><span>跟踪要求</span><textarea name="taskPrompt" maxLength={240} defaultValue={draft.prompt ?? ''} /></label>
    {trigger === 'probability' && <fieldset className="research-fieldset"><legend>预测市场观察</legend>
      <label className="research-field"><span>Polymarket 条件 ID</span><input name="conditionId" pattern="0x[0-9a-fA-F]{64}" required
        defaultValue={draft.conditionId ?? ''} readOnly={!!tracking} spellCheck={false} autoCapitalize="none" placeholder="0x…"
        aria-describedby={tracking ? undefined : 'monitor-condition-help'} /></label>
      {!tracking && <p className="research-meta" id="monitor-condition-help">输入以 0x 开头的 64 位十六进制条件 ID，可从 Polymarket 市场详情复制。</p>}
      {tracking && !market && <p className="research-meta"><span>合约结束时间 <UtcTime value={tracking.marketEndUtc ?? null} /></span></p>}
      <div className="research-fields">
        <label className="research-field"><span>跟踪结果</span><select name="probabilityOutcome" value={outcome} onChange={(event) => setOutcome(event.target.value)}>
          {outcomeOptions.map((label) => <option key={label}>{label}</option>)}</select></label>
        <label className="research-field"><span>变动阈值（百分点）</span><input name="thresholdPp" type="number" inputMode="decimal" min="0.1" max="100" step="0.1" required defaultValue={draft.thresholdPp} /></label>
      </div>
      {loadedOutcomes?.length === 0 && <Notice tone="warning" announce="polite">合约结果暂无法刷新，表单保留已保存的结果。</Notice>}
      {tracking && <label className="research-field"><span>变动比较方式</span><select value={mode} onChange={(event) => setMode(event.target.value as keyof typeof probabilityModeLabel)}>
        {Object.entries(probabilityModeLabel).map(([value, label]) => <option key={value} value={value}>{label}</option>)}</select></label>}
      {tracking && mode === 'rolling_hour' && <p className="research-muted">与最近一小时内最早的合格报价比较。可填写 15 至 60 分钟，后端按不超过 30 分钟的间隔安排采样。</p>}
    </fieldset>}
    {tracking && <fieldset className="research-fieldset"><legend>关注标的</legend>
      <div className="research-actions">
        <label><input type="radio" name="trackingScope" checked={!withAssociation} onChange={() => setWithAssociation(false)} /> 仅跟踪合约</label>
        <label><input type="radio" name="trackingScope" checked={withAssociation} onChange={() => setWithAssociation(true)} /> 关联标的</label>
      </div>
      <div hidden={!withAssociation}>
        <div className="research-form">
          <label className="research-field"><span>标的（可多选）</span><select name="instruments" multiple size={4} required disabled={!withAssociation}
            defaultValue={draft.instruments}><InstrumentOptions items={instruments} /></select></label>
          <label className="research-field"><span>关联依据（保存时确认）</span><textarea name="associationReason" rows={2} maxLength={240} required
            disabled={!withAssociation} defaultValue={tracking.associationReason ?? ''} /></label>
        </div>
      </div>
    </fieldset>}
    <div className="research-actions"><label><input type="checkbox" name="enabled" checked={enabled} onChange={event => setEnabled(event.target.checked)} /> 启用自动执行</label>
      <label><input type="checkbox" name="notify" defaultChecked={draft.notify} /> 有信号时发送通知</label></div>
    <div className="research-actions"><button type="submit" className="research-primary" aria-busy={task.busy} disabled={task.busy}>
      {task.busy ? '正在保存任务…' : draft.sourceClaim && !('id' in draft) ? '确认保存监控' : '保存任务'}</button>
      <button type="button" className="secondary-button" disabled={task.busy} onClick={onCancel}>取消草稿</button></div><Feedback {...task} />
  </form>;
}

export function AgentsPage() {
  const { tasks: initial, instruments, theses, settings, source, market, agentMonitor } = useLoaderData<typeof loadMonitors>();
  const [draft, setDraft] = useState<MonitorDraft | Monitor | null>(null);
  const editor = useRef<HTMLDivElement>(null);
  const [version, setVersion] = useState(0);
  const [saved, setSaved] = useState(false);
  const navigate = useNavigate();
  const { state } = useLocation();
  const sourceDraft: MonitorDraft | null = source ? { ...emptyMonitor, name: `跟踪 ${source.claim.text}`.slice(0, 80),
    prompt: source.claim.text.slice(0, 240), instruments: citedInstruments(source.report.evidence, source.claim.evidenceIds).slice(0, 12),
    sourceClaim: source.reference } : market ? { ...emptyMonitor, name: market.question.slice(0, 240),
    trigger: 'probability', intervalMinutes: 15, conditionId: market.conditionId,
    probabilityOutcome: market.outcomeLabels.find((label) => label.toLowerCase() === 'yes') ?? market.outcomeLabels[0],
    polymarketTracking: { marketEndUtc: market.marketEndUtc } } : null;
  const origin = source ? claimPath(source.reference) : market ? marketDetailPath(market.conditionId) : null;
  const action = useResearchAction();
  const [runId, setRunId] = useState<string | null>(null);
  const planning = action.busy && runId === null;
  const refresh = usePageRefresh(initial, (current, signal) => readTasks({ signal, cache: 'no-store' }, current), action.busy ? 0 : 5_000);
  const { monitors, runs, reports, report } = refresh.data;
  const monitorNames = new Map(monitors.map(({ id, name }) => [id, name]));
  const latestReportId = runs.find((run) => run.status === 'completed')?.id;
  const initialReportId = initial.runs.find((run) => run.status === 'completed')?.id;
  function startEdit(item: MonitorDraft | Monitor) {
    setSaved(false);
    setDraft(item);
    setVersion((counter) => counter + 1);
  }
  useEffect(() => {
    if (!draft) return;
    editor.current?.querySelector<HTMLInputElement>('input[name="name"]')?.focus({ preventScroll: true });
    editor.current?.scrollIntoView({ block: 'start' });
  }, [draft, version]);
  return <><PageHeading title="自动研究任务" description="查看自主分析和市场报告的结论，管理跟踪任务。">
    <Link className="research-ghost-link" to="/alerts">提醒中心</Link>
    <span className="research-tag" data-tone={settings.automatic ? undefined : 'quiet'}>
      后台调度{settings.automatic ? '运行中' : '已暂停 · 仍可手动运行'}
    </span>
    <Link className="text-link" to="/settings?section=features">调度设置</Link>
  </PageHeading>
    <RefreshNotice subject="研究任务" refresh={refresh} />
    <NewResearchNotice reportId={latestReportId} initialId={initialReportId} />
    <Feedback {...action} /><Feedback message={saved ? '自动研究任务已保存。' : undefined} />
    <AgentQueuePanel initial={agentMonitor} report={report} reportId={latestReportId ?? reports[0]?.id}
      reportName={report?.taskId ? monitorNames.get(report.taskId) ?? '自动研究' : '市场研究'}
      showResults={!sourceDraft} />
    <div className="research-grid research-grid-wide research-following" id="monitor-settings" tabIndex={-1}>
      {sourceDraft && origin ? <Panel title={market ? '合约跟踪草稿' : '监控草稿'}>
        {source && <ArchivedClaim source={source} />}
        {market && <div className="research-origin">
          <Link className="text-link" to={origin}>{market.question}</Link>
          <p className="research-meta"><span>合约结束时间 <UtcTime value={market.marketEndUtc} /></span></p>
          {market.rulesText && <details className="quote-details"><summary>查看结算规则</summary><p className="source-text">{market.rulesText}</p></details>}
        </div>}
        {market && !canTrackMarket(market) ? <Notice tone="warning">此合约当前无法创建跟踪任务。</Notice> :
          <MonitorEditor key={origin} draft={sourceDraft} instruments={instruments} theses={theses} market={market}
            onCancel={() => {
              if (market && state?.marketMonitorReturn === market.conditionId) void navigate(-1);
              else void navigate(origin, { replace: true });
            }}
            onSaved={async () => { setDraft(null); setSaved(true); await navigate('/agents', { replace: true }); }} />}
      </Panel> : <Panel title="设置研究任务" action={<button className="secondary-button" type="button" disabled={planning} onClick={() => startEdit(emptyMonitor)}>手动设置</button>}>
        <form className="research-form" onSubmit={(event) => {
          event.preventDefault();
          const prompt = String(new FormData(event.currentTarget).get('prompt'));
          void action.execute(async () => {
            setRunId(null);
            startEdit(await writeResearch<MonitorDraft>('/monitors/plan', { prompt }));
          });
        }}><label className="research-field"><span>希望系统追踪什么？</span><textarea name="prompt" required maxLength={240} rows={3} disabled={planning} placeholder="每 4 小时跟踪 MU 的供需变化并寻找反证" /></label>
          <button className="research-primary" type="submit" aria-busy={planning} disabled={action.busy}>
            {planning ? '正在生成配置…' : '生成任务配置'}</button></form>
        {planning && !draft && <LoadingSkeleton variant="panel" label="正在生成任务草稿…" />}
        {draft && <div className="research-subsection monitor-draft" ref={editor}><h3>{'id' in draft ? '编辑配置' : '确认配置'}</h3>
          <MonitorEditor key={version} draft={draft} instruments={instruments} theses={theses} onCancel={() => setDraft(null)}
            onSaved={() => { setDraft(null); setSaved(true); }} />
        </div>}
      </Panel>}
      <Panel title="研究任务" action={<span className="research-tag" data-tone="quiet">{monitors.length} 项</span>}>
        {monitors.length ? <ul className="research-list">{monitors.map((monitor) => {
          const last = reports.find(item => item.taskId === monitor.id);
          const tracking = monitor.polymarketTracking;
          const deadline = tracking?.marketEndUtc;
          const expired = !!deadline && Date.parse(deadline) <= Date.now();
          const running = action.busy && runId === monitor.id;
          return <li className="research-list-item" key={monitor.id}>
            <div className="research-row-title"><h3>{monitor.name}</h3>
              <span className="research-tag" data-tone={monitor.enabled ? undefined : 'quiet'}>{monitor.enabled ? '已启用' : expired ? '已到期' : '已暂停'}</span></div>
            <p className="research-meta"><span>{triggerLabel[monitor.trigger]}
              {monitor.trigger === 'interval' && ' · 全天'}
              {['interval', 'intraday', 'signal'].includes(monitor.trigger) && ` · 每 ${monitor.intervalMinutes} 分钟`}</span>
              <span>{periodLabel[monitor.period]}报告</span>
              {monitor.enabled && settings.automatic && <span>下次例行 <UtcTime value={monitor.nextRunAt} /></span>}
              {monitor.enabled && !settings.automatic && <span>等待开启后台调度</span>}
              {monitor.sourceClaim && <Link className="text-link" to={claimPath(monitor.sourceClaim)}>原研究结论</Link>}
              {monitor.trigger === 'probability' && monitor.conditionId && <Link className="text-link" to={marketDetailPath(monitor.conditionId)}>
                查看合约 · {monitor.probabilityOutcome}
              </Link>}</p>
            {tracking && <p className="research-meta"><span>{probabilityModeLabel[tracking.mode ?? 'adjacent']}</span>
              {deadline && <span>截止 <UtcTime value={deadline} /></span>}</p>}
            {last ? <p className="agent-last-report"><Link className="text-link" to={reportPath(last.id)}>{last.headline} ↗</Link>
              <span className="research-meta"><UtcTime value={last.createdAt} /><MethodLabel method={last.method} /></span></p>
              : monitor.lastSuccessAt && <p className="research-meta"><span>最近成功 <UtcTime value={monitor.lastSuccessAt} /></span></p>}
            {monitor.lastError && <p className="research-meta"><span>{runReason[monitor.lastError] ?? monitor.lastError} · 已重试 {monitor.retryCount} 次</span>
              {monitor.nextRetryAt && <span>下次重试 <UtcTime value={monitor.nextRetryAt} /></span>}</p>}
            <div className="research-actions research-row-actions"><button className="secondary-button" type="button" aria-label={`编辑 ${monitor.name}`} disabled={!!sourceDraft || planning} onClick={() => startEdit(monitor)}>编辑</button>
              {monitor.id === 'sys-intraday' && monitor.trigger === 'interval' &&
                <button className="text-link" type="button" disabled={!!sourceDraft || planning}
                  onClick={() => startEdit({ ...monitor, trigger: 'intraday' })}>预览仅盘中执行</button>}
              <button className="secondary-button" type="button" aria-label={`${running ? '正在运行' : '立即运行'} ${monitor.name}`}
                aria-busy={running} disabled={action.busy || expired} onClick={() => void action.execute(async () => {
                setRunId(monitor.id);
                await writeResearch<Report>(`/monitors/${encodeURIComponent(monitor.id)}/run`);
                await action.refresh();
                const results = document.getElementById('latest-findings');
                results?.scrollIntoView({ block: 'start' });
                results?.focus({ preventScroll: true });
              }, '本次研究已写入历史。')}>{running ? '正在运行…' : '立即运行'}</button></div>
          </li>;
        })}</ul> : <StatePanel layout="compact" title="暂无自动研究任务" />}</Panel>
    </div>
    <div className="research-following"><Panel title="最近执行" action={<Link className="text-link" to="/history">研究历史 ↗</Link>}>
      {runs.length ? <DataTable labels={['时间', '任务', '类型', '执行状态', '详情', '通知']} caption="自动和手动研究运行">
        {runs.map((run) => <tr key={run.id}><th scope="row"><UtcTime value={run.startedAt} /></th>
          <td>{run.taskId ? monitorNames.get(run.taskId) ?? '—' : '市场研究'}</td>
          <td>{periodLabel[run.period]}{run.retryAttempt > 0 && ` · 重试 ${run.retryAttempt}`}</td>
          <td><span className="research-tag" data-tone={run.status === 'failed' ? 'danger' : run.status === 'skipped' ? 'quiet' : undefined}>
            {{ running: '执行中', completed: '已完成', skipped: '未触发', failed: '失败' }[run.status]}
          </span></td>
          <td>{run.status === 'completed' ? <Link className="text-link" to={reportPath(run.id)}>
            {reports.find(item => item.id === run.id)?.headline ?? '查看报告'}</Link> : runReason[run.reason ?? ''] ?? '—'}</td>
          <td>{run.deliveries.length ? <ul className="research-list">{run.deliveries.map((delivery) => <li key={`${delivery.signalId}:${delivery.channelId}`}>
            {delivery.channel} · {deliveryLabel[delivery.status]}
            {delivery.status === 'retry' && delivery.nextAttemptAt && <> · <UtcTime value={delivery.nextAttemptAt} /></>}
          </li>)}</ul> : '—'}</td></tr>)}
      </DataTable> : <StatePanel layout="compact" title="暂无执行记录" />}
    </Panel></div>
  </>;
}

export function MacroPage() {
  const initial = useLoaderData<typeof loadMacro>();
  const refresh = usePageRefresh(initial, (_, signal) => readMacroPage(signal), 5 * 60_000);
  const { source, settings } = refresh.data;
  const [vintage, setVintage] = useState<MacroSeries | null>(null);
  const [vintageDate, setVintageDate] = useState('');
  const task = useResearchAction();
  const configured = settings && hasMacroProvider(settings.configured);
  const invalidConfig = getMacroSource(source.statuses, 'config')?.status === 'unavailable';
  const observations = new Map(source.macro.map((series) => [series.id, series]));
  const seriesIds = new Set([...Object.keys(macroSeries).filter((id) => getMacroSource(source.statuses, id)), ...observations.keys()]);

  const hasPlot = source.macro.some(item => item.observations.length > 0);
  const observationsTable = <Panel title="最新宏观观测">
    {seriesIds.size > 0 && (invalidConfig ? <Notice tone="warning">最近一次研究发现宏观数据源的凭据缺失或无效。</Notice> :
      configured === false && <p className="research-note">尚未启用宏观数据源</p>)}
    {seriesIds.size > 0 ? <DataTable labels={['指标', '采集状态', '数值', '观测日期', '查询版本']} caption="宏观经济观测" stickyFirst numericColumns={[2]}>
      {[...seriesIds].map((id) => {
        const series = observations.get(id);
        const status = getMacroSource(source.statuses, id)?.status;
        const last = series?.observations.at(-1);
        const label = macroSeries[id] ?? series?.title ?? id;
        const url = safeSourceUrl(series?.url);
        return <tr key={id}>
          <th scope="row">{url ? <a className="text-link" href={url} target="_blank" rel="noreferrer">{label}</a> : label}</th>
          <td>{status ? <span className="research-tag" data-state={status}>{macroStatusLabel[status]}</span> : '—'}</td>
          <td className="table-number">{formatNumber(last?.value)}{last && macroUnit(series?.unit)}</td>
          <td>{last?.date ? <time dateTime={last.date}>{last.date}</time> : '—'}</td>
          <td>{last?.vintageDate ? <time dateTime={last.vintageDate}>{last.vintageDate}</time> : '—'}</td>
        </tr>;
      })}
    </DataTable> : invalidConfig ? <StatePanel layout="compact" kind="error" title="宏观数据源凭据缺失或无效"
      description="更新凭据后，重新运行研究即可检查采集状态。"
      actions={<Link className="secondary-button" to="/settings">管理凭据</Link>} /> :
      <StatePanel layout="compact" title={configured === false ? '尚未启用宏观数据源' : '暂无已归档的宏观观测'}
        description={configured === null ? '当前来源配置暂不可读取。' : configured ? '生成首轮研究后可查看宏观观测。' : '接入来源后，可查看指标读数、观测日期和查询版本。'}
        actions={<Link className="secondary-button" to="/sources">来源设置</Link>} />}
    </Panel>;

  return <><PageHeading title="宏观经济" description="对照美国经济指标的历史走势、发布日期和数据版本。">
    <Link className="secondary-button" to="/workspace/claude?focus=curve">美债曲线</Link>
    <Link className="secondary-button" to="/workspace/claude?focus=policy">议息窗口</Link>
    <Link className="secondary-button" to="/workspace/claude?focus=inflation">通胀与就业研判</Link>
    <Link className="secondary-button" to="/sources">来源设置</Link>
    {configured && <RefreshReport initial={!hasPlot} />}
  </PageHeading>
    <div className="research-stack">
      <RefreshNotice subject="宏观数据" refresh={refresh} />
      {hasPlot ? <>
        <MacroExplorer source={source} />
        <details className="macro-details"><MacroDetailsButton />{observationsTable}</details>
      </> : observationsTable}
      <div className="research-grid macro-utilities">
        <Panel title="经济事件日历" action={<Link className="text-link" to="/settings?section=subscriptions">管理订阅</Link>}>
          <MacroCalendar releases={source.calendar} />
        </Panel>
        <Panel title="历史版本回查"><form className="research-form" onChange={task.clearProblem} onSubmit={(event) => {
          event.preventDefault();
          const data = new FormData(event.currentTarget);
          const asOf = String(data.get('asOf'));
          void task.execute(async () => {
            const result = await readResearch<MacroSeries>(`/macro/${encodeURIComponent(String(data.get('series')))}?asOf=${encodeURIComponent(asOf)}`);
            setVintage(result); setVintageDate(asOf);
          });
        }}>
          <div className="research-fields">
            <label className="research-field"><span>宏观序列</span><select name="series">{Object.entries(macroSeries).map(([value, label]) =>
              <option value={value} key={value}>{label}</option>)}</select></label>
            <label className="research-field"><span>截至日期</span><DateInput name="asOf" max={source.latestVintageDate} required
              aria-describedby="macro-vintage-limit" /></label>
          </div>
          <p id="macro-vintage-limit" className="research-muted">按芝加哥时间计算，最晚可查 {source.latestVintageDate}。</p>
          <button className="research-primary" type="submit" aria-busy={task.busy} disabled={task.busy}>
            {task.busy ? '正在查询…' : task.problem ? '重试查询' : '查询历史版本'}</button>
        </form><Feedback {...task} />
          {task.busy && !vintage && <LoadingSkeleton variant="table" label="正在获取历史观测…" />}
          {vintage && <div className="research-subsection"><h3>{vintage.title} · 截至 {vintageDate} 可用的观测</h3>
            {vintage.observations.length ? <DataTable labels={['观测日期', '数值', '查询版本']} caption="宏观历史版本" numericColumns={[1]}>
              {vintage.observations.slice(-12).reverse().map((row) => <tr key={row.date}><th scope="row"><time dateTime={row.date}>{row.date}</time></th>
                <td className="table-number">{formatNumber(row.value)}{macroUnit(vintage.unit)}</td><td><time dateTime={row.vintageDate}>{row.vintageDate}</time></td></tr>)}
            </DataTable> : <StatePanel layout="compact" title="此次查询未返回观测" description="可选择其他指标或截至日期。" />}
          </div>}
        </Panel>
      </div>
    </div>
  </>;
}

export function WorkspacePage() {
  const { result, agentTask, recent } = useLoaderData<typeof loadWorkspace>();
  const { state } = useLocation();
  const feedback = useActionData<typeof submitWorkspace>();
  const busy = useNavigation().formMethod === 'POST';
  const [query] = useSearchParams();
  const draft = result || agentTask ? '' : correlationDraft(query);
  const [question, setQuestion] = useState(draft);
  const [mode, setMode] = useState<'workspace' | 'agent'>(agentTask ? 'agent' : 'workspace');
  const [template, setTemplate] = useState<'cross_asset' | null>(null);
  const [priority, setPriority] = useState(agentTask?.priority ?? 50);
  useEffect(() => { if (!result && !agentTask) setQuestion(draft); }, [draft, result, agentTask]);
  const input = useRef<HTMLTextAreaElement>(null);
  const canSubmit = !busy && question.trim().length > 0;
  return <><PageHeading title="AI 研究工作台" description={draft
    ? '已带入对比标的。工作台按提交时可用的日线计算，日期可能与对比图不同。'
    : mode === 'agent' ? '让模型自主选择工具，跨行情、研究档案、加密资产和预测市场组织证据。' : '检索本地行情、财报与归档证据'}>
    {(result || agentTask) && <button type="button" className="research-primary" onClick={() => input.current?.focus()}>
      <Plus size={16} aria-hidden="true" />继续提问
    </button>}
    <Link className="research-ghost-link" to="/agents#analysis-queue">自主分析队列</Link>
    <Link className="research-ghost-link" to={{ pathname: '/workspace/history', search: state?.answerSearch ?? '' }}>
      <History size={16} aria-hidden="true" />AI 研究历史
    </Link>
  </PageHeading>
    <div className="research-stack">
      {result && <WorkspaceAnswer key={result.id} result={result} />}
      {agentTask && <AgentTaskAnswer key={agentTask.id} result={agentTask} />}
      <div className="research-grid research-grid-wide workspace-tools">
        <Panel title="研究问题">
          <Form className="research-form workspace-composer" method="post">
            <div className="workspace-mode-switch" role="group" aria-label="研究模式">
              <button type="button" className={mode === 'workspace' ? 'button-quiet is-active' : 'button-quiet'}
                aria-pressed={mode === 'workspace'} onClick={() => { setMode('workspace'); setTemplate(null); }} disabled={busy}>规则研究</button>
              <button type="button" className={mode === 'agent' ? 'button-quiet is-active' : 'button-quiet'}
                aria-pressed={mode === 'agent'} onClick={() => setMode('agent')} disabled={busy}>自主分析</button>
            </div>
            <input type="hidden" name="mode" value={mode} />
            <input type="hidden" name="template" value={template ?? ''} />
            {mode === 'agent' && <label className="research-field workspace-priority"><span>任务优先级</span>
              <select name="priority" value={priority} onChange={(event) => setPriority(Number(event.currentTarget.value))} disabled={busy}>
                <option value="80">高</option><option value="50">普通</option><option value="20">低</option>
              </select>
            </label>}
            {mode === 'agent' && <p className="research-muted">
              {template && <>已选跨资产共振模板　<button type="button" disabled={busy} className="text-link" onClick={() => setTemplate(null)}>移除模板</button><br /></>}
              自主分析会使用已配置的研究模型，可能产生费用。请勿输入凭据或个人资金。<Link to="/settings?section=models" className="text-link">模型设置</Link>
            </p>}
            <div className="workspace-input">
              <textarea aria-label="研究问题" ref={input} name="question" rows={3} required maxLength={240}
                value={question} onChange={(event) => setQuestion(event.currentTarget.value)}
                onKeyDown={(event) => {
                  if (event.key !== 'Enter' || !(event.metaKey || event.ctrlKey) || event.nativeEvent.isComposing) return;
                  event.preventDefault();
                  if (canSubmit) event.currentTarget.form?.requestSubmit();
                }}
                aria-describedby="workspace-date-help workspace-question-limit" placeholder="输入标的、事件或时间范围" />
              <div className="workspace-composer-actions">
                <span id="workspace-question-limit" className="research-muted" data-limit={question.length === 240}>已输入 {question.length} / 240</span>
                <kbd>{navigator.platform.startsWith('Mac') ? '⌘' : 'Ctrl'} + Enter</kbd>
                <button className="research-primary" type="submit" aria-keyshortcuts="Meta+Enter Control+Enter" aria-busy={busy} disabled={!canSubmit}>
                  {!busy && <Send size={15} aria-hidden="true" />}{busy ? (mode === 'agent' ? '正在自主分析…' : '正在检索…') : (mode === 'agent' ? '开始自主分析' : '开始研究')}
                </button>
              </div>
            </div>
            <div className="workspace-templates" role="group" aria-label="问题示例">
              {workspaceTemplates.map(({ label, prompt, icon: Icon, template: templateId }) => <button key={label} className="button-quiet" type="button"
                aria-label={label} aria-describedby={`template-${label}`} disabled={busy} onClick={() => {
                  setQuestion(prompt);
                  setTemplate(templateId ?? null);
                  if (templateId) setMode('agent');
                  else if (template) setMode('workspace');
                  input.current?.focus();
                }}>
                <Icon size={16} aria-hidden="true" />{label}<ArrowUpRight size={15} aria-hidden="true" />
                <span id={`template-${label}`}>{prompt}</span>
              </button>)}
            </div>
          </Form>
          <Feedback problem={feedback?.problem} />
          <nav className="workspace-related" aria-label="公开数据研究">
            <Link className="text-link" to="/workspace/claude/board">投研速览</Link>
            <Link className="text-link" to="/workspace/claude"><Bot size={16} aria-hidden="true" />Claude 公开数据研判</Link>
            <Link className="text-link" to="/workspace/claude/review">研判复核</Link>
          </nav>
          <details className="research-details">
            <summary>用 Claude Code 研究离线样例</summary>
            <p className="research-note">在项目根目录运行 <code>bash scripts/claude_sample.sh</code>。需要本机安装 Claude Code 和后端依赖。只读 MCP 会生成独立的临时样例库。</p>
            <p className="research-note">可尝试提问「比较持仓权重和波动贡献，列出 CPI 公告窗口影响最大的标的，并核对 AAPL 的财报预期差」。</p>
            <p className="research-muted">Claude Code 由你手动启动，会将提问和工具结果发给配置的模型，可能产生费用。请勿输入个人资金或凭据。</p>
          </details>
        </Panel>
        <WorkspaceDates question={question} disabled={busy} onApply={text => {
          setQuestion(text);
          input.current?.focus();
        }} />
      </div>
      {!result && !agentTask && (busy ?
        <LoadingSkeleton variant="detail" label="正在检索本地研究资料…" /> :
        <Panel title="最近问答" action={<Link className="text-link" to="/workspace/history">查看全部问答</Link>}>
          <AnswerList items={recent} />
        </Panel>)}
    </div>
  </>;
}

const workspaceTemplates = [
  { label: '财报后表现', prompt: 'MU 最近四次财报发布后三个交易日的表现', icon: ChartNoAxesCombined },
  { label: '跨资产共振', prompt: '比较 AAPL、BTC 和相关 Polymarket 市场近期走势、概率变化与风险分歧，找出共振和背离', icon: Layers, template: 'cross_asset' as const },
  { label: '价格回测', prompt: 'QQQ 连续两天同向后，接下来一个交易日的表现如何？', icon: TrendingUpDown },
  { label: '宏观事件', prompt: 'CPI 发布后，SPY 接下来五个交易日的表现如何？', icon: Landmark },
];

const workspacePlanLabel = {
  earnings_event_study: '财报事件研究', price_replay: '价格回测',
  macro_event_study: '宏观事件研究', evidence_review: '本地证据检索', correlation: '日收益相关性',
};
const workspaceMetricLabel = {
  pearson_daily_returns: '日收益的皮尔逊相关系数', directional_returns: '方向收益',
  forward_returns: '触发后收益', event_returns: '事件后收益', net_margin: '净利率', fundamentals: '财务披露指标',
};

function WorkspacePlanDetails({ plan, headline }: { plan: NonNullable<WorkspaceResult['plan']>; headline: string }) {
  return <section className="research-subsection">
    <h3>研究计划</h3>
    <dl className="research-facts workspace-plan">
      <div><dt>研究类型</dt><dd>{workspacePlanLabel[plan.kind]}</dd></div>
      {plan.unsupportedReason && <div><dt>执行状态</dt><dd>未执行
        {plan.unsupportedReason !== headline && <> · {plan.unsupportedReason}</>}</dd></div>}
      {plan.instruments.length > 0 && <div><dt>标的</dt><dd>{plan.instruments.join('、')}</dd></div>}
      {plan.metric && <div><dt>指标</dt><dd>{workspaceMetricLabel[plan.metric]}</dd></div>}
      {plan.asOf && <div><dt>信息截止日</dt><dd>{plan.asOf}（美东日期，含当天）</dd></div>}
      {plan.periodStart && <div><dt>会计期初</dt><dd>{plan.periodStart}</dd></div>}
      {plan.periodEnd && <div><dt>会计期末</dt><dd>{plan.periodEnd}</dd></div>}
      {plan.startDate && plan.endDate && <div><dt>美东首发日期</dt><dd>{plan.startDate} 至 {plan.endDate}</dd></div>}
      {plan.series && <div><dt>宏观指标</dt><dd>{macroSeries[plan.series] ?? plan.series}</dd></div>}
      {plan.trigger && <div><dt>触发条件</dt><dd>{plan.trigger}</dd></div>}
      {plan.eventCount != null && <div><dt>事件范围</dt><dd>最近 {plan.eventCount} 次</dd></div>}
      {plan.lookback != null && <div><dt>连续同向天数</dt><dd>{plan.lookback} 个交易日</dd></div>}
      {plan.horizon != null && <div><dt>观察期限</dt><dd>{plan.horizon} 个交易日</dd></div>}
      {plan.windowDays != null && <div><dt>相关性窗口</dt><dd>{plan.windowDays} 个自然日{plan.comparePrevious && '，与前一窗口比较'}</dd></div>}
      {plan.dataNeeds.length > 0 && <div><dt>所需数据</dt><dd>{plan.dataNeeds.join('、')}</dd></div>}
    </dl>
  </section>;
}

function WorkspaceAnswer({ result }: { result: WorkspaceResult }) {
  const { evidenceLink, dialog } = useWorkspaceEvidence(result);
  const evidenceTitles = new Map(result.evidence.map(({ id, title }) => [id, title]));
  return <>
    <Panel title={result.reading.headline} action={<MethodLabel method={result.method} />}>
      <div className="research-origin">
        <p>{result.question}</p>
        <p className="research-meta"><span>保存于 <UtcTime value={result.createdAt} /></span></p>
      </div>
      <Claims items={result.reading.summary} evidence={result.evidence} evidenceLink={evidenceLink} />
      {result.plan && <WorkspacePlanDetails plan={result.plan} headline={result.reading.headline} />}
      {result.tools.length > 0 && <div className="research-subsection"><h3>本地工具结果</h3><ul className="research-list">
        {result.tools.map((finding, index) => <li className="research-list-item" key={`${finding.title}-${index}`}>
          <strong>{finding.title}</strong><p>{finding.text}{!finding.earningsWindows.length &&
            <EvidenceLinks ids={finding.evidenceIds} evidence={result.evidence} evidenceLink={evidenceLink} />}</p>
          {finding.earningsWindows.length > 0 && <DataTable labels={['公告', '基准收盘', '首个完整交易日', '结束收盘', '收益与数据缺口']}
            caption={`${finding.title}样本`}>
            {finding.earningsWindows.map((row) => <tr key={row.evidenceId}>
              <th scope="row"><Link className="text-link" {...evidenceLink(row.evidenceId)}>
                {evidenceTitles.get(row.evidenceId) ?? '查看公告'}</Link></th>
              <td>{row.sessionDates[0]} · {formatPrice(row.baselineClose)}</td>
              <td>{row.sessionDates[1]}</td>
              <td>{row.sessionDates.at(-1)} · {formatPrice(row.endClose)}</td>
              <td>{row.returnRatio === null ? `缺少 ${row.missingSessions.join('、')} 日线` : `${(row.returnRatio * 100).toFixed(2)}%`}</td>
            </tr>)}
          </DataTable>}
          {!!finding.numericClaims?.length && <Claims items={finding.numericClaims} evidence={result.evidence} evidenceLink={evidenceLink} />}
          {finding.url && /^\/history\/[a-f0-9]{32}$/.test(finding.url) && <Link className="text-link" to={finding.url}>查看报告 ↗</Link>}
          {safeSourceUrl(finding.url) && <a className="text-link" href={safeSourceUrl(finding.url) ?? undefined} target="_blank" rel="noreferrer">打开官方来源 ↗</a>}
        </li>)}
      </ul></div>}
      {!!result.reading.pendingJudgments?.length && <section className="research-subsection">
        <h3>待验证判断</h3><Claims items={result.reading.pendingJudgments} evidence={result.evidence} evidenceLink={evidenceLink} />
      </section>}
      {result.reading.risks.length > 0 && <div className="research-subsection"><h3>风险</h3><Claims items={result.reading.risks} evidence={result.evidence} evidenceLink={evidenceLink} /></div>}
      {result.reading.nextChecks.length > 0 && <div className="research-subsection"><h3>下一步核对</h3><Claims items={result.reading.nextChecks} evidence={result.evidence} evidenceLink={evidenceLink} /></div>}
      {result.limitations.map((item) => <p key={item} className="research-muted">{item}</p>)}
      {result.reportId && <Link className="text-link" to={`/history/${result.reportId}`}>基础研究报告 ↗</Link>}
    </Panel>
    {dialog}
  </>;
}

const cpiSyncLabel: Record<CpiSync['status'], string> = {
  synced: '已完成本次检查，各来源结果见下表。', busy: '同步正在进行中，请稍后刷新。',
  throttled: '近期已检查，请稍后重试。', offline: '离线模式下不联网同步。',
};

export function SourcesPage() {
  const sync = useResearchAction();
  const [syncStatus, setSyncStatus] = useState<CpiSync['status'] | null>(null);
  const settings = useLoaderData<typeof loadSettings>();
  const configured = settings.configured.includes(fredProvider);
  const otherSources = settings.configured.filter((name) => name !== fredProvider);
  return <><PageHeading title="数据源管理" description="管理行情与资讯来源，核对最近一次研究的数据时点。">
    <Link className="research-ghost-link" to="/quality">查看数据质量</Link>
    <Link className="research-ghost-link" to="/settings#api-credentials">管理 API 凭据</Link>
  </PageHeading>
    {settings.dataMode === 'live' && <AlphaPilotHistory />}
    <FeedRoutes settings={settings} />
    <div className="research-grid research-grid-sidebar">
      <Panel title="当前数据源配置">
        <dl className="research-facts research-source-config">
          <div><dt>{fredProvider}</dt><dd>{configured ? settings.credentials.includes('fred') ? '使用已保存的密钥' : '公开历史版本，无需密钥' : settings.credentials.includes('fred') ? '已保存凭据，来源未启用。' :
            <>未配置。请在<Link className="text-link" to="/settings?provider=fred#api-credentials">系统设置</Link>填写 FRED 密钥。</>}</dd></div>
          {otherSources.length > 0 && <div><dt>其他已启用来源</dt><dd>{otherSources.join('、')}</dd></div>}
          <div><dt>研究标的</dt><dd>{settings.instruments.join('、') || '暂无关注标的'}</dd></div>
        </dl>
        {settings.conditionId && <p><Link className="text-link" to={marketDetailPath(settings.conditionId)}>已配置的 Polymarket 观察市场 ↗</Link></p>}
      </Panel>
      <div className="research-stack">
        <Panel title="最近一次研究的来源状态"><SourcesTable items={settings.statuses} /></Panel>
        <Panel title="CPI 公告事件研究" action={<Link className="text-link" to="/lab?replay=cpi">前往 CPI 回放</Link>}>
          <p className="research-note">BLS 新闻稿确认发布时间与初值，ALFRED 历史版本用于核对。回放使用 Kibot 访客接口获取复权日线。{' '}
            <a className="text-link" href="https://www.kibot.com/license.html" target="_blank" rel="noreferrer">Kibot 使用许可</a></p>
          <div className="research-actions">
            <button className="research-primary" type="button" disabled={sync.busy} onClick={() => void sync.execute(async () => {
              setSyncStatus(null);
              const result = await syncCpi();
              setSyncStatus(result.status);
              await sync.refresh();
            })}>{sync.busy ? '正在同步…' : '同步 CPI 公告'}</button>
            <span className="research-muted">自动研究{settings.automatic ? '已开启' : '已关闭'}</span>
          </div>
          <Feedback problem={sync.problem} message={!sync.busy && syncStatus ? cpiSyncLabel[syncStatus] : ''} />
          <SourcesTable items={settings.cpiStudySources} caption="CPI 公告事件研究来源状态" fetchedLabel="最近成功同步" />
          <dl className="research-facts">
            {settings.cpiStudySources.map((source) => <div key={source.source}>
              <dt>{sourceLabel[source.source] ?? source.source}</dt>
              <dd>{source.coverageStart && source.coverageEnd && <>覆盖 {source.coverageStart} 至 {source.coverageEnd} · </>}
                {source.missingSessions !== null ? <>缺少 {source.missingSessions} 个已收盘交易日 · </> : null}
                {source.pendingDue > 0 && <>到期未核实 {source.pendingDue} 期 · </>}
                最近尝试 <UtcTime value={source.lastAttemptAt} />
                {source.nextAttemptAt && <> · 下次检查 <UtcTime value={source.nextAttemptAt} /></>}
                {source.errorCode && <span className="research-tag" data-state="unavailable">错误 {source.errorCode}</span>}</dd>
            </div>)}
            <div><dt>本地预期来源</dt><dd>{settings.cpiProviders.join('、') || '尚未导入预期快照'}</dd></div>
          </dl>
        </Panel>
      </div>
    </div>
  </>;
}

function CalendarEditor({ subscriptions, revision }: { subscriptions: CalendarSubscription[]; revision: string }) {
  const [editing, setEditing] = useState<CalendarSubscription | null>(null);
  const [removedUrl, setRemovedUrl] = useState<string | null>(null);
  const task = useResearchAction();
  const editingKey = editing && JSON.stringify(editing);
  const editingIndex = editing ? subscriptions.findIndex((item) => JSON.stringify(item) === editingKey) : -1;
  const targetChanged = editing !== null && editingIndex < 0;

  function update(next: CalendarSubscription[], form?: HTMLFormElement, removing: string | null = null) {
    void task.execute(async () => {
      setRemovedUrl(removing);
      try {
        await writeResearch('/settings/calendars', { revision, subscriptions: next }, 'PUT');
      } catch (error) {
        if (error instanceof Error && error.message === 'calendar_subscriptions_changed') await task.refresh();
        throw error;
      }
      form?.reset();
      setEditing(null);
      await task.refresh();
    }, '日历订阅已保存，下一轮研究会采集更新。');
  }

  function save(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (targetChanged) return;
    const form = event.currentTarget;
    const fields = new FormData(form);
    const entry = {
      name: String(fields.get('calendarName')).trim(), url: String(fields.get('calendarUrl')).trim(),
      instruments: splitLines(String(fields.get('calendarInstruments'))),
    };
    update(editing === null ? [...subscriptions, entry] : subscriptions.map((item, index) => index === editingIndex ? entry : item), form);
  }

  return <Panel title="发布日历">
    <p className="research-note">添加公开 iCalendar 订阅。关联标的留空时，日程显示在宏观页。</p>
    {subscriptions.length > 0 && <DataTable caption="已订阅日历" labels={['日历', '关联标的', '操作']}>
      {subscriptions.map((item, index) => <tr key={`${item.url}:${index}`}>
        <th scope="row">{item.name}</th><td>{item.instruments.join('、') || '宏观日程'}</td>
        <td><div className="research-actions">
          <button type="button" className="secondary-button" aria-label={`编辑 ${item.name}`} disabled={task.busy}
            onClick={() => { task.clearFeedback(); setEditing(item); }}>编辑</button>
          <button type="button" className="secondary-button" aria-label={`${task.busy && removedUrl === item.url ? '正在移除' : '移除'} ${item.name}`}
            aria-busy={task.busy && removedUrl === item.url} disabled={task.busy}
            onClick={() => update(subscriptions.filter((_, position) => position !== index), undefined, item.url)}>
            {task.busy && removedUrl === item.url ? '正在移除…' : '移除'}</button>
        </div></td>
      </tr>)}
    </DataTable>}
    <form key={editingKey ?? 'new'} className="research-form" onSubmit={save} onChange={task.clearProblem}>
      <div className="research-fields">
        <label className="research-field"><span>日历名称</span><input name="calendarName" required maxLength={120}
          defaultValue={editing?.name} disabled={task.busy} /></label>
        <label className="research-field"><span>公开 ICS 地址</span><input name="calendarUrl" type="url" required maxLength={2048}
          defaultValue={editing?.url} disabled={task.busy} /></label>
        <label className="research-field"><span>关联标的（选填，逗号分隔）</span><input name="calendarInstruments"
          defaultValue={editing?.instruments.join('，')} disabled={task.busy} /></label>
      </div>
      {targetChanged && <Notice tone="warning" announce="polite">原订阅已修改或移除。可保留草稿内容，再选择最新订阅编辑。</Notice>}
      {!editing && subscriptions.length >= 4 && <Notice>最多保存 4 个日历。移除一个订阅后可继续添加。</Notice>}
      <div className="research-actions">
        <button type="submit" className="research-primary" aria-busy={task.busy && removedUrl === null}
          disabled={task.busy || targetChanged || (!editing && subscriptions.length >= 4)}>
          {task.busy && removedUrl === null ? '正在保存订阅…' : editing ? '保存订阅' : '添加订阅'}</button>
        {editing && <button type="button" className="secondary-button" disabled={task.busy} onClick={() => setEditing(null)}>取消</button>}
      </div>
    </form>
    <Feedback {...task} />
  </Panel>;
}

const settingsSections = [
  ['credentials', 'API 凭据', KeyRound],
  ['features', '功能开关', ToggleRight],
  ['sources', '数据源优先级', SlidersHorizontal],
  ['models', '研究模型', Bot],
  ['news', '新闻与披露', Newspaper],
  ['prediction', '预测市场', CircleDot],
  ['notifications', '通知渠道', BellRing],
  ['research', '研究与调度', Timer],
  ['subscriptions', '关注与日历', CalendarDays],
  ['deployment', '部署环境', Server],
] as const;

export function SettingsPage() {
  const { settings, instruments, integrations } = useLoaderData<typeof loadInstrumentSettings>();
  const [query] = useSearchParams();
  const section = settingsSections.find(([id]) => query.get('section') === id)?.[0] ?? 'credentials';
  const mode = settings.dataMode === 'live' ? '真实行情' : '本地样例';
  return <><PageHeading title="系统设置"
    description={`${mode} · 后台调度${settings.automatic ? '已启用' : '已暂停'} · 研究通知${settings.notify ? '已配置' : '未配置'}`}>
    <Link className="research-ghost-link" to="/agents">管理自动研究任务</Link>
    <Link className="research-ghost-link" to="/sources">查看数据源</Link>
  </PageHeading>
    <div className="settings-layout">
      <nav className="settings-nav" aria-label="设置分类">
        {settingsSections.map(([id, label, Icon]) => <Link key={id} aria-current={section === id ? 'page' : undefined}
          to={id === 'credentials' ? '/settings' : `/settings?section=${id}`} preventScrollReset>
          <Icon size={17} aria-hidden="true" />{label}
        </Link>)}
      </nav>
      <div className="research-stack">
        {section === 'features' && settings.dataMode === 'live' && <QuoteDisplaySetting />}
        {section === 'credentials' ? <Panel title="API 凭据" headingId="api-credentials"
          action={<span className="research-tag">已配置 {settings.credentials.length} 家</span>}>
          <p className="research-note">公开行情无需密钥。密钥保存在本机，页面不会回显。后台采集也会使用供应商额度。</p>
          <CredentialEditor settings={settings} />
        </Panel> : section === 'sources' ? <FeedRoutes settings={settings} prioritiesOnly /> :
          section === 'subscriptions' ? <>
            <WatchlistPanel settings={settings} instruments={instruments} />
            <CalendarEditor subscriptions={settings.calendarSubscriptions} revision={settings.calendarSubscriptionsRevision} />
          </> : section === 'deployment' ? <DeploymentReference integrations={integrations} /> :
            <IntegrationEditor key={section} section={section} integrations={integrations} settings={settings} />}
        <p className="research-muted settings-footnote">个人账本保存在本机。行情和预测市场仅供查阅，任何操作都不会向券商或交易所下单。</p>
      </div>
    </div>
  </>;
}
