import { useEffect, useRef, useState } from 'react';
import type { FormEvent } from 'react';
import { Form, Link, useActionData, useLoaderData, useLocation, useNavigate, useNavigation, useSearchParams } from 'react-router';
import { UtcTime, safeSourceUrl } from '../shared/display';
import type { Instrument, SourceMeta } from '../stocks/contract';
import type { loadEvents, loadInstrumentSettings, loadMacro, loadMonitors, loadSettings, loadTheses, loadWorkspace, submitWorkspace } from './api';
import { readResearch, readTasks, writeResearch } from './api';
import type {
  Evidence, Hypothesis, MacroSeries, ModelDiagnostic, Monitor, MonitorDraft, Period, Report, Settings, Stance,
  Thesis, ThesisDraft, ThesisStatus, Trigger, WorkspaceResult,
} from './contract';
import { fredProvider, getFredStatus, macroSeries, macroStatusLabel } from './macroSources';
import type { EvidenceLinkFor } from './ui';
import {
  CalendarList, Claims, DataTable, Empty, EventList, EvidenceLinks, EvidenceRow, Feedback, InstrumentOptions, LocalTime, MethodLabel,
  NewResearchNotice, PageHeading, Panel, SourcesTable, ThesisReviewDetails, formatNumber, modelDiagnosticLabel,
  natureLabel, periodLabel, sourceLabel, thesisLabel, triggerLabel, useResearchAction,
} from './ui';
import { useVisibleResearch } from './useVisibleResearch';

const splitLines = (value: string) => value.split(/[\n,，]/).map((line) => line.trim()).filter(Boolean);
const statusOptions = Object.entries(thesisLabel).map(([value, label]) => <option value={value} key={value}>{label}</option>);
const emptyHypothesis: Hypothesis = { text: '', status: 'watch', indicators: [], invalidation: [], nextCheck: null };
const emptyMonitor: MonitorDraft = { name: '', prompt: null, trigger: 'interval', period: 'intraday', intervalMinutes: 240, instruments: [],
  conditionId: null, probabilityOutcome: 'Yes', thresholdPp: 8, thesisId: null, notify: false, enabled: true };
const runReason: Record<string, string> = {
  probability_unavailable: '暂无可用报价', probability_below_threshold: '等待可比报价或达到阈值',
  no_new_signal: '本轮暂无新信号', run_interrupted: '服务中断', research_failed: '研究执行失败',
};
const deliveryLabel = { pending: '待发送', sent: '已送达', retry: '待重试' };

export function IntelligencePage() {
  const { events, instruments } = useLoaderData<typeof loadEvents>();
  const [query] = useSearchParams();
  return <><PageHeading title="情报中心" />
    <Form className="research-form research-filters" key={query.toString()}>
      <label className="research-field"><span>搜索事件</span><input name="q" type="search" defaultValue={query.get('q') ?? ''} maxLength={120} placeholder="标题、行业或标的" /></label>
      <label className="research-field"><span>信息性质</span><select name="nature" defaultValue={query.get('nature') ?? ''}>
        <option value="">不限</option>{Object.entries(natureLabel).map(([value, label]) => <option value={value} key={value}>{label}</option>)}
      </select></label>
      <label className="research-field"><span>标的</span><select name="instrument" defaultValue={query.get('instrument') ?? ''}>
        <option value="">全部标的</option><InstrumentOptions items={instruments} />
      </select></label>
      {query.has('thesis') && <input type="hidden" name="thesis" value={query.get('thesis') ?? ''} />}
      <button type="submit" className="research-primary">筛选</button><Link className="text-link" to="/intelligence">清除</Link>
    </Form>
    <Panel title="归并事件" action={<span className="research-muted">{events.length} 条</span>}><EventList events={events} detailed /></Panel>
  </>;
}

function ThesisEditor({ thesis, instruments, evidence }: { thesis?: Thesis; instruments: Instrument[]; evidence: Evidence[] }) {
  const [hypotheses, setHypotheses] = useState(thesis?.hypotheses.length ?? 1);
  const [fixedEvidence, setFixedEvidence] = useState(thesis?.evidence ?? []);
  const task = useResearchAction();
  const navigate = useNavigate();
  function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const data = new FormData(event.currentTarget);
    const value = (name: string) => String(data.get(name) ?? '').trim();
    const draft: ThesisDraft = {
      title: value('title'), description: value('description') || null, keywords: splitLines(value('keywords')),
      instruments: data.getAll('instruments').map(String), status: value('status') as ThesisStatus,
      hypotheses: Array.from({ length: hypotheses }, (_, index) => ({
        text: value(`hypothesis-${index}`), status: value(`status-${index}`) as ThesisStatus,
        indicators: splitLines(value(`indicators-${index}`)), invalidation: splitLines(value(`invalidation-${index}`)),
        nextCheck: value(`next-${index}`) || null,
      })),
      evidence: [...fixedEvidence, ...(value('candidate') ? [{ evidenceId: value('candidate'), stance: value('stance') as Stance, note: value('note') || null }] : [])],
      updateNote: value('updateNote') || null,
    };
    void task.execute(async () => {
      const result = thesis ? await writeResearch<Thesis>(`/theses/${thesis.id}`, { ...draft, revision: thesis.revision }, 'PUT') : await writeResearch<Thesis>('/theses', draft);
      if (!thesis) await navigate(`/thesis?id=${result.id}`);
      else await task.refresh();
    }, '主题与研究版本已保存。');
  }
  return <form className="research-form" onSubmit={submit}>
    <div className="research-fields"><label className="research-field"><span>主题名称</span><input name="title" required maxLength={240} defaultValue={thesis?.title} placeholder="例如：存储芯片周期" /></label>
      <label className="research-field"><span>研究状态</span><select name="status" defaultValue={thesis?.status ?? 'watch'}>{statusOptions}</select></label></div>
    <label className="research-field"><span>研究说明</span><textarea name="description" maxLength={240} defaultValue={thesis?.description ?? ''} /></label>
    <div className="research-fields"><label className="research-field"><span>匹配关键词（逗号分隔）</span><input name="keywords" defaultValue={thesis?.keywords.join('，')} placeholder="HBM，DRAM，库存" /></label>
      <label className="research-field"><span>关联标的（可多选）</span><select name="instruments" multiple size={5} defaultValue={thesis?.instruments ?? []}><InstrumentOptions items={instruments} /></select></label></div>
    {Array.from({ length: hypotheses }, (_, index) => {
      const hypothesis = thesis?.hypotheses[index] ?? emptyHypothesis;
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
    {fixedEvidence.length > 0 && <fieldset className="research-fieldset"><legend>已有支持证据与反证</legend>
      <ul className="research-list">{fixedEvidence.map((item) => <li className="research-list-item research-row-title" key={item.evidenceId}>
        <span>{{ support: '支持证据', oppose: '反对证据', unclassified: '待核对' }[item.stance]} {item.note ?? ''}<EvidenceLinks ids={[item.evidenceId]} /></span>
        <button className="secondary-button" type="button" onClick={() => setFixedEvidence((items) => items.filter((entry) => entry.evidenceId !== item.evidenceId))}>移除引用</button>
      </li>)}</ul>
    </fieldset>}
    {evidence.length > 0 && <fieldset className="research-fieldset"><legend>添加证据</legend>
      <div className="research-fields"><label className="research-field"><span>研究证据</span><select name="candidate"><option value="">请选择</option>
        {evidence.filter((item) => !fixedEvidence.some((entry) => entry.evidenceId === item.id)).slice(0, 100).map((item) => <option value={item.id} key={item.id}>{item.title}</option>)}</select></label>
        <label className="research-field"><span>证据立场</span><select name="stance"><option value="unclassified">待核对</option><option value="support">支持</option><option value="oppose">反对</option></select></label></div>
      <label className="research-field"><span>核对备注</span><input name="note" maxLength={240} /></label>
    </fieldset>}
    <label className="research-field"><span>本次修订说明</span><input name="updateNote" maxLength={240} defaultValue={thesis?.updateNote ?? ''} /></label>
    <div><button className="research-primary" type="submit" disabled={task.busy}>{task.busy ? '正在保存…' : '保存主题'}</button></div>
    <Feedback {...task} />
  </form>;
}

export function ThesisPage() {
  const { theses, instruments, latest, selected, revisions, events } = useLoaderData<typeof loadTheses>();
  const [query] = useSearchParams();
  const isNew = query.has('new');
  const review = latest?.theses.find((item) => item.thesisId === selected?.id);
  const evidence = [...new Map([...events.flatMap((event) => event.evidence), ...(latest?.evidence ?? [])].map((item) => [item.id, item])).values()];
  return <><PageHeading title="投资主题"><Link className="research-primary" to="/thesis?new=1">新建主题</Link></PageHeading>
    <div className="research-grid research-grid-sidebar">
      <Panel title="跟踪列表">{theses.length ? <ul className="research-list">{theses.map((thesis) => <li className="research-list-item" key={thesis.id}>
        <div className="research-row-title"><Link className="text-link" to={`/thesis?id=${thesis.id}`} aria-current={selected?.id === thesis.id ? 'page' : undefined}>{thesis.title}</Link>
          <span className="research-tag">{thesisLabel[thesis.status]}</span></div>
      </li>)}</ul> : <p className="research-muted">尚未添加主题。</p>}</Panel>
      <div className="research-stack">
        {selected && <Panel title="研究进展">
          {review ? <ThesisReviewDetails review={review} evidence={evidence} reportId={latest?.id} /> : <p>生成下一轮研究后，将匹配本主题相关的新材料。</p>}
          <Link className="text-link" to={`/intelligence?thesis=${selected.id}`}>打开主题情报</Link>
        </Panel>}
        {selected || isNew ? <Panel title={selected?.title ?? '新建主题'}><ThesisEditor key={selected ? `${selected.id}-${selected.revision}` : 'new'} thesis={selected} instruments={instruments} evidence={evidence} /></Panel>
          : <Empty title="选择主题或建立新研究" />}
        {revisions.length > 0 && <Panel title="修订时间线"><ol className="research-list">{revisions.map((version) => <li className="research-list-item" key={version.revision}>
          <details className="research-details"><summary>版本 {version.revision} · <LocalTime value={version.updatedAt} /> · {thesisLabel[version.status]}</summary>
            <p>{version.updateNote ?? version.description}</p>
            <ul className="research-claims">{version.hypotheses.map((hypothesis) => <li key={hypothesis.text}>{hypothesis.text} · {thesisLabel[hypothesis.status]}
              {hypothesis.nextCheck && ` · ${hypothesis.nextCheck}`}</li>)}</ul>
            <EvidenceLinks ids={version.evidence.map((item) => item.evidenceId)} evidence={evidence} />
          </details>
        </li>)}</ol></Panel>}
      </div>
    </div>
  </>;
}

function MonitorEditor({ draft, instruments, theses, onSaved }: { draft: MonitorDraft | Monitor; instruments: Instrument[]; theses: Thesis[]; onSaved: () => void }) {
  const task = useResearchAction();
  const [trigger, setTrigger] = useState(draft.trigger);
  function save(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const data = new FormData(event.currentTarget);
    const request: MonitorDraft = {
      name: String(data.get('name')), prompt: draft.prompt, trigger, period: String(data.get('period')) as Period,
      intervalMinutes: Number(data.get('intervalMinutes') ?? draft.intervalMinutes), instruments: data.getAll('instruments').map(String),
      conditionId: String(data.get('conditionId') ?? '').trim() || null, probabilityOutcome: data.get('probabilityOutcome') === 'No' ? 'No' : 'Yes',
      thresholdPp: Number(data.get('thresholdPp') ?? 8), thesisId: String(data.get('thesisId') ?? '') || null,
      enabled: data.has('enabled'), notify: data.has('notify'),
    };
    void task.execute(async () => {
      if ('id' in draft) await writeResearch(`/monitors/${draft.id}`, { ...request, revision: draft.revision }, 'PUT');
      else await writeResearch('/monitors', request);
      onSaved();
      await task.refresh();
    }, '自动研究任务已保存。');
  }
  return <form className="research-form" onSubmit={save}>
    <div className="research-fields">
      <label className="research-field"><span>任务名称</span><input name="name" required maxLength={240} defaultValue={draft.name} /></label>
      <label className="research-field"><span>触发方式</span><select value={trigger} onChange={(event) => setTrigger(event.target.value as Trigger)}>
        {Object.entries(triggerLabel).map(([value, label]) => <option value={value} key={value}>{label}</option>)}</select></label>
      <label className="research-field"><span>报告类型</span><select name="period" defaultValue={draft.period}>{Object.entries(periodLabel).map(([value, label]) => <option value={value} key={value}>{label}</option>)}</select></label>
      {['interval', 'probability', 'signal'].includes(trigger) && <label className="research-field"><span>检查间隔（分钟）</span><input name="intervalMinutes" type="number" min={15} max={10080} defaultValue={draft.intervalMinutes} required /></label>}
      <label className="research-field"><span>标的（可多选）</span><select name="instruments" multiple size={4} defaultValue={draft.instruments}><InstrumentOptions items={instruments} /></select></label>
      <label className="research-field"><span>关联主题</span><select name="thesisId" defaultValue={draft.thesisId ?? ''}><option value="">未关联</option>
        {theses.map((thesis) => <option key={thesis.id} value={thesis.id}>{thesis.title}</option>)}</select></label>
    </div>
    {trigger === 'probability' && <fieldset className="research-fieldset"><legend>预测市场观察</legend>
      <label className="research-field"><span>Polymarket 条件 ID</span><input name="conditionId" pattern="0x[0-9a-fA-F]{64}" defaultValue={draft.conditionId ?? ''} placeholder="0x…" /></label>
      <div className="research-fields"><label className="research-field"><span>跟踪结果</span><select name="probabilityOutcome" defaultValue={draft.probabilityOutcome}><option>Yes</option><option>No</option></select></label>
        <label className="research-field"><span>变动阈值（百分点）</span><input name="thresholdPp" type="number" min="0.1" max="100" step="0.1" required defaultValue={draft.thresholdPp} /></label></div>
    </fieldset>}
    <div className="research-actions"><label><input type="checkbox" name="enabled" defaultChecked={draft.enabled} /> 启用自动执行</label>
      <label><input type="checkbox" name="notify" defaultChecked={draft.notify} /> 有信号时发送通知</label></div>
    <div><button type="submit" className="research-primary" disabled={task.busy}>保存任务</button></div><Feedback {...task} />
  </form>;
}

export function AgentsPage() {
  const { tasks: initial, instruments, theses, settings } = useLoaderData<typeof loadMonitors>();
  const [draft, setDraft] = useState<MonitorDraft | Monitor | null>(null);
  const [version, setVersion] = useState(0);
  const action = useResearchAction();
  const { monitors, runs } = useVisibleResearch(initial, (_current, options) => readTasks(options), action.busy);
  const latestReportId = runs.find((run) => run.status === 'completed')?.id;
  const initialReportId = initial.runs.find((run) => run.status === 'completed')?.id;
  function startEdit(item: MonitorDraft | Monitor) { setDraft(item); setVersion((counter) => counter + 1); }
  return <><PageHeading title="自动研究任务" description={settings.automatic ? '后台调度正在运行。' : '当前部署已暂停后台调度，可手动运行任务。'} />
    <NewResearchNotice reportId={latestReportId} initialId={initialReportId} />
    <div className="research-grid">
      <Panel title="设置研究任务" action={<button className="secondary-button" type="button" onClick={() => startEdit(emptyMonitor)}>手动设置</button>}>
        <form className="research-form" onSubmit={(event) => {
          event.preventDefault();
          const prompt = String(new FormData(event.currentTarget).get('prompt'));
          void action.execute(async () => startEdit(await writeResearch<MonitorDraft>('/monitors/plan', { prompt })));
        }}><label className="research-field"><span>希望系统追踪什么？</span><textarea name="prompt" required maxLength={240} rows={3} placeholder="每 4 小时跟踪 MU 的供需变化并寻找反证" /></label>
          <div><button className="secondary-button" type="submit" disabled={action.busy}>生成任务配置</button></div></form>
        {draft && <div className="research-subsection"><h3>{'id' in draft ? '编辑配置' : '确认配置'}</h3>
          <MonitorEditor key={version} draft={draft} instruments={instruments} theses={theses} onSaved={() => setDraft(null)} />
        </div>}
      </Panel>
      <Panel title="研究任务"><Feedback {...action} />{monitors.length ? <ul className="research-list">{monitors.map((monitor) => (
        <li className="research-list-item" key={monitor.id}><div className="research-row-title"><h3>{monitor.name}</h3><span className="research-tag">{monitor.enabled ? '已启用' : '已暂停'}</span></div>
          <p className="research-meta">{triggerLabel[monitor.trigger]} {monitor.enabled && <>· 下次例行 <LocalTime value={monitor.nextRunAt} /></>}</p>
          {monitor.lastSuccessAt && <p className="research-meta">最近成功 <LocalTime value={monitor.lastSuccessAt} /></p>}
          {monitor.lastError && <p className="research-meta">{runReason[monitor.lastError] ?? monitor.lastError} · 已重试 {monitor.retryCount} 次
            {monitor.nextRetryAt && <> · 下次重试 <LocalTime value={monitor.nextRetryAt} /></>}</p>}
          <div className="research-actions"><button className="secondary-button" type="button" onClick={() => startEdit(monitor)}>编辑</button>
            <button className="secondary-button" type="button" disabled={action.busy} onClick={() => void action.execute(async () => {
              const report = await writeResearch<Report>(`/monitors/${monitor.id}/run`);
              await action.refresh();
              return report && undefined;
            }, '本次研究已写入历史。')}>立即运行</button></div>
        </li>
      ))}</ul> : <p className="research-muted">暂无自动研究任务。</p>}</Panel>
    </div>
    <div className="research-subsection"><Panel title="最近执行" action={<Link className="text-link" to="/history">研究历史 ↗</Link>}>
      {runs.length ? <DataTable labels={['时间', '类型', '执行状态', '详情', '通知']} caption="自动和手动研究运行">
        {runs.map((run) => <tr key={run.id}><th scope="row"><LocalTime value={run.startedAt} /></th><td>{periodLabel[run.period]}
          {run.retryAttempt > 0 && ` · 重试 ${run.retryAttempt}`}</td>
          <td>{{ running: '执行中', completed: '已完成', skipped: '未触发', failed: '失败' }[run.status]}</td>
          <td>{run.status === 'completed' ? <Link className="text-link" to={`/history/${run.id}`}>查看报告</Link> : runReason[run.reason ?? ''] ?? '—'}</td>
          <td>{run.deliveries.length ? <ul className="research-list">{run.deliveries.map((delivery) => <li key={`${delivery.signalId}:${delivery.channelId}`}>
            {delivery.channel} · {deliveryLabel[delivery.status]}
            {delivery.status === 'retry' && delivery.nextAttemptAt && <> · <LocalTime value={delivery.nextAttemptAt} /></>}
          </li>)}</ul> : '—'}</td></tr>)}
      </DataTable> : <p className="research-muted">暂无执行记录。</p>}
    </Panel></div>
  </>;
}

export function MacroPage() {
  const { source, settings } = useLoaderData<typeof loadMacro>();
  const [vintage, setVintage] = useState<MacroSeries | null>(null);
  const [vintageDate, setVintageDate] = useState('');
  const task = useResearchAction();
  const configured = settings?.configured.includes(fredProvider);
  const invalidConfig = getFredStatus(source.statuses, 'config') === 'unavailable';
  const observations = new Map(source.macro.map((series) => [series.id, series]));
  const seriesIds = new Set([...Object.keys(macroSeries).filter((id) => getFredStatus(source.statuses, id)), ...observations.keys()]);

  return <><PageHeading title="宏观经济" />
    <div className="research-grid">
      <Panel title="最新宏观观测" action={<Link className="text-link" to="/sources">来源设置</Link>}>
        {configured === false && <p className="research-note">FRED / ALFRED 未配置。在服务端设置 <code>FRED_API_KEY</code> 并重启后可开始采集。</p>}
        {invalidConfig && <p className="research-note">最近一次研究发现 FRED API Key 格式无效。</p>}
        {seriesIds.size > 0 ? <DataTable labels={['指标', '采集状态', '数值', '观测日期', '查询版本']} caption="宏观经济观测">
          {[...seriesIds].map((id) => {
            const series = observations.get(id);
            const status = getFredStatus(source.statuses, id);
            const last = series?.observations.at(-1);
            const label = macroSeries[id] ?? series?.title ?? id;
            return <tr key={id}>
              <th scope="row">{series ? <a className="text-link" href={series.url} target="_blank" rel="noreferrer">{label}</a> : label}</th>
              <td>{status ? macroStatusLabel[status] : '—'}</td>
              <td>{formatNumber(last?.value)}{last && series?.unit === 'Percent' ? ' %' : ''}</td>
              <td>{last?.date ?? '—'}</td><td>{last?.vintageDate ?? '—'}</td>
            </tr>;
          })}
        </DataTable> : !invalidConfig && configured !== false && <p className="research-muted">
          {configured ? '等待首次采集。生成研究后可查看宏观观测。' : '暂无已归档的宏观观测，当前来源配置暂不可读取。'}
        </p>}
      </Panel>
      <Panel title="经济事件日历"><CalendarList releases={source.calendar} /></Panel>
      <Panel title="历史版本回查"><form className="research-form" onSubmit={(event) => {
        event.preventDefault();
        const data = new FormData(event.currentTarget);
        const asOf = String(data.get('asOf'));
        void task.execute(async () => {
          setVintage(null);
          const result = await readResearch<MacroSeries>(`/macro/${String(data.get('series'))}?asOf=${encodeURIComponent(asOf)}`);
          setVintage(result); setVintageDate(asOf);
        });
      }}><label className="research-field"><span>宏观序列</span><select name="series">{Object.entries(macroSeries).map(([value, label]) => <option value={value} key={value}>{label}</option>)}</select></label>
        <label className="research-field"><span>截至日期</span><input name="asOf" type="date" max={new Date(Date.now() - 86_400_000).toISOString().slice(0, 10)} required /></label>
        <div><button className="research-primary" type="submit" disabled={task.busy}>查询 ALFRED</button></div>
      </form><Feedback {...task} />
        {vintage && <div className="research-subsection"><h3>截至 {vintageDate} 可用的观测</h3>
          {vintage.observations.length ? <DataTable labels={['观测日期', '数值', '查询版本']} caption="宏观历史版本">
            {vintage.observations.slice(-12).reverse().map((row) => <tr key={row.date}><th scope="row">{row.date}</th><td>{formatNumber(row.value)}</td><td>{row.vintageDate}</td></tr>)}
          </DataTable> : <p className="research-muted">此次查询未返回观测。</p>}
        </div>}
      </Panel>
    </div>
  </>;
}

export function WorkspacePage() {
  const result = useLoaderData<typeof loadWorkspace>();
  const feedback = useActionData<typeof submitWorkspace>();
  const busy = useNavigation().formMethod === 'POST';
  return <><PageHeading title="AI 研究工作台" />
    <Panel title="向本地研究资料提问"><Form className="research-form" method="post">
      <label className="research-field"><span>研究问题</span><textarea name="question" rows={4} required maxLength={240} placeholder="例如：BTC 与 QQQ 近期是否分化？哪些材料挑战了存储芯片主题？" /></label>
      <div><button className="research-primary" type="submit" disabled={busy}>{busy ? '正在检索…' : '开始研究'}</button></div>
    </Form><Feedback problem={feedback?.problem} /></Panel>
    {result && <WorkspaceAnswer key={result.id} result={result} />}
  </>;
}

function WorkspaceAnswer({ result }: { result: WorkspaceResult }) {
  const location = useLocation();
  const navigate = useNavigate();
  const drawer = useRef<HTMLDialogElement>(null);
  const closeButton = useRef<HTMLButtonElement>(null);
  const evidenceId = new URLSearchParams(location.hash.slice(1)).get('evidence');
  const selected = evidenceId === null ? undefined : result.evidence.find(({ id }) => id === evidenceId);
  const openedFromAnswer = location.state?.workspaceEvidence === result.id;
  const evidenceLink: EvidenceLinkFor = (id) => ({
    to: { search: location.search, hash: `#evidence=${encodeURIComponent(id)}` },
    replace: evidenceId !== null, preventScrollReset: true,
    state: { workspaceEvidence: evidenceId === null || openedFromAnswer ? result.id : null },
  });

  useEffect(() => {
    const panel = drawer.current;
    if (!panel) return;
    if (evidenceId === null) {
      panel.close();
      return;
    }
    if (!panel.open) panel.showModal();
    panel.scrollTop = 0;
    closeButton.current?.focus();
  }, [evidenceId]);

  function closeEvidence() {
    if (openedFromAnswer) void navigate(-1);
    else void navigate({ search: location.search }, { replace: true, preventScrollReset: true });
  }

  return <div className="research-subsection">
    <Panel title={result.reading.headline} action={<MethodLabel method={result.method} />}>
      <p className="research-meta">保存于 <UtcTime value={result.createdAt} /></p>
      <p className="research-note">{result.question}</p>
      <Claims items={result.reading.summary} evidence={result.evidence} evidenceLink={evidenceLink} />
      {result.tools.length > 0 && <div className="research-subsection"><h3>本地工具结果</h3><ul className="research-list">
        {result.tools.map((finding, index) => <li className="research-list-item" key={`${finding.title}-${index}`}>
          <strong>{finding.title}</strong><p>{finding.text}<EvidenceLinks ids={finding.evidenceIds} evidence={result.evidence} evidenceLink={evidenceLink} /></p>
          {finding.url && /^\/history\/[a-f0-9]{32}$/.test(finding.url) && <Link className="text-link" to={finding.url}>查看报告 ↗</Link>}
          {safeSourceUrl(finding.url) && <a className="text-link" href={safeSourceUrl(finding.url) ?? undefined} target="_blank" rel="noreferrer">打开官方来源 ↗</a>}
        </li>)}
      </ul></div>}
      {result.reading.risks.length > 0 && <div className="research-subsection"><h3>风险</h3><Claims items={result.reading.risks} evidence={result.evidence} evidenceLink={evidenceLink} /></div>}
      {result.reading.nextChecks.length > 0 && <div className="research-subsection"><h3>下一步核对</h3><Claims items={result.reading.nextChecks} evidence={result.evidence} evidenceLink={evidenceLink} /></div>}
      {result.limitations.map((item) => <p key={item} className="research-muted">{item}</p>)}
      {result.reportId && <Link className="text-link" to={`/history/${result.reportId}`}>基础研究报告 ↗</Link>}
    </Panel>
    <dialog ref={drawer} className="research-panel workspace-evidence" aria-labelledby="workspace-evidence-title"
      onCancel={(event) => { event.preventDefault(); closeEvidence(); }}>
      <div className="research-panel-heading">
        <h2 id="workspace-evidence-title">引用证据</h2>
        <button ref={closeButton} className="secondary-button" type="button" onClick={closeEvidence}>返回问答</button>
      </div>
      {selected ? <ul className="research-list"><EvidenceRow item={selected} evidence={result.evidence} evidenceLink={evidenceLink} /></ul>
        : <p>找不到本次问答的证据。</p>}
    </dialog>
  </div>;
}

export function SourcesPage() {
  const settings = useLoaderData<typeof loadSettings>();
  const configured = settings.configured.includes(fredProvider);
  const otherSources = settings.configured.filter((name) => name !== fredProvider);
  return <><PageHeading title="数据源管理" description="凭据由服务端环境配置。" />
    <div className="research-stack"><Panel title="当前数据源配置">
      <dl className="research-facts research-source-config">
        <div><dt>{fredProvider}</dt><dd>{configured ? '已配置' : <>未配置。在服务端设置 <code>FRED_API_KEY</code> 并重启后可开始采集。</>}</dd></div>
        {otherSources.length > 0 && <div><dt>其他已启用来源</dt><dd>{otherSources.join('、')}</dd></div>}
        <div><dt>研究标的</dt><dd>{settings.instruments.join('、')}</dd></div>
      </dl>
      {settings.conditionId && <p><Link className="text-link" to={`/prediction-markets/${settings.conditionId}`}>已配置的 Polymarket 观察市场 ↗</Link></p>}
    </Panel><Panel title="最近一次研究的来源状态"><SourcesTable items={settings.statuses} /></Panel>
      <Panel title="CPI 公告事件研究" action={<Link className="text-link" to="/lab">前往历史回放</Link>}>
        <p className="research-note">公告索引随应用提供，运行回放时使用 Kibot 访客接口取数。无需账号或 API Key。{' '}
          <a className="text-link" href="https://www.kibot.com/license.html" target="_blank" rel="noreferrer">Kibot 使用许可</a></p>
        <SourcesTable items={settings.cpiStudySources} />
        {settings.cpiStudySources.map((source) => source.missingSessions ? <p key={source.source} className="research-note">
          {sourceLabel[source.source]} 缺少 {source.missingSessions} 个窗口交易日。</p> : null)}
      </Panel>
    </div>
  </>;
}

function WatchlistPanel({ settings, instruments }: { settings: Settings; instruments: Instrument[] }) {
  const [query, setQuery] = useState('');
  const [checked, setChecked] = useState<{ id: string; source?: string } | null>(null);
  const task = useResearchAction();
  const search = query.trim().toLowerCase();
  const matches = search ? instruments.filter(({ id, name }) => `${id} ${name}`.toLowerCase().includes(search)) : [];
  return <Panel title="关注标的">
    <dl className="research-facts"><div><dt>当前关注</dt><dd>{settings.instruments.join('、') || '暂无关注标的'}</dd></div></dl>
    {settings.unknownInstruments.length > 0 && <p className="research-feedback is-error" role="alert">
      关注列表中的标的 {settings.unknownInstruments.join('、')} 未注册。
    </p>}
    <label className="research-field"><span>搜索标的</span><input type="search" value={query} maxLength={120}
      onChange={(event) => setQuery(event.target.value)} placeholder="代码、名称或标的 ID" /></label>
    {search && (matches.length ? <DataTable caption="匹配的标的" labels={['标的', '交易所', '币种', '关注']}>
      {matches.map((item) => <tr key={item.id}>
        <th scope="row">{item.symbol} · {item.name}</th><td>{item.mic ?? '加密现货'}</td><td>{item.currency}</td>
        <td>{settings.instruments.includes(item.id) ? '已关注' : <button className="research-primary" type="button"
          aria-label={`验证并添加 ${item.symbol}`} disabled={task.busy} onClick={() => void task.execute(async () => {
            setChecked({ id: item.id });
            const source = await writeResearch<SourceMeta>('/settings/watchlist', { instrumentId: item.id });
            await task.refresh();
            setChecked({ id: item.id, source: sourceLabel[source.source] ?? source.source });
          })}>验证并添加</button>}</td>
      </tr>)}
    </DataTable> : <p className="research-feedback is-error" role="status">未找到已注册标的。</p>)}
    <Feedback message={checked?.source ? `已关注 ${checked.id}，行情来源为${checked.source}。` : task.busy ? '正在验证行情来源…' : ''}
      problem={task.problem && checked ? `${checked.id} ${task.problem}` : ''} />
  </Panel>;
}

export function SettingsPage() {
  const { settings, instruments } = useLoaderData<typeof loadInstrumentSettings>();
  const [modelTest, setModelTest] = useState<ModelDiagnostic | null>(null);
  const task = useResearchAction();
  return <><PageHeading title="系统设置" />
    <div className="research-stack">
      <Panel title="运行配置"><dl className="research-facts">
        <div><dt>研究模式</dt><dd>单用户 · 只读</dd></div><div><dt>后台调度</dt><dd>{settings.automatic ? '启用' : '暂停'}</dd></div>
        <div><dt>Apprise 通知</dt><dd>{settings.notify ? '已配置' : '未配置'}</dd></div>
        <div><dt>更改配置</dt><dd>编辑部署的环境变量后重启服务。<Link className="text-link" to="/agents">管理自动研究任务</Link></dd></div>
      </dl></Panel>
      <WatchlistPanel settings={settings} instruments={instruments} />
      <Panel title="研究模型" action={settings.localModel && <button className="research-primary" type="button" disabled={task.busy}
        onClick={() => void task.execute(async () => {
          setModelTest(null);
          setModelTest(await writeResearch<ModelDiagnostic>('/settings/model-test'));
        })}>{task.busy ? '正在测试…' : '测试连接与输出'}</button>}>
        <dl className="research-facts">
          <div><dt>自部署模型</dt><dd>{settings.localModel ?? (settings.modelConfigError
            ? <>配置无效，使用本地规则。请检查 <code>{settings.modelConfigError}</code>。</>
            : '未配置，使用本地规则。')}</dd></div>
        </dl>
        <p className="research-note">设置 <code>RICHMAN_LOCAL_MODEL_URL</code> 和 <code>RICHMAN_LOCAL_MODEL</code> 可启用研究报告和工作台的模型解读。<code>OPENAI_API_KEY</code> 仅控制单标的云端解读。</p>
        {modelTest && <p className="research-feedback" role="status">{modelDiagnosticLabel(modelTest)}</p>}
        <Feedback {...task} />
      </Panel>
    </div>
  </>;
}
