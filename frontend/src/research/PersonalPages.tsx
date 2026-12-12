import { useState } from 'react';
import type { FormEvent } from 'react';
import { Link, useLoaderData, useNavigate, useSearchParams } from 'react-router';
import { FixtureBadge, UtcTime } from '../shared/display';
import { stockPath } from '../stocks/contract';
import type { loadLab, loadPortfolio, loadPrediction } from './api';
import { readResearch, runCpiStudy, writeResearch } from './api';
import type { Backtest, CpiStudy, EventStudy, ExecutionRule, Metrics, Position, PredictionDraft, PredictionRecord, Settings, SimulationUnavailableReason } from './contract';
import { CpiStudyFields, cpiRequest } from './CpiStudyFields';
import { CpiStudyResult } from './CpiStudyResult';
import { getMacroSource, hasMacroProvider, macroSeries } from './macroSources';
import { citedInstruments, claimPath, predictionPath } from './researchActions';
import {
  ArchivedClaim, CalendarList, DataTable, EventList, EvidenceLinks, Feedback, InstrumentOptions, PageHeading, Panel, UseChosenEvidence,
  formatNumber, labelSymbol, ratio, sourceLabel, useResearchAction,
} from './ui';

const directionLabel = { bullish: '看涨', bearish: '看跌' };
const predictionStatusLabel: Record<PredictionRecord['status'], string> = {
  pending: '等待到期日线', missing_history: '缺少历史日线', source_changed: '行情来源已变化',
  baseline_revised: '冻结基准已修订', unscorable: '无法评分', awaiting_evaluation: '等待研究任务保存结果', evaluated: '已评估',
};
const executionRuleLabel: Record<ExecutionRule, string> = {
  next_open: '下个开盘', first_quote: '首个可用报价', specified_close: '指定收盘',
};
const simulationUnavailableLabel: Record<SimulationUnavailableReason, string> = {
  quote_missing: '到期前缺少发布后的同源盘中报价。',
  open_missing: '缺少指定交易时段的开盘价。',
  open_invalid: '开盘价超出当日日线的最高价或最低价。',
  close_unavailable: '指定交易日的收盘价不可用。',
};

interface MacroReplaySource {
  series: string;
  settings: Settings | null;
}

function macroReplaySourceNote({ series, settings }: MacroReplaySource) {
  if (!settings) return '无法读取宏观数据源状态。';
  if (!hasMacroProvider(settings.configured)) return '尚未启用宏观数据源。';
  switch (getMacroSource(settings.statuses, series)?.status) {
    case 'fresh': return null;
    case 'stale': return '所选指标最近一次采集失败，沿用归档观测。';
    case 'empty': return '最近一次研究中，所选指标暂无数据。';
    case 'unavailable': return '最近一次研究中，所选指标的来源暂不可用。';
    default: return '所选指标等待首次采集。生成研究后可查看采集状态。';
  }
}

function MacroReplayStatus({ source, study }: { source: MacroReplaySource; study: EventStudy }) {
  const note = macroReplaySourceNote(source);
  return <>
    {note && <p className="research-note">{note} <Link className="text-link" to="/sources">查看数据源</Link></p>}
    {study.source === 'demo' ? <p className="research-note">宏观回放需要实际行情。</p> : study.sampleCount === 0 && (
      <p className="research-note"><strong>样本不足。</strong> 已归档的观测更新与所选标的日线尚未形成完整的 {study.horizon} 个交易日回放窗口。</p>
    )}
  </>;
}

function MetricTable({ result }: { result: Metrics }) {
  return <dl className="research-metrics">
    {[['预测样本', result.sampleCount], ['已验证', result.evaluatedCount], ['方向命中率', ratio(result.hitRate)],
      ['相对基准', ratio(result.meanRelativeReturnRatio)], ['平均最大不利波动', ratio(result.meanMaxAdverseExcursionRatio)],
      ['Brier Score', formatNumber(result.brierScore)]].map(([name, value]) => <div key={name}><dt>{name}</dt><dd>{value}</dd></div>)}
  </dl>;
}

export function LabPage() {
  const { lab, instruments, latest, source, cpiProviders } = useLoaderData<typeof loadLab>();
  const [query, setQuery] = useSearchParams();
  const navigate = useNavigate();
  const evidenceReport = source?.report ?? latest;
  const assets = source ? citedInstruments(source.report.evidence, source.claim.evidenceIds)
    .filter((id) => instruments.some((item) => item.id === id)) : [];
  const hasDemoPredictions = lab.predictions.some(({ prediction }) => prediction.source === 'demo');
  const demo = hasDemoPredictions && query.get('data') === 'demo';
  const statistics = demo ? lab.demoStatistics : lab.statistics;
  const predictions = lab.predictions.filter(({ prediction }) => (prediction.source === 'demo') === demo);
  const [backtest, setBacktest] = useState<Backtest | null>(null);
  const [eventReplay, setEventReplay] = useState<{ study: EventStudy; macro?: MacroReplaySource } | null>(null);
  const [executionRule, setExecutionRule] = useState<ExecutionRule>('next_open');
  const [cpiStudy, setCpiStudy] = useState<CpiStudy | null>(null);
  const study = eventReplay?.study;
  const macroReplay = eventReplay?.macro;
  const replayMode = query.get('replay') ?? 'price';
  const record = useResearchAction();
  const replay = useResearchAction();
  function selectSamples(samples: 'demo' | 'live') {
    const next = new URLSearchParams(query);
    if (samples === 'demo') next.set('data', 'demo');
    else next.delete('data');
    setQuery(next);
  }
  function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const data = new FormData(event.currentTarget);
    const evidenceIds = data.getAll('evidenceIds').map(String);
    const draft: PredictionDraft = {
      instrumentId: String(data.get('instrumentId')), direction: String(data.get('direction')) as PredictionDraft['direction'],
      horizon: Number(data.get('horizon')), probability: Number(data.get('probability')) / 100,
      feeBpsPerSide: Number(data.get('feeBpsPerSide')),
      executionRule, executionCloseDate: data.get('executionCloseDate')?.toString() || null,
      signalType: String(data.get('signalType')), modelVersion: String(data.get('modelVersion')),
      evidenceIds, evidenceReportId: evidenceIds.length ? evidenceReport?.id ?? null : null,
      sourceClaim: source?.reference ?? null, judgment: String(data.get('judgment') ?? '').trim() || null,
      invalidationConditions: String(data.get('conditions') ?? '').split('\n').map((line) => line.trim()).filter(Boolean),
    };
    void record.execute(async () => {
      const result = await writeResearch<PredictionRecord>('/lab/predictions', draft);
      if (source) await navigate(predictionPath(result.prediction.id), { replace: true });
      else if ((result.prediction.source === 'demo') === demo) await record.refresh();
      else selectSamples(result.prediction.source === 'demo' ? 'demo' : 'live');
    }, '已冻结预测基线，后台研究会评估到期结果。');
  }
  const predictionForm = <form className="research-form" key={source ? claimPath(source.reference) : 'manual'} onSubmit={submit}>
    <div className="research-fields">
      <label className="research-field"><span>标的</span><select name="instrumentId" defaultValue={assets.length === 1 ? assets[0] : ''} required>
        <option value="">选择标的</option><InstrumentOptions items={instruments} /></select></label>
      <label className="research-field"><span>预测方向</span><select name="direction" defaultValue={source ? '' : 'bullish'} required>
        <option value="">选择方向</option><option value="bullish">看涨</option><option value="bearish">看跌</option></select></label>
      <label className="research-field"><span>预测期限（交易日）</span><input name="horizon" type="number" min={1} max={60} defaultValue={5} required /></label>
      <label className="research-field"><span>方向概率（%）</span><input name="probability" type="number" min={0} max={100} defaultValue={source ? '' : 65} step="0.1" required /></label>
      <label className="research-field"><span>信号类型</span><input name="signalType" defaultValue={source ? 'report' : 'manual'} required maxLength={160} /></label>
      <label className="research-field"><span>模型版本</span><input name="modelVersion" defaultValue={source ? source.report.model ?? 'rules' : 'manual'} required maxLength={160} /></label>
      <label className="research-field"><span>模拟执行规则</span><select name="executionRule" value={executionRule}
        onChange={(event) => setExecutionRule(event.target.value as ExecutionRule)}>
        {Object.entries(executionRuleLabel).map(([rule, name]) => <option value={rule} key={rule}>{name}</option>)}
      </select></label>
      {executionRule === 'specified_close' && <label className="research-field"><span>模拟入场收盘日</span>
        <input name="executionCloseDate" type="date" required /></label>}
      <label className="research-field"><span>模拟费用（每边基点）</span><input name="feeBpsPerSide" type="number" min={0} max={10000} step="any" defaultValue={0} required /></label>
    </div>
    <p className="research-meta">方向以发布前可用的最近完整日线收盘为基准。模拟按所选规则入场，到期收盘退出。
      {executionRule === 'first_quote' && ' 使用到期前归档的同源盘中报价，报价时点须晚于发布。'}
      {executionRule === 'specified_close' && ' 按标的交易日历确定收盘时间。美股日线用美东交易日期，加密日线用 UTC 日期。'}
    </p>
    <label className="research-field"><span>预测判断</span><textarea name="judgment" rows={3} maxLength={450} defaultValue={source?.claim.text ?? ''} required={!!source} /></label>
    <UseChosenEvidence items={evidenceReport?.evidence ?? []} selected={source?.claim.evidenceIds} />
    <label className="research-field"><span>失效条件（每行一项）</span><textarea name="conditions" rows={2} /></label>
    <div className="research-actions"><button className="research-primary" disabled={record.busy} type="submit">{source ? '确认保存预测' : '保存预测'}</button>
      {source && !record.busy && <Link className="text-link" to={claimPath(source.reference)} replace>取消草稿</Link>}</div><Feedback {...record} />
  </form>;
  if (source) return <><PageHeading title="预测与回测" /><Panel title="方向预测草稿"><ArchivedClaim source={source} />{predictionForm}</Panel></>;
  return <><PageHeading title="预测与回测" />
    {hasDemoPredictions && (
      <div className="research-periods" role="group" aria-label="预测样本范围">
        <button type="button" aria-pressed={!demo} onClick={() => selectSamples('live')}>实际行情</button>
        <button type="button" aria-pressed={demo} onClick={() => selectSamples('demo')}>本地样例</button>
      </div>
    )}
    <div className="research-stack">
      <Panel title="预测表现" action={demo && <FixtureBadge />}><MetricTable result={statistics} />
        <details className="research-details"><summary>概率校准与分组表现</summary>
          <DataTable caption="概率校准" labels={['预测概率区间', '已验证样本', '平均概率', '实际命中率']}>
            {statistics.calibration.map((bucket) => <tr key={bucket.lowerProbability}><th scope="row">{ratio(bucket.lowerProbability)} 至 {ratio(bucket.upperProbability)}</th>
              <td>{bucket.sampleCount}</td><td>{ratio(bucket.meanProbability)}</td><td>{ratio(bucket.hitRate)}</td></tr>)}
          </DataTable>
          {Object.entries({ '信号类型': statistics.bySignalType, '模型版本': statistics.byModelVersion }).map(([label, groups]) => Object.keys(groups).length > 0 && (
            <DataTable key={label} caption={`按${label}比较`} labels={[label, '已验证 / 样本', '命中率', '相对基准', '最大不利波动', 'Brier Score']}>
              {Object.entries(groups).map(([group, value]) => <tr key={group}><th scope="row">{group}</th><td>{value.evaluatedCount} / {value.sampleCount}</td>
                <td>{ratio(value.hitRate)}</td><td>{ratio(value.meanRelativeReturnRatio)}</td><td>{ratio(value.meanMaxAdverseExcursionRatio)}</td><td>{formatNumber(value.brierScore)}</td></tr>)}
            </DataTable>))}
        </details>
      </Panel>
      <div className="research-grid">
        <Panel title="记录预测">{predictionForm}</Panel>
        <Panel title="历史回放"><form className="research-form" onSubmit={(event) => {
          event.preventDefault();
          const data = new FormData(event.currentTarget);
          if (replayMode === 'cpi') {
            const request = cpiRequest(data);
            const next = new URLSearchParams(query);
            for (const [key, value] of Object.entries(request)) {
              if (value) next.set(key, String(value));
              else next.delete(key);
            }
            if (next.toString() !== query.toString()) setQuery(next, { replace: true, preventScrollReset: true });
            setCpiStudy(null);
            void replay.execute(async () => setCpiStudy(await runCpiStudy(request)));
            return;
          }
          const params = new URLSearchParams({ instrument: String(data.get('instrument')), horizon: String(data.get('horizon')) });
          void replay.execute(async () => {
            if (replayMode === 'macro') {
              setEventReplay(null);
              const series = String(data.get('series'));
              params.set('series', series);
              const [study, settings] = await Promise.all([
                readResearch<EventStudy>(`/lab/macro-study?${params}`),
                readResearch<Settings>('/settings').catch(() => null),
              ]);
              setEventReplay({ study, macro: { series, settings } });
            } else if (replayMode === 'event') {
              setEventReplay(null);
              const start = String(data.get('start') ?? '');
              const end = String(data.get('end') ?? '');
              if (start && end && start > end) throw new Error('invalid_archive_date_range');
              if (start) params.set('start', start);
              if (end) params.set('end', end);
              params.set('q', String(data.get('q') ?? ''));
              setEventReplay({ study: await readResearch<EventStudy>(`/lab/event-study?${params}`) });
            } else {
              params.set('lookback', String(data.get('lookback')));
              setBacktest(await readResearch<Backtest>(`/lab/backtest?${params}`));
            }
          });
        }}><label className="research-field"><span>回放方法</span><select value={replayMode} disabled={replay.busy} onChange={(event) => {
          const next = new URLSearchParams(query);
          next.set('replay', event.target.value);
          setQuery(next, { replace: true, preventScrollReset: true });
          setCpiStudy(null);
          setEventReplay(null);
          replay.clearFeedback();
        }}>
          <option value="price">连续同向价格规则</option><option value="event">本地归档新闻事件</option>
          <option value="macro">归档宏观观测更新</option><option value="cpi">CPI 公告事件研究</option></select></label>
          {replayMode === 'cpi' ? (
            <CpiStudyFields query={query} providers={cpiProviders} key={query.toString()} />
          ) : <>
            <label className="research-field"><span>标的</span><select name="instrument" required><option value="">选择标的</option><InstrumentOptions items={instruments} /></select></label>
            <div className="research-fields">
              {replayMode === 'event' && <label className="research-field"><span>事件关键词（可选）</span><input name="q" maxLength={120} /></label>}
              {replayMode === 'price' && <label className="research-field"><span>连续同向天数</span><input name="lookback" type="number" min={1} max={30} defaultValue={3} required /></label>}
              {replayMode === 'macro' && <label className="research-field"><span>宏观指标</span><select name="series">
                {Object.entries(macroSeries).map(([value, label]) => <option value={value} key={value}>{label}</option>)}
              </select></label>}
              <label className="research-field"><span>观察期限（交易日）</span><input name="horizon" type="number" min={1} max={60} defaultValue={5} required /></label>
            </div>
            {replayMode === 'event' && <fieldset className="research-fieldset">
              <legend>事件可用日期（UTC，可选，含当天）</legend>
              <div className="research-fields">
                <label className="research-field"><span>开始日期</span><input name="start" type="date" /></label>
                <label className="research-field"><span>结束日期</span><input name="end" type="date" /></label>
              </div>
            </fieldset>}
          </>}
          <div><button className="research-primary" type="submit" disabled={replay.busy}>
            {replayMode === 'cpi' ? (replay.busy ? '正在读取公告与复权日线…' : '运行 CPI 公告事件研究')
              : replay.busy ? '正在回测…' : '运行回测'}
          </button></div><Feedback {...replay} />
        </form>
          {replayMode === 'cpi' && <div role="status" aria-atomic="true">
            {replay.busy ? <span className="sr-only">正在读取公告与复权日线。</span>
              : cpiStudy && <p className="research-note">已确认 {cpiStudy.expectedSamples} 期公告。<a className="text-link" href="#cpi-result">查看各期限结果</a></p>}
          </div>}
          {study && (replayMode === 'event' || replayMode === 'macro') && <div className="research-subsection">
            <div className="research-row-title">
              <h3>{labelSymbol(study.instrumentId)} · {macroReplay ? `宏观回放 · ${macroSeries[macroReplay.series]}` : '事件回放'}</h3>
              {study.source === 'demo' && <FixtureBadge />}
            </div>
            <p role="status">候选事件 {study.candidateCount} · 有效样本 {study.sampleCount}
              {(!macroReplay || study.sampleCount > 0) && ` · 平均标的收益 ${ratio(study.meanReturnRatio)}`}</p>
            {macroReplay && <MacroReplayStatus source={macroReplay} study={study} />}
            {study.limitations.map((item) => <p className="research-muted" key={item}>{item}</p>)}
            {study.samples.length > 0 && <DataTable labels={['事件', '实际可知时间', '入场', '到期', '收益']} caption={macroReplay ? '宏观回放样本' : '事件回放样本'}>
              {study.samples.slice(0, 12).map((sample) => <tr key={sample.evidenceId}><th scope="row">{sample.title}<EvidenceLinks ids={[sample.evidenceId]} /></th>
                <td><UtcTime value={sample.availableAt} /></td><td>{sample.entryDate}</td><td>{sample.endDate}</td><td>{ratio(sample.returnRatio)}</td></tr>)}
            </DataTable>}
            {study.exclusions.length > 0 && <details className="research-details" open>
              <summary>排除原因（{study.exclusions.length} 条）</summary>
              <ul className="research-list">
                {study.exclusions.map((item) => <li className="research-list-item" key={item.evidenceId}>
                  <strong>{item.title}</strong><EvidenceLinks ids={[item.evidenceId]} />
                  <p>{item.reason === 'missing_sessions' ? `缺少 ${item.missingSessions.join('、')} 的日线` : '交易日历不可用'}</p>
                  {item.entryDate && item.endDate && <p className="research-muted">预期入场 {item.entryDate} · 预期到期 {item.endDate}</p>}
                  <p className="research-muted">实际可知时间 <UtcTime value={item.availableAt} /></p>
                </li>)}
              </ul>
            </details>}
          </div>}
          {backtest && replayMode === 'price' && <div className="research-subsection"><div className="research-row-title"><h3>{labelSymbol(backtest.instrumentId)} · {sourceLabel[backtest.source] ?? backtest.source}</h3>
            {backtest.source === 'demo' && <FixtureBadge />}</div>
            <p>{backtest.rule}</p>
            <DataTable caption="按信号归档口径统计" labels={['信号依据', '样本数', '命中率', '平均方向收益']}>
              {Object.entries({ '时点归档': backtest.pointInTime, '回溯': backtest.retrospective }).map(([label, group]) => (
                <tr key={label}><th scope="row">{label}</th><td>{group.sampleCount}</td><td>{ratio(group.hitRate)}</td>
                  <td>{ratio(group.meanDirectionalReturnRatio)}</td></tr>))}
            </DataTable>
            {backtest.limitations.map((item) => <p className="research-muted" key={item}>{item}</p>)}
            {backtest.samples.length > 0 && <details className="research-details"><summary>最近的样本</summary>
              <DataTable caption="历史价格回放样本" labels={['信号日期', '信号依据', '入场', '到期', '方向', '标的收益']}>
                {backtest.samples.slice(-12).reverse().map((sample) => <tr key={sample.signalDate}><th scope="row">{sample.signalDate}</th>
                  <td>{sample.retrospective ? '缺少时点归档' : '时点归档'}</td><td>{sample.entryDate}</td>
                  <td>{sample.endDate}</td><td>{directionLabel[sample.direction]}</td><td>{ratio(sample.returnRatio)}</td></tr>)}
              </DataTable></details>}
          </div>}
        </Panel>
      </div>
      {cpiStudy && replayMode === 'cpi' && <CpiStudyResult study={cpiStudy} />}
      <Panel title="预测记录">{predictions.length ? <DataTable caption="预测记录及到期评估" labels={['标的', '预测', '冻结基准', '状态 / 结果', '判断与证据']}>
        {predictions.map(({ prediction, evaluation, status }) => <tr key={prediction.id}><th scope="row"><Link className="text-link" to={stockPath(prediction.instrumentId)}>{labelSymbol(prediction.instrumentId)}</Link></th>
          <td>{directionLabel[prediction.direction]} · {ratio(prediction.probability)} · {prediction.horizon} 日<br />
            <span className="research-muted">{prediction.signalType} · {prediction.modelVersion}</span></td>
          <td>{prediction.baselineDate} · {formatNumber(prediction.baselineClose)}<br /><UtcTime value={prediction.createdAt} /></td>
          <td>{evaluation ? <>{evaluation.hit ? '方向命中' : '方向未命中'} · {prediction.window ? '目标收益' : '标的收益'} {ratio(evaluation.returnRatio)}<br />
            {evaluation.simulation && <>模拟扣费收益 {ratio(evaluation.simulation.netReturnRatio)}<br /></>}
            {evaluation.simulationUnavailableReason && <>模拟无法成交 · {simulationUnavailableLabel[evaluation.simulationUnavailableReason]}<br /></>}
            Brier {formatNumber(evaluation.brierScore)}</>
            : predictionStatusLabel[status]}</td>
          <td><Link className="text-link" to={predictionPath(prediction.id)}>{evaluation ? '回查判断与结果' : '查看预测判断'}</Link>
            {prediction.invalidationConditions.length > 0 && <><br />{prediction.invalidationConditions.join('、')}</>}
            <EvidenceLinks ids={prediction.evidenceIds} reportId={prediction.evidenceReportId ?? undefined}
              evidence={!prediction.evidenceReportId || prediction.evidenceReportId === latest?.id ? latest?.evidence : undefined} /></td></tr>)}
      </DataTable> : <p className="research-muted">当前样本范围暂无预测。</p>}</Panel>
    </div>
  </>;
}

export function PredictionPage() {
  const { record: { prediction, evaluation, status }, source, evidence } = useLoaderData<typeof loadPrediction>();
  const forecastWindow = prediction.window;
  const demo = prediction.source === 'demo';
  return <><PageHeading title={`${labelSymbol(prediction.instrumentId)} 预测记录`}>
    <Link className="text-link" to={demo ? '/lab?data=demo' : '/lab'}>返回预测记录</Link>
  </PageHeading><div className="research-grid">
    <Panel title="发布时的判断" action={demo && <FixtureBadge />}>
      {prediction.judgment && prediction.judgment !== source?.claim.text && <p>{prediction.judgment}</p>}
      {source && <div className="research-subsection"><h3>原研究判断</h3><ArchivedClaim source={source} /></div>}
      <dl className="research-facts">
        <div><dt>预测目标</dt><dd>{directionLabel[prediction.direction]} · {ratio(prediction.probability)} · {prediction.horizon} 个交易日</dd></div>
        <div><dt>发布时间</dt><dd><UtcTime value={prediction.createdAt} /></dd></div>
        <div><dt>行情来源</dt><dd>{sourceLabel[prediction.source] ?? prediction.source}</dd></div>
        <div><dt>{forecastWindow ? '冻结目标基准' : '冻结基线（旧口径）'}</dt><dd>{prediction.baselineDate} · {formatNumber(prediction.baselineClose)}</dd></div>
        {forecastWindow && <>
          <div><dt>模拟执行规则</dt><dd>{executionRuleLabel[prediction.executionRule]}</dd></div>
          {prediction.executionRule === 'next_open' && <div><dt>模拟入场开盘</dt><dd><UtcTime value={forecastWindow.firstOpenAt} /></dd></div>}
          {prediction.executionCloseAt && <div><dt>指定入场收盘</dt><dd><UtcTime value={prediction.executionCloseAt} /></dd></div>}
          <div><dt>目标到期收盘</dt><dd>{forecastWindow.endDate} · <UtcTime value={forecastWindow.endAt} /></dd></div>
          <div><dt>模拟费用</dt><dd>每边 {formatNumber(prediction.feeBpsPerSide)} 基点</dd></div>
        </>}
        {prediction.evidenceIds.length > 0 && <div><dt>保存时的证据</dt><dd>
          <EvidenceLinks ids={prediction.evidenceIds} evidence={evidence} reportId={prediction.evidenceReportId ?? undefined} />
        </dd></div>}
        {prediction.invalidationConditions.length > 0 && <div><dt>失效条件</dt><dd>{prediction.invalidationConditions.join('、')}</dd></div>}
      </dl>
    </Panel>
    <Panel title="到期评估">{evaluation ? <><dl className="research-facts">
      <div><dt>方向</dt><dd>{evaluation.hit ? '命中' : '未命中'}</dd></div>
      <div><dt>{forecastWindow ? '方向评估基准' : '评估起点（旧口径）'}</dt><dd>{evaluation.entryDate} · {formatNumber(evaluation.entryClose)} · <UtcTime value={evaluation.entryAt} /></dd></div>
      <div><dt>到期收盘</dt><dd>{evaluation.endDate} · {formatNumber(evaluation.endClose)} · <UtcTime value={evaluation.endAt} /></dd></div>
      <div><dt>{forecastWindow ? '目标收益' : '标的收益'}</dt><dd>{ratio(evaluation.returnRatio)}</dd></div>
      <div><dt>相对基准</dt><dd>{ratio(evaluation.relativeReturnRatio)}</dd></div>
      <div><dt>最大不利波动</dt><dd>{ratio(evaluation.maxAdverseExcursionRatio)}</dd></div>
      <div><dt>Brier Score</dt><dd>{formatNumber(evaluation.brierScore)}</dd></div>
    </dl>{evaluation.simulation && <div className="research-subsection"><h3>模拟成交</h3><dl className="research-facts">
      <div><dt>入场价与时点</dt><dd>{formatNumber(evaluation.simulation.entryPrice)} · <UtcTime value={evaluation.simulation.entryAt ?? forecastWindow?.firstOpenAt ?? null} />
        {evaluation.simulation.entryEvidenceId && <EvidenceLinks ids={[evaluation.simulation.entryEvidenceId]} />}</dd></div>
      <div><dt>扣费前方向收益</dt><dd>{ratio(evaluation.simulation.grossReturnRatio)}</dd></div>
      <div><dt>双边费用占入场名义金额</dt><dd>{ratio(evaluation.simulation.feeRatio)}</dd></div>
      <div><dt>模拟扣费收益</dt><dd>{ratio(evaluation.simulation.netReturnRatio)}</dd></div>
    </dl></div>}{evaluation.simulationUnavailableReason && <div className="research-subsection"><h3>模拟无法成交</h3>
      <p>{simulationUnavailableLabel[evaluation.simulationUnavailableReason]}</p></div>}
    </> : <p className="research-muted">{predictionStatusLabel[status]}</p>}</Panel>
  </div></>;
}

export function PortfolioPage() {
  const { portfolio, instruments, theses } = useLoaderData<typeof loadPortfolio>();
  const { analysis } = portfolio;
  const [selected, setSelected] = useState<Position | null>(null);
  const [remove, setRemove] = useState<string | null>(null);
  const task = useResearchAction();
  const csv = useResearchAction();
  function save(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const data = new FormData(event.currentTarget);
    const position: Position = {
      instrumentId: String(data.get('instrumentId')), quantity: Number(data.get('quantity')),
      entryPrice: data.get('entryPrice') ? Number(data.get('entryPrice')) : null, sector: String(data.get('sector') || '未分类'),
      leverage: Number(data.get('leverage') || 1), thesisId: String(data.get('thesisId') || '') || null,
    };
    void task.execute(async () => {
      await writeResearch('/portfolio/positions', position, 'PUT');
      setSelected(null);
      await task.refresh();
    }, '持仓已保存。最近可用快照会用于估值。');
  }
  return <><PageHeading title="个人持仓"><Link className="text-link" to="/">更新研究行情</Link></PageHeading>
    <div className="research-stack">
      <Panel title="持仓与收益" action={<span className="research-muted">时效核对 <UtcTime value={portfolio.freshnessCheckedAt} /></span>}>
        {analysis.demoPositionCount > 0 && <p className="research-note"><FixtureBadge /> {analysis.demoPositionCount} 条持仓使用样例价格。</p>}
        {analysis.missingPositionCount > 0 && <p className="research-note">{analysis.missingPositionCount} 条持仓缺少行情。下一轮研究将覆盖已登记标的。</p>}
        {analysis.leveragedPositionCount > 0 && <p className="research-note">{analysis.leveragedPositionCount} 条持仓标记有杠杆情景放大。</p>}
        {analysis.positions.length ? <DataTable caption="个人持仓与每日收益贡献" labels={['标的', '数量', '市值', '浮动损益', '单日贡献', '收盘价时点', '当前时效', '操作']}>
          {analysis.positions.map((position) => <tr key={position.instrumentId}><th scope="row"><Link className="text-link" to={stockPath(position.instrumentId)}>{labelSymbol(position.instrumentId)}</Link></th>
            <td>{position.quantity}</td><td>{formatNumber(position.marketValue)} {position.currency}</td><td>{formatNumber(position.unrealizedPnl)} · {ratio(position.unrealizedReturnRatio)}</td>
            <td>{ratio(position.day?.contributionRatio)}</td>
            <td>{position.priceDate && <>{position.priceDate}<br /></>}<UtcTime value={position.priceAt} /></td>
            <td>{{ demo: '本地样例', fresh: sourceLabel.fresh, stale: sourceLabel.stale, missing: '待采集' }[position.status]}</td>
            <td><button className="research-inline-button" type="button" onClick={() => setSelected(position)}>编辑</button>
              <button className="research-inline-button" type="button" onClick={() => setRemove(position.instrumentId)}>移除</button></td></tr>)}
        </DataTable> : <p className="research-muted">尚未登记持仓。</p>}
        {remove && <div className="research-actions research-subsection"><p>移除 {labelSymbol(remove)} 的持仓记录？</p>
          <button className="secondary-button" type="button" disabled={task.busy} onClick={() => void task.execute(async () => {
            await writeResearch(`/portfolio/positions/${encodeURIComponent(remove)}`, undefined, 'DELETE');
            setRemove(null); await task.refresh();
          }, '持仓已移除。')}>确认移除</button><button className="secondary-button" type="button" onClick={() => setRemove(null)}>取消</button></div>}
        <Feedback {...task} />
      </Panel>
      {[...Object.entries(analysis.byCurrency).map(([currency, summary]) => ({ currency, summary, sample: false })),
        ...Object.entries(analysis.demoByCurrency).map(([currency, summary]) => ({ currency, summary, sample: true }))].map(({ currency, summary, sample }) =>
        <Panel key={`${currency}-${sample}`} title={`${currency} · ${formatNumber(summary.marketValue)}`} action={sample && <FixtureBadge />}>
        <p className="research-note">{summary.pricedPositionCount} 条估值 · {summary.stalePositionCount} 条过期 · 最早报价 <UtcTime value={summary.oldestPriceAt} /></p>
        <div className="research-grid">
          <DataTable caption={`${currency} 行业暴露`} labels={['行业', '市值', '敞口']}>
            {Object.entries(summary.sectorExposures).map(([name, sector]) => <tr key={name}><th scope="row">{name}</th><td>{formatNumber(sector.marketValue)}</td><td>{ratio(sector.weightRatio)}</td></tr>)}
          </DataTable>
          <DataTable caption={`${currency} 压力测试`} labels={['压力情景', '估计损益', '估计收益率']}>
            {analysis.scenarioDefinitions.map((scenario) => { const impact = summary.scenarioImpacts[scenario.id]; return <tr key={scenario.id}><th scope="row">{scenario.label}</th><td>{formatNumber(impact?.pnl)}</td><td>{ratio(impact?.returnRatio)}</td></tr>; })}
          </DataTable>
        </div>
        {summary.dailyAttributions.length > 0 && <details className="research-details"><summary>同区间归因与基准</summary>
          <DataTable caption={`${currency} 同区间归因`} labels={['截至时间', '组合收益', '基准收益', '相对收益', '行业贡献']}>
            {summary.dailyAttributions.map((row) => <tr key={row.endAt}><th scope="row"><UtcTime value={row.endAt} /></th><td>{ratio(row.returnRatio)}</td>
              <td>{ratio(row.benchmarkReturnRatio)}</td><td>{ratio(row.relativeReturnRatio)}</td>
              <td>{Object.entries(row.bySector).map(([name, sector]) => `${name} ${ratio(sector.contributionRatio)}`).join(' / ')}</td></tr>)}
          </DataTable></details>}
      </Panel>)}
      {analysis.correlations.length > 0 && <Panel title="收益相关性"><DataTable caption="持仓和基准相关性" labels={['标的组合', '共同样本', '相关系数']}>
        {analysis.correlations.map((item) => <tr key={`${item.instrumentId}-${item.otherInstrumentId}`}><th scope="row">{labelSymbol(item.instrumentId)} / {labelSymbol(item.otherInstrumentId)}</th><td>{item.sampleCount}</td><td>{formatNumber(item.correlation)}</td></tr>)}
      </DataTable></Panel>}
      <div className="research-grid">
        <Panel title={selected ? `编辑 ${labelSymbol(selected.instrumentId)}` : '手动录入持仓'}>
          <form className="research-form" key={selected?.instrumentId ?? 'add'} onSubmit={save}>
            <label className="research-field"><span>标的</span><select name="instrumentId" required defaultValue={selected?.instrumentId ?? ''}>
              <option value="">选择标的</option><InstrumentOptions items={selected ? instruments.filter((item) => item.id === selected.instrumentId) : instruments} /></select></label>
            <div className="research-fields"><label className="research-field"><span>持有数量</span><input required name="quantity" type="number" min={0.000000000001} step="any" defaultValue={selected?.quantity} /></label>
              <label className="research-field"><span>单位成本</span><input name="entryPrice" type="number" min={0.000000000001} step="any" defaultValue={selected?.entryPrice ?? ''} /></label>
              <label className="research-field"><span>行业</span><input name="sector" maxLength={160} defaultValue={selected?.sector ?? ''} placeholder="例如：科技" /></label>
              <label className="research-field"><span>压力情景乘数</span><input name="leverage" type="number" min="0.01" max={10} step="any" defaultValue={selected?.leverage ?? 1} /></label></div>
            <label className="research-field"><span>关联投资主题</span><select name="thesisId" defaultValue={selected?.thesisId ?? ''}><option value="">不关联</option>
              {theses.map((thesis) => <option key={thesis.id} value={thesis.id}>{thesis.title}</option>)}</select></label>
            <div className="research-actions"><button type="submit" disabled={task.busy} className="research-primary">保存持仓</button>{selected &&
              <button type="button" className="secondary-button" onClick={() => setSelected(null)}>新建持仓</button>}</div>
          </form>
        </Panel>
        <Panel title="导入 CSV"><form className="research-form" onSubmit={(event) => {
          event.preventDefault();
          const file = new FormData(event.currentTarget).get('file');
          if (file instanceof File && file.size) void csv.execute(async () => {
            await writeResearch('/portfolio/import', { csv: await file.text() });
            await csv.refresh();
          }, '持仓已导入。');
        }}><p className="research-muted">UTF-8 文件至少包含 instrumentId 和 quantity。同一标的更新已有持仓。</p>
          <label className="research-field"><span>选择持仓 CSV</span><input type="file" name="file" accept=".csv,text/csv" required /></label>
          <div><button className="research-primary" type="submit" disabled={csv.busy}>导入持仓</button></div><Feedback {...csv} />
        </form></Panel>
        <Panel title="相关情报"><EventList events={portfolio.events} detailed /></Panel>
        <Panel title="风险日历"><CalendarList releases={portfolio.calendar} /></Panel>
      </div>
      <details className="research-details"><summary>估值、归因与压力测试口径</summary><ul className="research-claims">{analysis.limitations.map((limit) => <li key={limit}>{limit}</li>)}</ul></details>
    </div>
  </>;
}
