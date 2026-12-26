import { formatPrice } from '../shared/price';
import { companyPath, supportsCompany } from './company/contract';
import { useEffect, useLayoutEffect, useRef, useState } from 'react';
import type { FormEvent } from 'react';
import { flushSync } from 'react-dom';
import { BriefcaseBusiness, FileUp, History, Pencil, Plus, TimerReset, Trash2, Wallet } from 'lucide-react';
import { Link, useLoaderData, useLocation, useNavigate, useSearchParams } from 'react-router';
import { AssetIcon } from '../shared/AssetIcon';
import { DateInput } from '../shared/date-field';
import { FixtureBadge, UtcTime } from '../shared/display';
import { PageHeading } from '../shared/page-heading';
import { LoadingSkeleton, StatePanel } from '../shared/states';
import { Notice } from '../shared/surfaces';
import { RefreshNotice, usePageRefresh } from '../shared/pageRefresh';
import { quoteLabel, quoteSources } from '../stocks/latestQuote';
import type { HoldingQuote } from './liveValuation';
import { stockPath } from '../stocks/contract';
import type { Instrument } from '../stocks/contract';
import { InstrumentPicker } from '../stocks/InstrumentPicker';
import { useInstrumentCatalog } from '../stocks/DirectoryLookup';
import type { Refresh } from '../shared/pageRefresh';
import { MarketRefresh } from './MarketRefresh';
import type { loadLab, loadPortfolio, loadPrediction } from './api';
import { readPortfolioPage, readResearch, runCpiStudy, writeResearch } from './api';
import type { Backtest, CpiStudy, CurrencyAnalysis, EventStudy, ExecutionRule, Metrics, Position, PositionAnalysis, PredictionDraft, PredictionRecord, Settings, SimulationUnavailableReason } from './contract';
import { CpiStudyFields, cpiRequest } from './CpiStudyFields';
import { CpiStudyResult } from './CpiStudyResult';
import { StrategyResult } from './StrategyResult';
import { getMacroSource, hasMacroProvider, macroSeries } from './macroSources';
import { citedInstruments, claimPath, predictionPath } from './researchActions';
import {
  ArchivedClaim, CalendarList, DataTable, EventList, EvidenceLinks, Feedback, InstrumentOptions, Panel, UseChosenEvidence,
  formatNumber, labelSymbol, ratio, signed, sourceLabel, useResearchAction,
} from './ui';
import { AmountPrivacy, useHiddenAmounts } from './AmountPrivacy';
import { CurrencyPanel, FinancePanels, valuationGroups } from './FinancePanels';
import { useQuoteMode } from './useQuoteMode';
import { DashboardQuotes } from './DashboardQuote';
import { useLivePortfolio } from './useLiveValuation';
import { PositionPreview, validPositionNumber } from './PositionPreview';
import type { PositionInputs } from './PositionPreview';
import { ExportPositions, PositionImport } from './PositionImport';
import { PositionActivity, PositionTradeDialog, ledgerAmount } from './PositionActivity';
import type { TradeDraft } from './PositionActivity';
import './personal.css';
import './finance-records.css';

const directionLabel = { bullish: '看涨', bearish: '看跌' };
const predictionStatusLabel: Record<PredictionRecord['status'], string> = {
  pending: '等待到期日线', missing_history: '缺少历史日线', source_changed: '行情来源已变化',
  baseline_revised: '冻结基准已修订', unscorable: '无法评分', awaiting_evaluation: '等待研究任务保存结果', evaluated: '已评估',
};
const positionStatusLabel = { demo: '本地样例', fresh: '收盘', stale: '历史收盘', missing: '待采集' };
const executionRuleLabel: Record<ExecutionRule, string> = {
  next_open: '下个开盘', first_quote: '首个可用报价', specified_close: '指定收盘',
};
const simulationUnavailableLabel: Record<SimulationUnavailableReason, string> = {
  quote_missing: '到期前缺少发布后的同源盘中报价。',
  open_missing: '缺少指定交易时段的开盘价。',
  open_invalid: '开盘价超出当日日线的最高价或最低价。',
  close_unavailable: '指定交易日的收盘价不可用。',
};
const replayMethods = [
  { id: 'price', name: '价格规则', detail: '连续同向交易日' },
  { id: 'event', name: '新闻事件', detail: '本地归档情报' },
  { id: 'macro', name: '宏观观测', detail: '归档指标更新' },
  { id: 'cpi', name: 'CPI 公告', detail: 'SOXX 相对 QQQ' },
] as const;
type ReplayMethod = (typeof replayMethods)[number]['id'];

function ReturnRatio({ value }: { value: number | null | undefined }) {
  const direction = value == null || value === 0 ? undefined : value > 0 ? 'up' : 'down';
  return <span className="research-delta" data-direction={direction}>{ratio(value)}</span>;
}

function PositionPrice({ row, quote }: { row: PositionAnalysis; quote?: HoldingQuote }) {
  const move = quote?.movement;
  const source = row.source && (quoteSources[row.source] ?? sourceLabel[row.source] ?? row.source);
  return <>
    <td className="portfolio-asof">
      {row.priceAt && <strong>{formatPrice(quote?.price ?? row.close)} {row.currency}</strong>}
      <span className="research-tag" title={source ?? undefined}>
        {quote ? quoteLabel(quote) : positionStatusLabel[row.status]}
      </span>
      {row.priceAt && <small><UtcTime value={row.priceAt} seconds={!!quote} /></small>}
    </td>
    <td className="table-number record-value"><small className="record-label" aria-hidden="true">市值</small>
      {formatNumber(row.marketValue)} <small>{row.currency}</small>
      {move && <span className="research-delta position-move" title={`按当前数量，对比 ${move.from.slice(0, 16).replace('T', ' ')} UTC 收盘价`}
        data-direction={move.change ? move.change > 0 ? 'up' : 'down' : undefined}>
        {quote.session === 'afterhours' ? '盘后变动' : '较前收'} {move.change > 0 && '+'}{formatNumber(move.change)}
      </span>}
    </td>
  </>;
}

function PositionWeight({ weight }: { weight?: number }) {
  return <td className="table-number record-weight"><small className="record-label" aria-hidden="true">组内权重</small>{ratio(weight)}
    {weight !== undefined && <span className="sector-track portfolio-weight" aria-hidden="true">
      <span style={{ width: `${weight * 100}%` }} />
    </span>}
  </td>;
}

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
    {note && <Notice tone="warning">{note} <Link className="text-link" to="/sources">查看数据源</Link></Notice>}
    {study.source === 'demo' ? <Notice>宏观回放需要实际行情。</Notice> : study.sampleCount === 0 && (
      <Notice tone="warning"><strong>样本不足。</strong> 已归档的观测更新与所选标的日线尚未形成完整的 {study.horizon} 个交易日回放窗口。</Notice>
    )}
  </>;
}

function PredictionMetrics({ result }: { result: Metrics }) {
  return <dl className="research-metrics prediction-metrics">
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
  const requestedDirection = query.get('direction');
  const preset = !source && (requestedDirection === 'bullish' || requestedDirection === 'bearish') &&
    instruments.some(item => item.id === query.get('instrument') && item.assetClass === 'equity')
    ? { instrument: query.get('instrument')!, direction: requestedDirection } : null;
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
  const replayMode: ReplayMethod = replayMethods.find(({ id }) => id === query.get('replay'))?.id ?? 'price';
  const record = useResearchAction();
  const replay = useResearchAction();
  const replayResult = replayMode === 'cpi' ? cpiStudy : replayMode === 'price' ? backtest : study;
  const showReplaySkeleton = replay.busy && !replayResult;
  const replayLoadingLabel = replayMode === 'cpi' ? '正在读取公告与复权日线…' : '正在回测…';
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
  const predictionForm = <form className="research-form" key={source ? claimPath(source.reference) :
    preset ? preset.instrument + preset.direction : 'manual'} onSubmit={submit} onChange={record.clearProblem}>
    {preset && <p className="research-meta">已带入标的与个人方向。请独立填写概率并核对期限，保存后才会开始验证。</p>}
    <div className="research-grid">
      <fieldset className="research-fieldset" disabled={record.busy}>
        <legend>预测参数与模拟执行</legend>
        <div className="research-fields">
          <label className="research-field"><span>标的</span><select name="instrumentId" defaultValue={assets.length === 1 ? assets[0] : preset?.instrument ?? ''} required>
            <option value="">选择标的</option><InstrumentOptions items={instruments} /></select></label>
          <label className="research-field"><span>预测方向</span><select name="direction" defaultValue={source ? '' : preset?.direction ?? 'bullish'} required>
            <option value="">选择方向</option><option value="bullish">看涨</option><option value="bearish">看跌</option></select></label>
          <label className="research-field"><span>预测期限（交易日）</span><input name="horizon" type="number" min={1} max={60} defaultValue={5} required /></label>
          <label className="research-field"><span>方向概率（%）</span><input name="probability" type="number" inputMode="decimal" min={0} max={100} defaultValue={source || preset ? '' : 65} step="0.1" required /></label>
          <label className="research-field"><span>信号类型</span><input name="signalType" defaultValue={source ? 'report' : 'manual'} required maxLength={160} /></label>
          <label className="research-field"><span>模型版本</span><input name="modelVersion" defaultValue={source ? source.report.model ?? 'rules' : 'manual'} required maxLength={160} /></label>
          <label className="research-field"><span>模拟执行规则</span><select name="executionRule" value={executionRule}
            onChange={(event) => setExecutionRule(event.target.value as ExecutionRule)}>
            {Object.entries(executionRuleLabel).map(([rule, name]) => <option value={rule} key={rule}>{name}</option>)}
          </select></label>
          {executionRule === 'specified_close' && <label className="research-field"><span>模拟入场收盘日</span>
            <DateInput name="executionCloseDate" required /></label>}
          <label className="research-field"><span>模拟费用（每边基点）</span><input name="feeBpsPerSide" type="number" min={0} max={10000} step="any" defaultValue={0} required /></label>
        </div>
        <p className="research-meta">方向以发布前可用的最近完整日线收盘为基准。模拟按所选规则入场，到期收盘退出。
          {executionRule === 'first_quote' && ' 使用到期前归档的同源盘中报价，报价时点须晚于发布。'}
          {executionRule === 'specified_close' && ' 按标的交易日历确定收盘时间。美股日线用美东交易日期，加密日线用 UTC 日期。'}
        </p>
      </fieldset>
      <fieldset className="research-fieldset" disabled={record.busy}>
        <legend>判断与证据</legend>
        <label className="research-field"><span>预测判断</span><textarea name="judgment" rows={3} maxLength={450} defaultValue={source?.claim.text ?? ''} required={!!source} /></label>
        <UseChosenEvidence items={evidenceReport?.evidence ?? []} selected={source?.claim.evidenceIds} />
        <label className="research-field"><span>失效条件（每行一项）</span><textarea name="conditions" rows={2} /></label>
      </fieldset>
    </div>
    <div className="research-actions"><button className="research-primary" aria-busy={record.busy} disabled={record.busy} type="submit">
      {record.busy ? '正在保存预测…' : source ? '确认保存预测' : '保存预测'}</button>
      {source && !record.busy && <Link className="text-link" to={claimPath(source.reference)} replace>取消草稿</Link>}</div><Feedback {...record} />
  </form>;
  if (source) return <>
    <PageHeading title="预测与回测" description="核对原研究判断与证据后，保存方向预测。" />
    <Panel title="方向预测草稿"><ArchivedClaim source={source} />{predictionForm}</Panel>
  </>;
  return <><PageHeading title="预测与回测" description="核对方向预测的到期表现，或用历史行情和已归档事件回放研究规则。">
    <a className="research-primary" href="#prediction-form"><Plus size={16} aria-hidden="true" />记录预测</a>
    <a className="research-ghost-link" href="#historical-replay"><TimerReset size={16} aria-hidden="true" />历史回放</a>
  </PageHeading>
    <div className="research-stack personal-workspace">
      <Panel title="预测表现" action={hasDemoPredictions && <div className="research-actions">
        <div className="research-periods" role="group" aria-label="预测样本范围">
          <button type="button" aria-pressed={!demo} onClick={() => selectSamples('live')}>实际行情</button>
          <button type="button" aria-pressed={demo} onClick={() => selectSamples('demo')}>本地样例</button>
        </div>
        {demo && <FixtureBadge />}
      </div>}>
        <PredictionMetrics result={statistics} />
        <details className="research-details"><summary>概率校准与分组表现</summary>
          <DataTable caption="概率校准" labels={['预测概率区间', '已验证样本', '平均概率', '实际命中率']} numericColumns={[1, 2, 3]}>
            {statistics.calibration.map((bucket) => <tr key={bucket.lowerProbability}><th scope="row">{ratio(bucket.lowerProbability)} 至 {ratio(bucket.upperProbability)}</th>
              <td className="table-number">{bucket.sampleCount}</td><td className="table-number">{ratio(bucket.meanProbability)}</td><td className="table-number">{ratio(bucket.hitRate)}</td></tr>)}
          </DataTable>
          {Object.entries({ '信号类型': statistics.bySignalType, '模型版本': statistics.byModelVersion }).map(([label, groups]) => Object.keys(groups).length > 0 && (
            <DataTable key={label} caption={`按${label}比较`} labels={[label, '已验证 / 样本', '命中率', '相对基准', '最大不利波动', 'Brier Score']}>
              {Object.entries(groups).map(([group, value]) => <tr key={group}><th scope="row">{group}</th><td>{value.evaluatedCount} / {value.sampleCount}</td>
                <td>{ratio(value.hitRate)}</td><td>{ratio(value.meanRelativeReturnRatio)}</td><td>{ratio(value.meanMaxAdverseExcursionRatio)}</td><td>{formatNumber(value.brierScore)}</td></tr>)}
            </DataTable>))}
        </details>
      </Panel>
      <Panel title="预测记录">{predictions.length ? <DataTable caption="预测记录及到期评估" labels={['标的', '预测', '冻结基准', '状态 / 结果', '判断与证据']}>
        {predictions.map(({ prediction, evaluation, status }) => <tr key={prediction.id}><th scope="row"><Link className="text-link" to={stockPath(prediction.instrumentId)}>{labelSymbol(prediction.instrumentId)}</Link></th>
          <td>{directionLabel[prediction.direction]} · {ratio(prediction.probability)} · {prediction.horizon} 日<br />
            <span className="research-muted">{prediction.signalType} · {prediction.modelVersion}</span></td>
          <td>{prediction.baselineDate} · {formatPrice(prediction.baselineClose)}<br /><UtcTime value={prediction.createdAt} /></td>
          <td>{evaluation ? <>
            <span className="research-delta" data-direction={evaluation.hit ? 'up' : 'down'}>{evaluation.hit ? '方向命中' : '方向未命中'}</span><br />
            {prediction.window ? '目标收益' : '标的收益'} <ReturnRatio value={evaluation.returnRatio} /><br />
            {evaluation.simulation && <>模拟扣费收益 <ReturnRatio value={evaluation.simulation.netReturnRatio} /><br /></>}
            {evaluation.simulationUnavailableReason && <>模拟无法成交 · {simulationUnavailableLabel[evaluation.simulationUnavailableReason]}<br /></>}
            <span className="research-muted">Brier {formatNumber(evaluation.brierScore)}</span></>
            : <span className="research-tag nature-report">{predictionStatusLabel[status]}</span>}</td>
          <td><Link className="text-link" to={predictionPath(prediction.id)}>{evaluation ? '回查判断与结果' : '查看预测判断'}</Link>
            {prediction.invalidationConditions.length > 0 && <><br />{prediction.invalidationConditions.join('、')}</>}
            <EvidenceLinks ids={prediction.evidenceIds} reportId={prediction.evidenceReportId ?? undefined}
              evidence={!prediction.evidenceReportId || prediction.evidenceReportId === latest?.id ? latest?.evidence : undefined} /></td></tr>)}
      </DataTable> : <StatePanel layout="compact" title="当前样本范围暂无预测"
        actions={<a className="secondary-button" href="#prediction-form">记录预测</a>} />}</Panel>
      <div className="personal-anchor" id="prediction-form" tabIndex={-1} role="region" aria-label="记录预测">
        <Panel title="记录预测">{predictionForm}</Panel>
      </div>
      <div className="personal-anchor" id="historical-replay" tabIndex={-1} role="region" aria-label="历史回放">
        <Panel title="历史回放"><form className="research-form" onChange={() => {
          replay.clearProblem();
          if (backtest) setBacktest(null);
        }} onSubmit={(event) => {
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
            void replay.execute(async () => setCpiStudy(await runCpiStudy(request)));
            return;
          }
          const params = new URLSearchParams({ instrument: String(data.get('instrument')), horizon: String(data.get('horizon')) });
          void replay.execute(async () => {
            if (replayMode === 'macro') {
              const series = String(data.get('series'));
              params.set('series', series);
              const [study, settings] = await Promise.all([
                readResearch<EventStudy>(`/lab/macro-study?${params}`),
                readResearch<Settings>('/settings').catch(() => null),
              ]);
              setEventReplay({ study, macro: { series, settings } });
            } else if (replayMode === 'event') {
              const start = String(data.get('start') ?? '');
              const end = String(data.get('end') ?? '');
              if (start && end && start > end) throw new Error('invalid_archive_date_range');
              if (start) params.set('start', start);
              if (end) params.set('end', end);
              params.set('q', String(data.get('q') ?? ''));
              setEventReplay({ study: await readResearch<EventStudy>(`/lab/event-study?${params}`) });
            } else {
              params.set('lookback', String(data.get('lookback')));
              params.set('feeBpsPerSide', String(data.get('feeBpsPerSide')));
              const split = String(data.get('splitDate') ?? '');
              if (split) params.set('splitDate', split);
              params.set('pointInTimeOnly', String(data.get('pointInTimeOnly') === 'true'));
              setBacktest(null);
              setBacktest(await readResearch<Backtest>(`/lab/backtest?${params}`));
            }
          });
        }}>
          <fieldset className="replay-methods" disabled={replay.busy}>
            <legend>回放方法</legend>
            <div className="replay-method-grid">
              {replayMethods.map(({ id: method, name, detail }) => (
                <label className="replay-method" key={method}>
                  <input type="radio" name="replayMethod" value={method} checked={replayMode === method} onChange={() => {
                    const next = new URLSearchParams(query);
                    next.set('replay', method);
                    setQuery(next, { replace: true, preventScrollReset: true });
                    setEventReplay(null);
                    replay.clearFeedback();
                  }} />
                  <span><strong>{name}</strong><small>{detail}</small></span>
                </label>
              ))}
            </div>
          </fieldset>
          {replayMode === 'cpi' ? (
            <fieldset className="research-form personal-fields" disabled={replay.busy} aria-label="CPI 回放参数">
              <CpiStudyFields query={query} providers={cpiProviders} key={query.toString()} />
            </fieldset>
          ) : <fieldset className="research-form personal-fields" disabled={replay.busy} aria-label="回放参数">
            <div className="research-fields">
              <label className="research-field"><span>标的</span><select name="instrument" required><option value="">选择标的</option><InstrumentOptions items={instruments} /></select></label>
              {replayMode === 'event' && <label className="research-field"><span>事件关键词（可选）</span><input name="q" maxLength={120} /></label>}
              {replayMode === 'price' && <label className="research-field"><span>连续同向天数</span><input name="lookback" type="number" min={1} max={30} defaultValue={2} required /></label>}
              {replayMode === 'macro' && <label className="research-field"><span>宏观指标</span><select name="series">
                {Object.entries(macroSeries).map(([value, label]) => <option value={value} key={value}>{label}</option>)}
              </select></label>}
              <label className="research-field"><span>观察期限（交易日）</span><input name="horizon" type="number" min={1} max={60} defaultValue={5} required /></label>
              {replayMode === 'price' && <label className="research-field"><span>回放费用（每边基点）</span>
                <input name="feeBpsPerSide" type="number" inputMode="decimal" min={0} max={10000} step="any" defaultValue={0} required /></label>}
              {replayMode === 'price' && <>
                <label className="research-field"><span>样本内截止日（含当天）</span><DateInput name="splitDate" /></label>
                <label className="research-field"><span>策略信号范围</span><select name="pointInTimeOnly">
                  <option value="false">时点归档与回溯</option><option value="true">仅时点归档</option>
                </select></label>
              </>}
            </div>
            {replayMode === 'price' && <p className="research-note">截止日留空时，前 70% 的日线用于样本内回测，其余用于样本外验证。每边 1 基点等于成交金额的 0.01%。</p>}
            {replayMode === 'event' && <fieldset className="research-fieldset">
              <legend>事件可用日期（UTC，可选，含当天）</legend>
              <div className="research-fields">
                <label className="research-field"><span>开始日期</span><DateInput name="start" /></label>
                <label className="research-field"><span>结束日期</span><DateInput name="end" /></label>
              </div>
            </fieldset>}
          </fieldset>}
          <div><button className="research-primary" type="submit" aria-busy={replay.busy} disabled={replay.busy}>
            {replay.busy ? replayLoadingLabel : replay.problem ? '重试回放' : replayMode === 'cpi' ? '运行 CPI 公告事件研究' : '运行回测'}
          </button></div>
        </form>
          <Feedback {...replay} />
          {showReplaySkeleton && <LoadingSkeleton variant="table" label={replayLoadingLabel} />}
          <div role="status" aria-atomic="true">
            {replay.busy ? !showReplaySkeleton && <span className="sr-only">{replayLoadingLabel}</span>
              : replayMode === 'cpi' && cpiStudy ? <Notice className="personal-run-status">
                已确认 {cpiStudy.expectedSamples} 期公告。<a className="text-link" href="#cpi-result">查看各期限结果</a>
              </Notice>
              : replayMode === 'price' && backtest ? <span className="sr-only">价格回放样本 {backtest.sampleCount} 条。</span>
              : study && <span className="sr-only">候选事件 {study.candidateCount}，有效样本 {study.sampleCount}。</span>}
          </div>
          {cpiStudy && replayMode === 'cpi' && <CpiStudyResult study={cpiStudy} />}
          {study && (replayMode === 'event' || replayMode === 'macro') && <div className="research-subsection personal-result">
            <div className="research-row-title">
              <h3>{labelSymbol(study.instrumentId)} · {macroReplay ? `宏观回放 · ${macroSeries[macroReplay.series]}` : '事件回放'}</h3>
              {study.source === 'demo' && <FixtureBadge />}
            </div>
            <dl className="research-metrics">
              <div><dt>候选事件</dt><dd>{study.candidateCount}</dd></div>
              <div><dt>有效样本</dt><dd>{study.sampleCount}</dd></div>
              {(!macroReplay || study.sampleCount > 0) && <div><dt>平均标的收益</dt><dd><ReturnRatio value={study.meanReturnRatio} /></dd></div>}
            </dl>
            {macroReplay && <MacroReplayStatus source={macroReplay} study={study} />}
            {study.limitations.map((item) => <p className="research-muted" key={item}>{item}</p>)}
            {study.samples.length > 0 && <DataTable labels={['事件', '实际可知时间', '入场', '到期', '收益']} caption={macroReplay ? '宏观回放样本' : '事件回放样本'}>
              {study.samples.slice(0, 12).map((sample) => <tr key={sample.evidenceId}><th scope="row">{sample.title}<EvidenceLinks ids={[sample.evidenceId]} /></th>
                <td><UtcTime value={sample.availableAt} /></td><td>{sample.entryDate}</td><td>{sample.endDate}</td><td><ReturnRatio value={sample.returnRatio} /></td></tr>)}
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
          {backtest && replayMode === 'price' && <div className="research-subsection personal-result">
            <div className="research-row-title"><h3>{labelSymbol(backtest.instrumentId)} · {sourceLabel[backtest.source] ?? backtest.source}</h3>
              {backtest.source === 'demo' && <FixtureBadge />}
            </div>
            <p className="research-meta">
              {backtest.lastSessionDate ? <>日线截至 <time dateTime={backtest.lastSessionDate}>{backtest.lastSessionDate}</time></> : '暂无可用日线'}
              {' · '}每边费用 {backtest.feeBpsPerSide} 基点
            </p>
            <p className="research-muted">{backtest.rule}</p>
            <StrategyResult replay={backtest} />
            <h3>全部信号统计</h3>
            <p className="research-muted">以下统计按单次信号计算，包含重叠窗口和回溯样本，不受策略信号范围影响。</p>
            <DataTable caption="按信号归档口径统计" stickyFirst numericColumns={[1, 2, 3, 4, 5, 6]}
              labels={['信号依据', '样本数', '命中率', '平均方向毛收益', '平均方向净收益', '平均做多净收益', '平均净超额']}>
              {Object.entries({ '时点归档': backtest.pointInTime, '回溯': backtest.retrospective }).map(([label, group]) => (
                <tr key={label}><th scope="row">{label}</th><td className="table-number">{group.sampleCount}</td><td className="table-number">{ratio(group.hitRate)}</td>
                  <td className="table-number"><ReturnRatio value={group.meanDirectionalReturnRatio} /></td>
                  <td className="table-number"><ReturnRatio value={group.meanNetDirectionalReturnRatio} /></td>
                  <td className="table-number"><ReturnRatio value={group.meanNetLongReturnRatio} /></td>
                  <td className="table-number">{signed(group.meanExcessReturnRatio === null ? null : group.meanExcessReturnRatio * 100, 'pp')}</td></tr>))}
            </DataTable>
            {backtest.limitations.map((item) => <p className="research-muted" key={item}>{item}</p>)}
            {backtest.samples.length > 0 && <details className="research-details"><summary>最近的样本</summary>
              <DataTable caption="历史价格回放样本" stickyFirst numericColumns={[5, 6, 7, 8]}
                labels={['信号日期', '信号依据', '入场', '到期', '方向', '方向毛收益', '双边费用', '方向净收益', '做多净收益']}>
                {backtest.samples.slice(-12).reverse().map((sample) => <tr key={sample.signalDate}><th scope="row">{sample.signalDate}</th>
                  <td>{sample.retrospective ? '缺少时点归档' : '时点归档'}</td><td>{sample.entryDate}</td>
                  <td>{sample.endDate}</td><td>{directionLabel[sample.direction]}</td>
                  <td className="table-number"><ReturnRatio value={sample.directionalReturnRatio} /></td>
                  <td className="table-number">{ratio(sample.feeRatio)}</td>
                  <td className="table-number"><ReturnRatio value={sample.netDirectionalReturnRatio} /></td>
                  <td className="table-number"><ReturnRatio value={sample.netLongReturnRatio} /></td></tr>)}
              </DataTable></details>}
          </div>}
        </Panel>
      </div>
    </div>
  </>;
}

export function PredictionPage() {
  const { record: { prediction, evaluation, status }, source, evidence } = useLoaderData<typeof loadPrediction>();
  const forecastWindow = prediction.window;
  const demo = prediction.source === 'demo';
  return <><PageHeading title={`${labelSymbol(prediction.instrumentId)} 预测记录`}
    description="对照到期评估、模拟成交与发布时保存的研究判断。">
    <Link className="research-ghost-link" to={demo ? '/lab?data=demo' : '/lab'}>返回预测记录</Link>
    <Link className="research-ghost-link" to={stockPath(prediction.instrumentId)}>查看标的行情</Link>
  </PageHeading>
    <div className="research-stack personal-workspace">
      <Panel title="到期评估" action={<div className="research-actions">
        <span className={`research-tag${evaluation ? '' : ' nature-report'}`}>{predictionStatusLabel[status]}</span>
        {demo && <FixtureBadge />}
      </div>}>
        {evaluation ? <>
          <dl className="research-metrics">
            <div><dt>方向</dt><dd className="research-delta" data-direction={evaluation.hit ? 'up' : 'down'}>{evaluation.hit ? '命中' : '未命中'}</dd></div>
            <div><dt>{forecastWindow ? '目标收益' : '标的收益'}</dt><dd><ReturnRatio value={evaluation.returnRatio} /></dd></div>
            <div><dt>相对基准</dt><dd><ReturnRatio value={evaluation.relativeReturnRatio} /></dd></div>
            <div><dt>最大不利波动</dt><dd>{ratio(evaluation.maxAdverseExcursionRatio)}</dd></div>
            <div><dt>Brier Score</dt><dd>{formatNumber(evaluation.brierScore)}</dd></div>
          </dl>
          <div className="research-grid">
            <div className="research-subsection">
              <h3>评估价格与时点</h3>
              <dl className="research-facts">
                <div><dt>{forecastWindow ? '方向评估基准' : '评估起点（旧口径）'}</dt><dd>{evaluation.entryDate} · {formatPrice(evaluation.entryClose)} · <UtcTime value={evaluation.entryAt} /></dd></div>
                <div><dt>到期收盘</dt><dd>{evaluation.endDate} · {formatPrice(evaluation.endClose)} · <UtcTime value={evaluation.endAt} /></dd></div>
              </dl>
            </div>
            {evaluation.simulation && <div className="research-subsection"><h3>模拟成交</h3><dl className="research-facts">
              <div><dt>入场价与时点</dt><dd>{formatPrice(evaluation.simulation.entryPrice)} · <UtcTime value={evaluation.simulation.entryAt ?? forecastWindow?.firstOpenAt ?? null} />
                {evaluation.simulation.entryEvidenceId && <EvidenceLinks ids={[evaluation.simulation.entryEvidenceId]} />}</dd></div>
              <div><dt>扣费前方向收益</dt><dd><ReturnRatio value={evaluation.simulation.grossReturnRatio} /></dd></div>
              <div><dt>双边费用占入场名义金额</dt><dd>{ratio(evaluation.simulation.feeRatio)}</dd></div>
              <div><dt>模拟扣费收益</dt><dd><ReturnRatio value={evaluation.simulation.netReturnRatio} /></dd></div>
            </dl></div>}
            {evaluation.simulationUnavailableReason && <div className="research-subsection"><h3>模拟无法成交</h3>
              <Notice tone="warning">{simulationUnavailableLabel[evaluation.simulationUnavailableReason]}</Notice></div>}
          </div>
        </> : <StatePanel layout="compact" title="暂无到期评估结果" description="可在下方核对本次预测的冻结基准与证据。" />}
      </Panel>
      <div className="research-grid">
        <Panel title="发布时的判断">
          {prediction.judgment && prediction.judgment !== source?.claim.text && <p>{prediction.judgment}</p>}
          {source && <div className="research-subsection"><h3>原研究判断</h3><ArchivedClaim source={source} /></div>}
          {!prediction.judgment && !source && <p className="research-muted">未填写预测判断。</p>}
          {prediction.evidenceIds.length > 0 && <div className="research-subsection"><h3>保存时的证据</h3>
            <EvidenceLinks ids={prediction.evidenceIds} evidence={evidence} reportId={prediction.evidenceReportId ?? undefined} />
          </div>}
          {prediction.invalidationConditions.length > 0 && <div className="research-subsection"><h3>失效条件</h3>
            <ul className="research-claims">{prediction.invalidationConditions.map((condition, index) => <li key={index}>{condition}</li>)}</ul>
          </div>}
        </Panel>
        <Panel title="预测基准与执行">
          <dl className="research-facts">
            <div><dt>预测目标</dt><dd>{directionLabel[prediction.direction]} · {ratio(prediction.probability)} · {prediction.horizon} 个交易日</dd></div>
            <div><dt>发布时间</dt><dd><UtcTime value={prediction.createdAt} /></dd></div>
            <div><dt>行情来源</dt><dd>{sourceLabel[prediction.source] ?? prediction.source}</dd></div>
            <div><dt>{forecastWindow ? '冻结目标基准' : '冻结基线（旧口径）'}</dt><dd>{prediction.baselineDate} · {formatPrice(prediction.baselineClose)}</dd></div>
            {forecastWindow && <>
              <div><dt>模拟执行规则</dt><dd>{executionRuleLabel[prediction.executionRule]}</dd></div>
              {prediction.executionRule === 'next_open' && <div><dt>模拟入场开盘</dt><dd><UtcTime value={forecastWindow.firstOpenAt} /></dd></div>}
              {prediction.executionCloseAt && <div><dt>指定入场收盘</dt><dd><UtcTime value={prediction.executionCloseAt} /></dd></div>}
              <div><dt>目标到期收盘</dt><dd>{forecastWindow.endDate} · <UtcTime value={forecastWindow.endAt} /></dd></div>
              <div><dt>模拟费用</dt><dd>每边 {formatNumber(prediction.feeBpsPerSide)} 基点</dd></div>
            </>}
          </dl>
        </Panel>
      </div>
    </div>
  </>;
}

const holdingFilters = [
  { id: 'all', label: '全部持仓' }, { id: 'live', label: '实际行情' },
  { id: 'demo', label: '本地样例' }, { id: 'missing', label: '待采集' },
] as const;

const holdingOrders = [
  ['value', '组内市值 ↓'], ['profit', '浮盈率优先'], ['loss', '浮亏率优先'], ['contribution', '收盘贡献 ↓'], ['symbol', '代码 A–Z'],
] as const;

function comparePositions(order: typeof holdingOrders[number][0], a: PositionAnalysis, b: PositionAnalysis) {
  const symbols = () => labelSymbol(a.instrumentId).localeCompare(labelSymbol(b.instrumentId));
  if (order === 'symbol') return symbols();
  // Never rank notional amounts or daily contributions across currencies or pricing sources.
  const group = (item: PositionAnalysis) => item.status === 'missing' ? 2 : item.status === 'demo' ? 1 : 0;
  const source = group(a) - group(b);
  if (source) return source;
  if (order === 'value' || order === 'contribution') {
    const currency = (a.currency ?? '').localeCompare(b.currency ?? '');
    if (currency) return currency;
  }
  const metric = (item: PositionAnalysis) => order === 'value' ? item.marketValue :
    order === 'contribution' ? item.day?.contributionRatio : item.unrealizedReturnRatio;
  const x = metric(a);
  const y = metric(b);
  if (x == null || y == null) return Number(x == null) - Number(y == null) || symbols();
  return (order === 'loss' ? x - y : y - x) || symbols();
}

function SectorAllocation({ exposures, currency }: { exposures: CurrencyAnalysis['sectorExposures']; currency: string }) {
  const [selected, setSelected] = useState<string | null>(null);
  const sectors = Object.entries(exposures).sort(([, left], [, right]) => right.weightRatio - left.weightRatio);
  const active = sectors.find(([name]) => name === selected);
  if (!sectors.length) return <><h3>行业敞口</h3><StatePanel layout="compact" title="暂无可计算的行业敞口" /></>;

  return <>
    <div className="sector-allocation-heading">
      <div>
        <h3>行业敞口</h3>
        <p className="research-muted" role="status">{active
          ? <>已选 {active[0]} · {ratio(active[1].weightRatio)}</>
          : <>{sectors.length} 个已估值行业</>}</p>
      </div>
      <button className="button-quiet sector-allocation-reset" type="button" aria-pressed={!active}
        aria-label={`${currency} 全部行业`} onClick={() => setSelected(null)}>全部行业</button>
    </div>
    <ul className="sector-allocation" role="list" aria-label={`${currency} 行业敞口`}>
      {sectors.map(([name, { marketValue, weightRatio }]) => <li key={name}>
        <button type="button" aria-pressed={active?.[0] === name}
          onClick={() => setSelected((current) => current === name ? null : name)}>
          <span className="sector-name">{name}<small>{formatNumber(marketValue)} {currency}</small></span>
          <span className="sector-track" aria-hidden="true"><span style={{ width: `${Math.max(0, Math.min(1, weightRatio)) * 100}%` }} /></span>
          <strong>{ratio(weightRatio)}</strong>
        </button>
      </li>)}
    </ul>
  </>;
}

export function PortfolioPage() {
  const initial = useLoaderData<typeof loadPortfolio>();
  const [editing, setEditing] = useState(false);
  const mode = useQuoteMode(initial.mode);
  const refresh = usePageRefresh(initial.data, async (current, signal) => {
    const next = await readPortfolioPage(signal);
    if (next.portfolio.revision < current.portfolio.revision) throw new Error('old_ledger');
    return next;
  }, editing ? 0 : 60_000);
  return <>
    <RefreshNotice subject="持仓账本" refresh={refresh} />
    {mode.notice}
    <DashboardQuotes enabled={mode.live}>
      <PortfolioView {...refresh.data} refresh={refresh} onEditing={setEditing} />
    </DashboardQuotes>
  </>;
}

function PortfolioView({ portfolio: ledger, instruments: loaded, theses, onEditing, refresh }: Awaited<ReturnType<typeof readPortfolioPage>> & {
  onEditing: (active: boolean) => void; refresh: Refresh;
}) {
  const { portfolio, applied } = useLivePortfolio(ledger, loaded);
  const [instruments, include] = useInstrumentCatalog(loaded);
  const instrumentField = useRef<HTMLSelectElement>(null);
  const { analysis, revision } = portfolio;
  const [query, setQuery] = useSearchParams();
  const filter = holdingFilters.find(({ id }) => id === query.get('holdings'))?.id ?? 'all';
  const order = holdingOrders.find(([value]) => value === query.get('sort'))?.[0] ?? 'value';
  const positions = analysis.positions.filter(({ status }) =>
    filter === 'all' || status === filter || (filter === 'live' && (status === 'fresh' || status === 'stale')))
    .sort((a, b) => comparePositions(order, a, b));
  const liveCount = analysis.positions.length - analysis.demoPositionCount - analysis.missingPositionCount;
  const holdingCounts = { all: analysis.positions.length, live: liveCount, demo: analysis.demoPositionCount, missing: analysis.missingPositionCount };
  const groups = valuationGroups(analysis);
  const hasPositions = analysis.positions.length > 0;
  const hidden = useHiddenAmounts();
  const sensitive = hasPositions || portfolio.operations.items.length > 0;
  const [preview, setPreview] = useState<PositionInputs | null>();
  const weights = new Map(groups.flatMap(({ ranked }) => ranked.map(({ instrumentId, weight }) => [instrumentId, weight] as const)));
  const [selected, setSelected] = useState<(Position & { revision: number }) | null>(null);
  const [trade, setTrade] = useState<TradeDraft | null>(null);
  const [tradeMessage, setTradeMessage] = useState('');
  const held = new Set(portfolio.positions.map(({ instrumentId }) => instrumentId));
  const choices = instruments.filter(({ id }) => selected ? id === selected.instrumentId : !held.has(id));
  const { state } = useLocation();
  const draft = state?.positionDraft;
  const initial = !selected && choices.find(item => item.id === draft?.instrumentId);
  const prefill = initial && validPositionNumber(draft.quantity) ? {
    instrumentId: initial.id, quantity: draft.quantity, currency: initial.quote ?? initial.currency,
    entryPrice: validPositionNumber(draft.entryPrice) ? draft.entryPrice : null,
  } : null;
  const estimate = preview === undefined ? prefill : preview;
  const [remove, setRemove] = useState<{ id: string; revision: number } | null>(null);
  const editor = useRef<HTMLDivElement>(null);
  const removalDialog = useRef<HTMLDialogElement>(null);
  const task = useResearchAction();
  const removal = useResearchAction();
  const csv = useResearchAction();
  const savingPositions = task.busy || removal.busy || csv.busy;
  const editing = !!(trade || selected || remove || savingPositions);
  useLayoutEffect(() => onEditing(editing), [editing, onEditing]);
  useEffect(() => {
    const dialog = removalDialog.current;
    if (remove && dialog && !dialog.open) dialog.showModal();
  }, [remove]);

  function startTrade(side: TradeDraft['side'], instrumentId = '') {
    setTradeMessage('');
    setTrade({ side, instrumentId, revision });
  }

  function updateView(key: 'holdings' | 'sort', value: string) {
    const next = new URLSearchParams(query);
    if (value === (key === 'holdings' ? 'all' : 'value')) next.delete(key);
    else next.set(key, value);
    setQuery(next, { preventScrollReset: true, state });
  }

  function chooseInstrument(item: Instrument) {
    const field = instrumentField.current;
    if (!field?.form || savingPositions) return;
    flushSync(() => include(item));
    field.value = item.id;
    previewCost(field.form, item);
    field.focus({ preventScroll: true });
  }

  function previewCost(form: HTMLFormElement, chosen?: Instrument) {
    task.clearProblem();
    const data = new FormData(form);
    const item = chosen ?? choices.find(instrument => instrument.id === data.get('instrumentId'));
    const quantity = Number(data.get('quantity'));
    const entryPrice = Number(data.get('entryPrice'));
    setPreview(item && validPositionNumber(quantity) ? {
      instrumentId: item.id, currency: item.quote ?? item.currency, quantity,
      entryPrice: validPositionNumber(entryPrice) ? entryPrice : null,
    } : null);
  }

  function save(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (savingPositions) return;
    const form = event.currentTarget;
    const data = new FormData(form);
    const position: Position = {
      instrumentId: String(data.get('instrumentId')), quantity: Number(data.get('quantity')),
      entryPrice: data.get('entryPrice') ? Number(data.get('entryPrice')) : null, sector: String(data.get('sector') || '未分类'),
      leverage: Number(data.get('leverage') || 1), thesisId: String(data.get('thesisId') || '') || null,
    };
    void task.execute(async () => {
      const params = new URLSearchParams({ revision: String(selected?.revision ?? revision), createOnly: String(!selected) });
      await writeResearch(`/portfolio/positions?${params}`, position, 'PUT');
      if (!selected) form.reset();
      setPreview(undefined);
      setTradeMessage('');
      setSelected(null);
      await task.refresh();
    }, '持仓已保存。将按可用报价估值。');
  }
  useEffect(() => {
    if (hidden) {
      setTrade(null);
      setRemove(null);
      setSelected(null);
      setPreview(undefined);
      setTradeMessage('');
    }
  }, [hidden]);
  if (hidden) return <>
    <PageHeading title="个人持仓" description="金额与操作记录已隐藏。">
      <Link className="secondary-button" to="/wealth"><Wallet size={16} aria-hidden="true" />净资产</Link>
      <AmountPrivacy scope="持仓" />
    </PageHeading>
    {hasPositions ? <FinancePanels portfolio={portfolio} applied={applied} /> :
      <StatePanel title="持仓信息已隐藏" description="显示金额后可录入持仓或查看记录。" />}
  </>;
  return <><PageHeading title="个人持仓" description={hasPositions
    ? '按币种核对市值、浮动损益和风险敞口。所有买卖记录仅用于本地记账。'
    : '输入持仓或导入 CSV 即可开始估值。记录保存在本地，不会向券商下单。'}>
    <button type="button" className="research-primary" disabled={savingPositions} onClick={() => startTrade('buy')}>
      <Plus size={16} aria-hidden="true" />记录买入
    </button>
    {hasPositions && <a className="research-ghost-link" href="#position-editor" onClick={() => { setPreview(undefined); setSelected(null); }}>
      <BriefcaseBusiness size={15} aria-hidden="true" />新增持仓
    </a>}
    {!hasPositions && <Link className="research-ghost-link" to="/wealth"><Wallet size={15} aria-hidden="true" />净资产</Link>}
    <Link className="research-ghost-link" to="/risk">风险与资金</Link>
    <a className="research-ghost-link" href="#position-activity"><History size={15} aria-hidden="true" />操作记录</a>
    <a className="research-ghost-link" href="#position-import"><FileUp size={15} aria-hidden="true" />导入 CSV</a>
  </PageHeading>
    {trade && <PositionTradeDialog draft={trade} portfolio={portfolio} instruments={instruments} onClose={() => setTrade(null)}
      onSaved={(operation) => {
        setTradeMessage(`${labelSymbol(operation.instrumentId)} 已记录${operation.kind === 'buy' ? '买入' : '卖出'} ${operation.quantity}。剩余 ${operation.after?.quantity ?? 0}。${operation.realizedPnl === null ? '' : ` 已实现收益 ${ledgerAmount(operation.realizedPnl)} ${operation.currency}。`}`);
      }} />}
    <div className="research-stack personal-workspace">
      <Feedback message={tradeMessage} />
      {!hasPositions && sensitive && <div className="research-meta">操作记录金额 <AmountPrivacy scope="持仓" /></div>}
      {hasPositions && <FinancePanels portfolio={portfolio} applied={applied} />}
      {hasPositions && <Panel title="持仓与收益" action={<div className="research-periods portfolio-filters" role="group" aria-label="持仓行情范围">
        {holdingFilters.map(({ id, label }) => <button key={id} type="button" aria-pressed={id === filter}
          onClick={() => { if (id !== filter) updateView('holdings', id); }}>{label} <span>{holdingCounts[id]}</span></button>)}
      </div>}>
        <div className="research-meta portfolio-status">
          <span>归档核对 <UtcTime value={portfolio.freshnessCheckedAt} /></span>
          <MarketRefresh refresh={refresh} action="刷新估值" subject="账本" className="text-link" disabled={editing} />
          <ExportPositions rows={positions} day={portfolio.freshnessCheckedAt.slice(0, 10)} />
          <select className="field-control" aria-label="持仓排序" value={order}
            title="实际行情和样例分别排列，组内按币种区分。无可用数值的持仓排在组末。"
            onChange={event => updateView('sort', event.currentTarget.value)}>
            {holdingOrders.map(([value, name]) => <option key={value} value={value}>{name}</option>)}
          </select>
        </div>
        {(analysis.demoPositionCount > 0 || analysis.missingPositionCount > 0 || analysis.leveragedPositionCount > 0) && <div className="research-subsection portfolio-notices">
          {analysis.demoPositionCount > 0 && <Notice tone="warning"><FixtureBadge /> {analysis.demoPositionCount} 条持仓使用样例价格。</Notice>}
          {analysis.missingPositionCount > 0 && <Notice tone="warning">{analysis.missingPositionCount} 条持仓缺少行情。下一轮研究将覆盖已登记标的。</Notice>}
          {analysis.leveragedPositionCount > 0 && <Notice>{analysis.leveragedPositionCount} 条持仓标记有杠杆情景放大。</Notice>}
        </div>}
        {positions.length ? <div className="portfolio-positions finance-records"><DataTable stickyFirst numericColumns={[2, 3, 4, 5, 6]} caption="个人持仓与每日收益贡献"
          labels={['标的', '报价 / 时点', '市值', '浮动损益', '数量 / 成本', '组内权重', '收盘贡献', '操作']}>
          {positions.map((position) => <tr key={position.instrumentId}><th scope="row"><div className="portfolio-asset">
              <AssetIcon symbol={instruments.find(item => item.id === position.instrumentId)?.symbol ?? labelSymbol(position.instrumentId)} size={28} />
              <div><Link className="text-link" to={stockPath(position.instrumentId)}>{labelSymbol(position.instrumentId).replace(/-(USD|USDT)$/, '/$1')}</Link>
                <small className="portfolio-position-sector" title={position.sector}>{position.sector}</small>
              </div>
            </div></th>
            <PositionPrice row={position} quote={applied.get(position.instrumentId)} />
            <td className="table-number record-profit"><small className="record-label" aria-hidden="true">浮动损益</small>
              {formatNumber(position.unrealizedPnl)}<br /><ReturnRatio value={position.unrealizedReturnRatio} /></td>
            <td className="table-number record-units"><small className="record-label" aria-hidden="true">数量 / 成本</small>
              {position.quantity}<br /><span className="research-muted">{ledgerAmount(position.entryPrice)}</span></td>
            <PositionWeight weight={weights.get(position.instrumentId)} />
            <td className="table-number record-contribution"><small className="record-label" aria-hidden="true">收盘贡献</small>
              <ReturnRatio value={position.day?.contributionRatio} />
              {position.day && position.priceDate && <small><time dateTime={position.priceDate}>{position.priceDate}</time></small>}
            </td>
            <td className="record-actions"><div className="research-actions">
              {supportsCompany(position.instrumentId) && <Link className="text-link" to={companyPath(position.instrumentId)}>公司研究</Link>}
              <button className="button-quiet" type="button" aria-label={`加仓 ${labelSymbol(position.instrumentId)}`}
                disabled={savingPositions} onClick={() => startTrade('buy', position.instrumentId)}>加仓</button>
              <button className="button-quiet" type="button" aria-label={`减仓 ${labelSymbol(position.instrumentId)}`}
                disabled={savingPositions} onClick={() => startTrade('sell', position.instrumentId)}>减仓</button>
              <button className="icon-control" title="编辑持仓" type="button" aria-label={`编辑 ${labelSymbol(position.instrumentId)}`} disabled={savingPositions} onClick={() => {
                task.clearFeedback();
                setPreview(undefined);
                setSelected({ ...position, revision });
                editor.current?.scrollIntoView();
                editor.current?.focus({ preventScroll: true });
              }}><Pencil size={15} aria-hidden="true" /></button>
              <button className="icon-control" title="移除持仓" type="button" aria-label={`移除 ${labelSymbol(position.instrumentId)}`} disabled={savingPositions} onClick={() => {
                removal.clearFeedback();
                setRemove({ id: position.instrumentId, revision });
              }}><Trash2 size={15} aria-hidden="true" /></button>
            </div></td></tr>)}
        </DataTable></div> : <StatePanel layout="compact" title="该范围暂无持仓"
          actions={<button className="secondary-button" type="button" onClick={() => updateView('holdings', 'all')}>查看全部持仓</button>} />}
        <dialog className="ui-dialog" ref={removalDialog} aria-labelledby="remove-position-title" aria-describedby="remove-position-description" onClose={() => setRemove(null)}
          onCancel={(event) => { if (removal.busy) event.preventDefault(); }}>
          <header className="ui-dialog-head"><h3 id="remove-position-title">{remove && `移除 ${labelSymbol(remove.id)} 的持仓记录？`}</h3></header>
          <div className="ui-dialog-body">
            <p id="remove-position-description" className="research-note">移除会从估值与风险统计中剔除此持仓，保留历史记录。若要记录卖出收益，请使用减仓。</p>
            <Feedback problem={removal.problem} />
          </div>
          <div className="ui-dialog-actions">
            <button className="secondary-button" type="button" disabled={removal.busy} onClick={() => removalDialog.current?.close()}>取消</button>
            <button className="secondary-button portfolio-delete" type="button" aria-busy={removal.busy} disabled={savingPositions} onClick={() => {
              if (!remove) return;
              void removal.execute(async () => {
                await writeResearch(`/portfolio/positions/${encodeURIComponent(remove.id)}?revision=${remove.revision}`, undefined, 'DELETE');
                setTradeMessage('');
                removalDialog.current?.close();
                await removal.refresh();
              }, '持仓已移除。');
            }}>{removal.busy ? '正在移除…' : '确认移除'}</button>
          </div>
        </dialog>
      </Panel>}
      <Feedback message={removal.message} />
      {hasPositions && <PositionActivity key={revision} portfolio={portfolio} />}
      {groups.map(({ currency, summary, sample, ranked }) =>
        <Panel key={`${currency}-${sample}`} title={`${currency} 估值与风险`} action={sample && <FixtureBadge />}>
          <dl className="research-metrics portfolio-value">
            <div><dt>总市值</dt><dd>{formatNumber(summary.marketValue)} {currency}</dd></div>
            <div><dt>已估值持仓</dt><dd>{summary.pricedPositionCount}</dd></div>
            <div><dt>过期行情</dt><dd>{summary.stalePositionCount}</dd></div>
            {ranked[0] && <div><dt>最大单一持仓</dt><dd>
              <Link className="text-link" to={stockPath(ranked[0].instrumentId)}>{labelSymbol(ranked[0].instrumentId)}</Link>{' '}{ratio(ranked[0].weight)}
            </dd></div>}
            {ranked.length > 3 && <div><dt>前三大持仓权重</dt><dd>{ratio(ranked.slice(0, 3).reduce((total, position) => total + position.weight, 0))}</dd></div>}
          </dl>
          <p className="research-meta"><span>最早报价 <UtcTime value={summary.oldestPriceAt} /></span>
            <span>权重按本组已估值市值计算，包括过期行情。</span>
            {applied.size > 0 && !sample && <span>价格变动按当前数量和同源最近收盘价计算，盘后与当日收盘比较，不计期间交易和费用。收盘贡献、归因和压力测试沿用已归档日线。</span>}</p>
          <div className="research-grid">
            <div className="research-subsection">
              <SectorAllocation exposures={summary.sectorExposures} currency={currency} />
            </div>
            <div className="research-subsection"><h3>压力测试</h3>
              <DataTable caption={`${currency} 压力测试`} labels={['压力情景', '估计损益', '估计收益率']} numericColumns={[1, 2]}>
                {analysis.scenarioDefinitions.map((scenario) => {
                  const impact = summary.scenarioImpacts[scenario.id];
                  return <tr key={scenario.id}><th scope="row">{scenario.label}</th>
                    <td className="table-number">{formatNumber(impact?.pnl)}</td>
                    <td className="table-number"><ReturnRatio value={impact?.returnRatio} /></td></tr>;
                })}
              </DataTable>
            </div>
          </div>
          {summary.dailyAttributions.length > 0 && <details className="research-details"><summary>同区间归因与基准</summary>
            <DataTable caption={`${currency} 同区间归因`} labels={['截至时间', '组合收益', '基准收益', '相对收益', '行业贡献']}>
              {summary.dailyAttributions.map((row) => <tr key={row.endAt}><th scope="row"><UtcTime value={row.endAt} /></th><td><ReturnRatio value={row.returnRatio} /></td>
                <td>{ratio(row.benchmarkReturnRatio)}</td><td><ReturnRatio value={row.relativeReturnRatio} /></td>
                <td>{Object.entries(row.bySector).map(([name, sector]) => `${name} ${ratio(sector.contributionRatio)}`).join(' / ')}</td></tr>)}
            </DataTable>
          </details>}
        </Panel>)}
      <div className="research-grid">
        <div className="personal-anchor" id="position-editor" ref={editor} tabIndex={-1} role="region" aria-label="录入或编辑持仓">
          <Panel title={selected ? `编辑 ${labelSymbol(selected.instrumentId)}` : '手动录入持仓'}
            action={!selected && !savingPositions && <InstrumentPicker instruments={choices} discovery forPosition onSelect={chooseInstrument} />}>
            {prefill && <Notice>已带入试算数据，请核对标的、持有数量和实际买入均价后再保存。</Notice>}
            <form className="research-form" key={selected ? `${selected.instrumentId}-${selected.revision}` : prefill?.instrumentId ?? 'add'} onSubmit={save} onChange={event => previewCost(event.currentTarget)}>
              <label className="research-field"><span>标的</span><select ref={instrumentField} name="instrumentId" required defaultValue={selected?.instrumentId ?? prefill?.instrumentId ?? ''} disabled={task.busy}>
                <option value="">选择标的</option><InstrumentOptions items={choices} /></select></label>
              {!selected && held.size > 0 && <p className="research-muted">已登记标的请在列表中加仓、减仓或编辑。</p>}
              {selected && selected.revision !== revision && <Notice tone="warning">持仓已变动，当前草稿不能覆盖新记录。请从列表重新选择编辑。</Notice>}
              {selected && <p className="research-muted">手动校正数量或成本不计算已实现收益。实际买卖请用加仓或减仓记录。</p>}
              <fieldset className="research-fields personal-fields" disabled={task.busy} aria-label="持仓录入参数">
                <label className="research-field"><span>持有数量</span><input required name="quantity" type="number" inputMode="decimal" min={0.000000000001} step="any" max={1e12} defaultValue={selected?.quantity ?? prefill?.quantity} /></label>
                <label className="research-field"><span>单位成本</span><input name="entryPrice" type="number" inputMode="decimal" min={1e-12} max={1e12} step="any" defaultValue={selected?.entryPrice ?? prefill?.entryPrice ?? ''} /></label>
                <label className="research-field"><span>行业</span><input name="sector" maxLength={160} defaultValue={selected?.sector ?? ''} placeholder="例如：科技" /></label>
                <label className="research-field"><span>压力情景乘数</span><input name="leverage" type="number" inputMode="decimal" min="0.01" max={10} step="any" defaultValue={selected?.leverage ?? 1} /></label>
              </fieldset>
              {estimate && <PositionPreview draft={estimate} />}
              <label className="research-field"><span>关联投资主题</span><select name="thesisId" defaultValue={selected?.thesisId ?? ''} disabled={task.busy}><option value="">不关联</option>
                {theses.map((thesis) => <option key={thesis.id} value={thesis.id}>{thesis.title}</option>)}</select></label>
              <div className="research-actions"><button type="submit" aria-busy={task.busy} disabled={savingPositions || (!!selected && selected.revision !== revision)} className="research-primary">
                {task.busy ? '正在保存持仓…' : '保存持仓'}</button>{selected &&
                <button type="button" className="secondary-button" disabled={task.busy} onClick={() => { setPreview(undefined); setSelected(null); editor.current?.focus({ preventScroll: true }); }}>新建持仓</button>}</div>
              <Feedback {...task} />
            </form>
          </Panel>
        </div>
        <div className="research-stack">
          {!hasPositions && <CurrencyPanel />}
          <PositionImport task={csv} disabled={savingPositions} theses={theses} onSaved={() => setTradeMessage('')} />
        </div>
      </div>
      {!hasPositions && <PositionActivity key={revision} portfolio={portfolio} />}
      {analysis.correlations.length > 0 && <Panel title="收益相关性"><DataTable caption="持仓和基准相关性" labels={['标的组合', '共同样本', '相关系数']} numericColumns={[1, 2]}>
        {analysis.correlations.map((item) => <tr key={`${item.instrumentId}-${item.otherInstrumentId}`}>
          <th scope="row">{labelSymbol(item.instrumentId)} / {labelSymbol(item.otherInstrumentId)}</th>
          <td className="table-number">{item.sampleCount}</td><td className="table-number">{formatNumber(item.correlation)}</td></tr>)}
      </DataTable></Panel>}
      {hasPositions && <div className="research-grid">
        <Panel title="相关情报"><EventList events={portfolio.events} detailed /></Panel>
        <Panel title="风险日历"><CalendarList releases={portfolio.calendar} /></Panel>
      </div>}
      <details className="research-details"><summary>估值、归因与压力测试口径</summary><ul className="research-claims">{analysis.limitations.map((limit) => <li key={limit}>{limit}</li>)}</ul></details>
    </div>
  </>;
}
