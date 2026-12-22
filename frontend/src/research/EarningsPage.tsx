import { formatPrice } from '../shared/price';
import { useEffect, useState } from 'react';
import type { FormEvent } from 'react';
import { Link, useLoaderData, useNavigation, useSearchParams } from 'react-router';
import { DateInput, lastCompleteEasternDate } from '../shared/date-field';
import { FixtureBadge, safeSourceUrl, UtcTime } from '../shared/display';
import { issuerReports, statementPath } from './claude/api';
import { PageHeading } from '../shared/page-heading';
import { LoadingSkeleton, StatePanel } from '../shared/states';
import { Notice } from '../shared/surfaces';
import { stockPath } from '../stocks/contract';
import type { Instrument } from '../stocks/contract';
import { readEarningsStudy, refreshEarnings } from './api';
import { calendarStatusLabels, providerLabels } from './earningsLabels';
import type { loadEarnings } from './api';
import type { EarningsCalendar, EarningsCalendarRow, EarningsSurpriseStudy } from './contract';
import { DataTable, Feedback, InstrumentOptions, Panel, labelSymbol, ratio, signed, sourceLabel, useResearchAction } from './ui';

const epsFormat = new Intl.NumberFormat('zh-CN', { maximumSignificantDigits: 12 });
const partitionLabels = { training: '较早样本', holdout: '样本外' };
const demoStudy = new URLSearchParams({
  instrument: 'XNAS:AAPL', start: '2026-01-01', end: '2026-11-30',
  studyInstrument: 'XNAS:AAPL', splitDate: '2026-07-01', horizon: '5', feeBpsPerSide: '0',
  studyStart: '2026-01-01', studyEnd: '2026-11-30',
}).toString();
const epsMethodLabels: Record<string, string> = { gaap: 'GAAP', adj: '调整后', ffo: 'FFO' };
const credentialNote = '美光的发行方日程无需密钥。在来源设置配置 Finnhub 或 Alpha Vantage，可采集供应商日程和 EPS 一致预期。';
const calendarStatusNotes: Partial<Record<EarningsCalendar['status'], string>> = {
  not_configured: credentialNote,
  access_denied: '请在来源设置核对相应的数据源密钥及权限。',
  rate_limited: '数据源暂时限制请求频率，已归档的记录仍可查看。',
  unavailable: '本次取数未完成，已归档的记录仍可查看。',
};
const exclusionLabels: Record<string, string> = {
  missing_estimate: '没有公告前的一致预期快照',
  zero_estimate: '一致预期为零，无法计算比例预期差',
  late_estimate: '快照未在财报日期之前归档',
  invalid_surprise: '每股收益或预期差不可用',
  no_surprise: '实际值与预期相同',
  pending_actual: '尚未取得可用的实际 EPS',
  calendar_unavailable: '无法确认交易日窗口',
  crosses_split: '样本窗口跨越留出边界',
  missing_sessions: '缺少完整的交易日行情',
};

function eps(value: number | null) {
  return value === null ? '—' : epsFormat.format(value);
}

function SourceReference({ url, children }: { url: string | null | undefined; children: string }) {
  const verifiedUrl = safeSourceUrl(url);
  return verifiedUrl ? <a className="text-link" href={verifiedUrl} rel="noreferrer" target="_blank">{children}</a> : <span>{children}</span>;
}

function DateValue({ value }: { value: string | null }) {
  return value ? <time dateTime={value}>{value}</time> : <span>—</span>;
}

function fiscalLabel({ fiscalYear, fiscalPeriod }: { fiscalYear: number | null; fiscalPeriod: string | null }) {
  return [fiscalYear, fiscalPeriod].filter(Boolean).join(' ') || '—';
}

function DateRangeFields({ start, end }: { start: string; end: string }) {
  const [first, setFirst] = useState(start);
  const [last, setLast] = useState(end);
  return <div className="research-fields">
    <label className="research-field"><span>开始日期</span>
      <DateInput name="start" value={first} max={last || undefined}
        onChange={(event) => setFirst(event.currentTarget.value)} />
    </label>
    <label className="research-field"><span>结束日期</span>
      <DateInput name="end" value={last} min={first || undefined}
        onChange={(event) => setLast(event.currentTarget.value)} />
    </label>
  </div>;
}

function EarningsFigures({ earnings, revenue, currency }: { earnings: number | null; revenue: number | null; currency: string | null }) {
  return <><span>EPS {eps(earnings)}</span><br /><small className="research-muted">
    营收 {eps(revenue)}{revenue !== null && currency && ` ${currency}`}</small></>;
}

function CalendarProvenance({ row }: { row: EarningsCalendarRow }) {
  if (row.source === 'demo') return <FixtureBadge />;
  const issuerConfirmed = Boolean(row.confirmationUrl) || (row.source === 'issuer' && row.confirmed);
  const providerLabel = row.source === 'massive:benzinga' && !issuerConfirmed
    ? (row.confirmed ? 'Benzinga 标记已确认' : 'Benzinga 预计')
    : providerLabels[row.source];
  return <>
    {issuerConfirmed && <SourceReference url={row.confirmationUrl ?? row.sourceUrl}>公司已确认</SourceReference>}
    {(!issuerConfirmed || row.source !== 'issuer') && <>
      {issuerConfirmed && <br />}
      <SourceReference url={row.sourceUrl}>{providerLabel}</SourceReference>
    </>}
    {row.vendorUpdatedAt && <><br /><small className="research-muted">来源更新 <UtcTime value={row.vendorUpdatedAt} /></small></>}
  </>;
}

function CalendarTable({ rows }: { rows: EarningsCalendarRow[] }) {
  return <DataTable caption="财报日程与一致预期" stickyFirst numericColumns={[4, 5, 6, 7, 8]}
    labels={['标的', '财报日期（美东）', '报告期', '确认与来源', '来源预期字段', '公告前快照', '实际披露值', '实际与预期差', '公告前预期修订']}>
    {rows.map((row) => {
      const basis = row.source === 'alpha_vantage:earnings' ? 'EPS 口径未披露' :
        row.source === 'finnhub:earnings' && row.epsMethod === 'adj' ? '非 GAAP' : row.epsMethod && (epsMethodLabels[row.epsMethod] ?? row.epsMethod);
      return <tr key={row.id}>
        <th scope="row"><Link className="text-link" to={stockPath(row.instrumentId)}>{row.symbol}</Link></th>
        <td><DateValue value={row.date} /><br /><small className="research-muted">
          {row.scheduledTime ? `来源计划 ${row.scheduledTime}` : '时间待确认'}</small></td>
        <td>{row.fiscalYear || row.fiscalPeriod || !row.fiscalDateEnding ? fiscalLabel(row) : null}
          {row.fiscalDateEnding && <div>期末 <DateValue value={row.fiscalDateEnding} /></div>}
          {basis && <div className="research-muted"><small>{basis}</small></div>}
        </td>
        <td><CalendarProvenance row={row} /></td>
        <td className="table-number"><EarningsFigures earnings={row.estimatedEps} revenue={row.estimatedRevenue} currency={row.currency} /></td>
        <td className="table-number">{row.estimate ? <>
          <EarningsFigures earnings={row.estimate.eps} revenue={row.estimate.revenue} currency={row.currency} />
          <br /><small className="research-muted">归档 <UtcTime value={row.estimate.capturedAt} /></small>
          {row.estimateHistory.length > 1 && <details className="research-details"><summary>归档版本（{row.estimateHistory.length}）</summary>
            <ul className="research-list" aria-label={`${row.symbol} 的预期快照`}>
              {row.estimateHistory.map((item) => <li className="research-list-item" key={item.capturedAt}>
                <UtcTime value={item.capturedAt} /><br /><EarningsFigures earnings={item.eps} revenue={item.revenue} currency={row.currency} />
              </li>)}
            </ul>
          </details>}
        </> : <span className="research-muted">未归档</span>}</td>
        <td className="table-number"><EarningsFigures earnings={row.actualEps} revenue={row.actualRevenue} currency={row.currency} />
          {row.actualAvailableAt && <><br /><small className="research-muted">EPS 首次观察 <UtcTime value={row.actualAvailableAt} /></small></>}
        </td>
        <td className="table-number">EPS {signed(row.comparison.epsSurprisePct)}<br />
          <small className="research-muted">营收 {signed(row.comparison.revenueSurprisePct)}</small></td>
        <td className="table-number">EPS {signed(row.comparison.epsRevisionPct)}<br />
          <small className="research-muted">营收 {signed(row.comparison.revenueRevisionPct)}</small></td>
      </tr>;
    })}
  </DataTable>;
}

function StudyResult({ study, start, end }: { study: EarningsSurpriseStudy; start: string; end: string }) {
  const count = study.training.sampleCount + study.holdout.sampleCount;
  return <section className="research-subsection research-stack" aria-label="财报预期差回放结果">
    <div className="research-row-title"><h3>{labelSymbol(study.instrumentId)} · {study.horizon} 个交易日</h3>
      {study.source === 'demo' && <FixtureBadge />}</div>
    <p className="research-meta">
      <span>财报日期（美东）{start || end ? <>{start ? <DateValue value={start} /> : '不限'} 至 {end ? <DateValue value={end} /> : '不限'}</> : '不限'}</span>
      <span>较早样本截至美东 <DateValue value={study.splitDate} /></span><span>每边费用 {study.feeBpsPerSide} 基点</span>
      <span>{study.source ? `行情 ${sourceLabel[study.source] ?? study.source}` : '行情暂无'} · 日线截至 <DateValue value={study.lastSessionDate} /></span>
      <span aria-live="polite">有效 {count} / 候选 {study.candidateCount}</span></p>
    <DataTable caption="预期差研究分组统计" stickyFirst numericColumns={[1, 2, 3, 4, 5, 6]}
      labels={['样本区间', '样本数', '方向命中率', '平均方向毛收益', '平均方向净收益', '平均做多净收益', '相对做多净超额']}>
      {(['training', 'holdout'] as const).map((partition) => {
        const summary = study[partition];
        return <tr key={partition}><th scope="row">{partitionLabels[partition]}</th>
          <td className="table-number">{summary.sampleCount}</td><td className="table-number">{ratio(summary.hitRate)}</td>
          <td className="table-number">{ratio(summary.meanDirectionalReturnRatio)}</td>
          <td className="table-number">{ratio(summary.meanNetDirectionalReturnRatio)}</td>
          <td className="table-number">{ratio(summary.meanNetLongReturnRatio)}</td>
          <td className="table-number">{signed(summary.meanExcessReturnRatio === null ? null : summary.meanExcessReturnRatio * 100, 'pp')}</td></tr>;
      })}
    </DataTable>
    {study.holdout.sampleCount === 0 && <Notice tone="warning">当前区间没有完整样本外样本。</Notice>}
    {study.samples.length > 0 && <details className="research-details"><summary>逐期结果（{count} 条）</summary>
      <DataTable caption="财报预期差逐期样本" stickyFirst numericColumns={[3, 4, 5, 8, 9, 10, 11]}
        labels={['财报日期（美东）', '区间', '实际值首次观察', '实际 EPS', '公告前一致预期', '预期差', '入场开盘', '到期收盘',
          '标的毛收益', '双边费用', '方向净收益', '相对做多净超额']}>
        {study.samples.map((item) => <tr key={item.event.id}>
          <th scope="row"><DateValue value={item.event.reportDate} />{item.event.demo && <> <FixtureBadge /></>}
            <br /><small className="research-muted">{fiscalLabel(item.event)}</small></th>
          <td>{partitionLabels[item.partition]}</td>
          <td><UtcTime value={item.event.actualAvailableAt} /></td>
          <td className="table-number"><SourceReference url={item.event.actualSourceUrl}>{eps(item.event.actualEps)}</SourceReference>
            {item.event.epsMethod && <><br /><small className="research-muted">{epsMethodLabels[item.event.epsMethod] ?? item.event.epsMethod}</small></>}</td>
          <td className="table-number"><SourceReference url={item.event.estimateSourceUrl}>{eps(item.event.estimateEps)}</SourceReference>
            <br /><UtcTime value={item.event.estimateCapturedAt} /></td>
          <td className="table-number">{ratio(item.surpriseRatio)}<br />{item.direction === 'bullish' ? '看涨' : '看跌'}</td>
          <td><DateValue value={item.entryDate} /><br />{formatPrice(item.entryOpen)}</td>
          <td><DateValue value={item.endDate} /><br />{formatPrice(item.endClose)}</td>
          <td className="table-number">{ratio(item.returnRatio)}</td>
          <td className="table-number">{ratio(item.feeRatio)}</td>
          <td className="table-number">{ratio(item.netDirectionalReturnRatio)}<br />{item.hit ? '命中' : '未命中'}</td>
          <td className="table-number">{signed(item.excessReturnRatio * 100, 'pp')}</td>
        </tr>)}
      </DataTable>
    </details>}
    {study.exclusions.length > 0 && <details className="research-details"><summary>排除原因（{study.exclusions.length} 条）</summary>
      <DataTable caption="未进入回放的财报" stickyFirst labels={['财报日期（美东）', '报告期', '原因']}>
        {study.exclusions.map((item) => <tr key={item.eventId}>
          <th scope="row"><DateValue value={item.reportDate} /></th><td>{fiscalLabel(item)}</td>
          <td>{exclusionLabels[item.reason] ?? item.reason}{item.missingSessions.length > 0 && ` · ${item.missingSessions.join('、')}`}</td>
        </tr>)}
      </DataTable>
    </details>}
    {study.limitations.map((item) => <p className="research-muted" key={item}>{item}</p>)}
  </section>;
}

// 日历筛选和回放使用不同的标的与公告日期范围。
const studyKeys = {
  instrument: 'studyInstrument', splitDate: 'splitDate', horizon: 'horizon', feeBpsPerSide: 'feeBpsPerSide',
  start: 'studyStart', end: 'studyEnd',
};

function studyParameters(query: URLSearchParams) {
  const study = new URLSearchParams();
  for (const [name, key] of Object.entries(studyKeys)) {
    const value = query.get(key);
    if (value) study.set(name, value);
  }
  return study;
}

type StudyState = { kind: 'idle' | 'loading' | 'changed' | 'cancelled' }
  | { kind: 'error'; message: string }
  | { kind: 'ready'; study: EarningsSurpriseStudy };

function StudyForm({ instruments, instrument, submitted }: {
  instruments: Instrument[]; instrument: string; submitted: URLSearchParams;
}) {
  const [query, setQuery] = useSearchParams();
  const request = submitted.toString();
  const start = submitted.get('start') ?? '';
  const end = submitted.get('end') ?? '';
  const [state, setState] = useState<StudyState>(() => ({
    kind: submitted.has('instrument') && submitted.has('splitDate') ? 'loading' : 'idle',
  }));
  const busy = state.kind === 'loading';
  const yesterday = lastCompleteEasternDate();

  useEffect(() => {
    if (!busy) return;
    const controller = new AbortController();
    const { signal } = controller;
    void readEarningsStudy(new URLSearchParams(request), signal).then((study) => {
      if (!signal.aborted) setState({ kind: 'ready', study });
    }).catch((error) => {
      if (signal.aborted) return;
      const status = error instanceof Response ? error.status : null;
      const message = status === 404 ? '找不到回放标的，请重新选择美股标的。' :
        status === 422 ? '请核对回放参数和日期范围。较早样本截止日最晚可选美东昨日。' :
          '暂时无法计算预期差，请重新运行回放。';
      setState({ kind: 'error', message });
    });
    return () => controller.abort();
  }, [busy, request]);

  function run(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const form = new FormData(event.currentTarget);
    const next = new URLSearchParams(query);
    for (const [name, key] of Object.entries(studyKeys)) {
      const value = form.get(name);
      if (typeof value === 'string' && value) next.set(key, value);
      else next.delete(key);
    }
    if (studyParameters(next).toString() === request) setState({ kind: 'loading' });
    else setQuery(next, { preventScrollReset: true });
  }

  return <>
    <form className="research-form" onSubmit={run} onChange={() => {
      if (state.kind !== 'idle') setState({ kind: 'changed' });
    }}>
      <fieldset className="research-fieldset" disabled={busy}>
        <legend>回放参数</legend>
        <div className="research-fields">
          <label className="research-field"><span>回放标的</span><select name="instrument" defaultValue={submitted.get('instrument') ?? instrument} required>
            <option value="">选择美股标的</option><InstrumentOptions items={instruments} />
          </select></label>
          <label className="research-field"><span>较早样本截止日（美东，含当天）</span>
            <DateInput name="splitDate" defaultValue={submitted.get('splitDate') ?? ''} max={yesterday} title="最晚可选美东昨日" required />
          </label>
          <label className="research-field"><span>观察期限（交易日）</span>
            <input name="horizon" type="number" min={1} max={60} defaultValue={submitted.get('horizon') ?? 5} required />
          </label>
          <label className="research-field"><span>每边费用（基点）</span>
            <input name="feeBpsPerSide" type="number" min={0} max={10000} step="any" defaultValue={submitted.get('feeBpsPerSide') ?? 0} required />
          </label>
        </div>
      </fieldset>
      <fieldset className="research-fieldset" disabled={busy}>
        <legend>财报日期范围（美东，可选，含首尾）</legend>
        <DateRangeFields start={start} end={end} />
      </fieldset>
      <div className="research-actions">
        <button className="research-primary" type="submit" disabled={busy} aria-busy={busy}>
          {busy ? '正在回放…' : '运行预期差回放'}</button>
        {busy && <button className="secondary-button" type="button" onClick={() => setState({ kind: 'cancelled' })}>取消回放</button>}
      </div>
    </form>
    {state.kind === 'changed' && <p className="research-muted" role="status">参数已更改，请重新运行回放。</p>}
    {state.kind === 'cancelled' && <p className="research-muted" role="status">回放已取消。</p>}
    {state.kind === 'error' && <Feedback problem={state.message} />}
    {busy && <LoadingSkeleton variant="table" label="正在计算财报预期差回放…" />}
    {state.kind === 'ready' && <StudyResult study={state.study} start={start} end={end} />}
  </>;
}

export function EarningsPage() {
  const { calendar, instruments } = useLoaderData<typeof loadEarnings>();
  const [query, setQuery] = useSearchParams();
  const navigation = useNavigation();
  const refresh = useResearchAction();
  const start = query.get('start') ?? '';
  const end = query.get('end') ?? '';
  const instrument = query.get('instrument') ?? '';
  const submitted = studyParameters(query);
  const filtering = navigation.state !== 'idle' && navigation.location?.pathname === '/earnings';
  const calendarNote = calendarStatusNotes[calendar.status];
  const providers = calendar.sources?.filter(({ source }) => source !== 'issuer');
  const noProvider = providers && providers.length > 0 && providers.every(({ status }) => status === 'not_configured');

  function calendarQuery(form?: FormData) {
    const next = new URLSearchParams(query);
    for (const key of ['start', 'end', 'instrument']) {
      const value = form?.get(key);
      if (typeof value === 'string' && value) next.set(key, value);
      else next.delete(key);
    }
    if ((next.get('instrument') ?? '') !== instrument) {
      for (const key of Object.values(studyKeys)) next.delete(key);
    }
    return next;
  }

  return <>
    <PageHeading title="财报与预期">
      {issuerReports.includes(instrument)
        ? <Link className="research-ghost-link" to={statementPath(instrument)}>本公司财报对比</Link>
        : <Link className="research-ghost-link" to={statementPath('XNAS:MSFT')}>查看微软财报</Link>}
      <a className="research-ghost-link" href="#earnings-study">查看预期差回放</a>
      <Link className="research-ghost-link" to="/settings?provider=finnhub#api-credentials">来源设置</Link>
    </PageHeading>
    <div className="research-stack earnings-page">
      <Panel title="财报日历与预期归档" action={<div className="research-meta">
        {calendar.checkedAt && <span>最近采集核对 <UtcTime value={calendar.checkedAt} /></span>}
        {calendar.status === 'demo' ? <FixtureBadge /> :
          <span className="research-tag" data-tone={calendarNote ? 'warn' : 'quiet'}>{calendarStatusLabels[calendar.status]}</span>}
      </div>}>
        {(calendar.sources?.length ?? 0) > 0 && <ul className="research-list research-chip-list" aria-label="财报采集来源">
          {calendar.sources?.map(({ source, status, checkedAt }) => <li className="research-meta" key={source}>
            <span className="research-tag" data-tone={status === 'ok' ? 'quiet' : 'warn'}>{providerLabels[source]} · {calendarStatusLabels[status]}</span>
            {checkedAt && <UtcTime value={checkedAt} />}
          </li>)}
        </ul>}
        {(calendarNote || noProvider) && <Notice tone="warning">{calendarNote ?? credentialNote}</Notice>}
        <form key={`${start}:${end}:${instrument}`} className="research-form" onSubmit={(event) => {
          event.preventDefault();
          setQuery(calendarQuery(new FormData(event.currentTarget)), { preventScrollReset: true });
        }}>
          <fieldset className="earnings-calendar-fields" disabled={filtering}>
            <legend>筛选公布日期（美东，含首尾）</legend>
            <DateRangeFields start={start} end={end} />
            <label className="research-field"><span>日历标的</span>
              <select name="instrument" defaultValue={instrument}><option value="">全部标的</option><InstrumentOptions items={instruments} /></select>
            </label>
          </fieldset>
          <div className="research-actions">
            <button className="research-primary" type="submit" disabled={filtering} aria-busy={filtering}>
              {filtering ? '正在筛选…' : '应用筛选'}</button>
            {(start || end || instrument) && <Link to={{ search: calendarQuery().toString() }} className="button-quiet" preventScrollReset>清除筛选</Link>}
            <button className="secondary-button" type="button" disabled={refresh.busy}
              aria-busy={refresh.busy} onClick={() => void refresh.execute(async () => {
                await refreshEarnings();
                await refresh.refresh();
              })}>{refresh.busy ? '正在采集…' : '刷新日历与归档'}</button>
          </div>
        </form>
        <Feedback problem={refresh.problem} />
        <p className="research-muted earnings-table-note">
          {!start && !end && '未指定日期时，日历显示过去 14 天至未来 45 天的日程。'}
          公告前快照按美东财报日期归档。「首次观察」为本机收到实际值的时间。
          {calendar.status !== 'demo' && 'Alpha Vantage 每两小时最多请求一次。'}</p>
        {calendar.rows.length > 0 ? <CalendarTable rows={calendar.rows} /> : <StatePanel layout="compact" title="暂无匹配的财报日程"
          description="可调整日期或标的，重新查找已归档信息。" />}
        {calendar.rows.length > 0 && <details className="research-details"><summary>如何读懂预期差与修订</summary>
          <p className="research-note">实际与预期差比较实际披露值和公告前最后一次归档预期。修订比较公告前最后一次与第一次归档预期。两者均为差额除以基准绝对值，正值表示高于基准。当前供应商预期不参与计算。</p>
          <p className="research-note">EPS 与营收分别配对。缺少确认日期、财期、币种、相应口径或有效快照，或基准为零时显示「—」。修订幅度只覆盖本机收集期间。</p>
        </details>}
      </Panel>
      <Panel title="财报预期差回放" headingId="earnings-study" action={calendar.status === 'demo' && query.toString() !== demoStudy &&
        <Link className="research-ghost-link" to={{ search: demoStudy, hash: '#earnings-study' }}>运行 AAPL 样例</Link>}>
        <p className="research-note">回放要求公告前快照与实际 EPS 口径一致。Finnhub 的非 GAAP EPS 可用于配对，Alpha Vantage 的 EPS 供日历核对。较早样本和样本外样本各自计算命中率及扣费后收益。</p>
        <StudyForm key={`${instrument}|${submitted}`} instruments={instruments} instrument={instrument} submitted={submitted} />
      </Panel>
    </div>
  </>;
}
