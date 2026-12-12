import { useState } from 'react';
import { Link } from 'react-router';
import { safeSourceUrl, UtcTime } from '../shared/display';
import { Notice } from '../shared/surfaces';
import { cpiKindLabel, cpiMetricLabel, cpiModeLabel } from './CpiStudyFields';
import type { CpiEvidence, CpiHorizon, CpiSample, CpiStudy, CpiSummary } from './contract';
import { reportPath } from './researchActions';
import { DataTable, formatNumber, ratio, signed, sourceLabel } from './ui';

const horizonLabel = { 0: 'D0', 1: 'D1', 5: 'D5' };
const windowLabel = { ready: '已收盘', pending: '待成熟', missing_quote: '缺行情' };
const groupLabel = { hot: '高于预期', inline: '符合预期', cool: '低于预期' };
const qualityLabel: Record<string, string> = {
  initial: '官方初值', revised: '修订值', vintage_derived: '历史版本推算',
  live_pre_release: '公告前采集', verified_archive: '已验证档案', historical_unverified: '历史预期未验证',
};
const precisionLabel: Record<string, string> = { instant: '具体时刻', date: '仅日期', unknown: '未知' };
const reasonLabel: Record<string, string> = {
  missing_expectation: '缺少所选来源的预期', late_expectation: '预期在公告时或公告后才可用',
  unverified_expectation: '无法验证预期在公告前已公开', conflicting_expectations: '同一来源在同一时刻有不同预期',
  not_captured_at_release: '本机在公告时尚未采集初值', missing_actual: '缺少初值',
  missing_vintage_level: '该历史版本缺少计算所需的指数', bls_not_reported: 'BLS 未报告此项',
  non_comparable_two_month_change: '仅公布两个月累计变化，无法比较单月环比',
  unknown_release_time: '无法确认公告时刻', not_published: '该月未发布公告', cancelled: '发布计划已取消',
  missing_quote: '缺少已收盘行情', pending: '目标交易日尚未收盘',
};
const cpiNumber = new Intl.NumberFormat('zh-CN', { minimumFractionDigits: 1, maximumFractionDigits: 6, signDisplay: 'exceptZero' });

function change(value: number | null | undefined, unit = '%') {
  return value == null ? '—' : `${cpiNumber.format(value)}${unit}`;
}

function SourceLink({ url, label }: { url: string; label: string }) {
  const href = safeSourceUrl(url);
  return href ? <a className="text-link" href={href} target="_blank" rel="noreferrer">{label} ↗</a> : <>{label}</>;
}

function Coverage({ study }: { study: CpiStudy }) {
  const { coverage, expectedSamples, sources, missingQuoteMonths, pendingReleases, excludedReleases } = study;
  const bls = sources.find(({ source }) => source === 'bls:cpi');
  const issues = sources.filter(({ status }) => status === 'stale' || status === 'unavailable');
  const fraction = (n: number) => expectedSamples ? `${n}/${expectedSamples}（${ratio(n / expectedSamples)}）` : '无样本';
  return <>
    <dl className="research-metrics">
      <div><dt>初值覆盖</dt><dd>{fraction(coverage.nActual)}</dd></div>
      <div><dt>所选预期覆盖</dt><dd>{fraction(coverage.nExpectation)}</dd></div>
      <div><dt>可计算预期差</dt><dd>{fraction(coverage.nEligible)}</dd></div>
    </dl>
    <p className="research-meta">已确认 {expectedSamples} 期公告 · 最近成功同步 BLS <UtcTime value={bls?.fetchedAt ?? null} />
      {!!bls?.pendingDue && <span>到期未核实 {bls.pendingDue} 期</span>}</p>
    {issues.length > 0 && <Notice tone="error" announce="assertive">
      {issues.map(({ source, status }) => `${sourceLabel[source] ?? source} ${sourceLabel[status]}`).join('、')}。请检查<Link className="text-link" to="/sources">同步状态</Link>。
    </Notice>}
    {Object.entries(coverage.exclusions).map(([reason, count]) => <p className="research-muted" key={reason}>
      {reasonLabel[reason] ?? reason} · {count} 期未计入预期差分组</p>)}
    {coverage.missingMonths.length > 0 && <details className="research-details">
      <summary>缺少公告记录（{coverage.missingMonths.length} 期）</summary>
      <p className="research-note">{coverage.missingMonths.join('、')}</p>
    </details>}
    {missingQuoteMonths.length > 0 && <details className="research-details">
      <summary>{missingQuoteMonths.length} 期存在已收盘行情缺口</summary>
      <p className="research-note">{missingQuoteMonths.join('、')}</p>
    </details>}
    {pendingReleases.length > 0 && <details className="research-details">
      <summary>待确认的发布计划（{pendingReleases.length} 期）</summary>
      <ul className="research-list">{pendingReleases.map((row) => <li key={row.referenceMonth} className="research-list-item">
        <SourceLink url={row.url} label={row.referenceMonth} /> · 计划时间 <UtcTime value={row.scheduledAt} />
      </li>)}</ul>
    </details>}
    <ul className="research-list" aria-label="排除的公告">
      {excludedReleases.map((row) => <li className="research-note" key={row.referenceMonth}>
        <SourceLink url={row.url} label={row.referenceMonth} /> · {reasonLabel[row.reason] ?? row.reason}
      </li>)}
    </ul>
  </>;
}

function SummaryTable({ rows, title, exploratory }: { rows: CpiSummary[]; title: string; exploratory: boolean }) {
  return <DataTable stickyFirst numericColumns={[1, 2, 3, 4, 5, 6, 7, 8, 9, 10]} caption={title} labels={['期限', '有效', '待成熟', '缺行情', 'SOXX', 'QQQ', '收益差', '跑赢 QQQ', '95% 区间', '缺初值', '缺预期']}>
    {rows.map((row) => <tr key={row.horizon}>
      <th scope="row">{horizonLabel[row.horizon]}</th><td className="table-number">{row.nReady}</td><td className="table-number">{row.nPending}</td><td className="table-number">{row.nMissingQuote}</td>
      <td className="table-number">{ratio(row.medianSoxxReturnRatio)}</td><td className="table-number">{ratio(row.medianQqqReturnRatio)}</td>
      <td className="research-delta table-number" data-direction={row.medianExcessReturnRatio ? (row.medianExcessReturnRatio > 0 ? 'up' : 'down') : undefined}>
        {signed(row.medianExcessReturnRatio === null ? null : row.medianExcessReturnRatio * 100, 'pp')}</td>
      <td className="table-number">{row.nReady === 0 ? '无样本' : exploratory ? '仅探索' : <>{row.wins}/{row.nReady}（{ratio(row.wins / row.nReady)}）</>}</td>
      <td className="table-number">{exploratory || row.winRateLow === null || row.winRateHigh === null ? '—' : `${ratio(row.winRateLow)} 至 ${ratio(row.winRateHigh)}`}</td>
      <td className="table-number">{row.nMissingActual}</td><td className="table-number">{row.nMissingExpectation}</td>
    </tr>)}
  </DataTable>;
}

function WalkForward({ study }: { study: CpiStudy }) {
  const groups = [{ name: '全部公告', rows: study.summaries }, ...study.groupSummaries.map((group) => ({
    name: groupLabel[group.surpriseClass], rows: group.summaries,
  }))];
  const comparisons = groups.flatMap(({ name, rows }) => rows.flatMap(({ horizon, walkForward }) =>
    walkForward ? [{ name, horizon, ...walkForward }] : []));
  if (!comparisons.length) return null;
  return <details className="research-details">
    <summary>逐期对照历史收益差</summary>
    <p className="research-muted">按公告顺序，将当期收益差与同组、同期限的历史中位数对照。仅使用公告美东日期之前已收盘的完整样本，至少需要 {comparisons[0].minHistory} 期历史记录。误差描述复权收益差的稳定性，不能用作交易策略或预测信号。</p>
    <DataTable caption="收益差逐期对照" labels={['分组与期限', '有效对照数', '平均绝对误差']}>
      {comparisons.map(({ name, horizon, nEvaluated, meanAbsoluteErrorRatio }) => <tr key={`${name}-${horizon}`}>
        <th scope="row">{name} · {horizonLabel[horizon]}</th><td>{nEvaluated}</td>
        <td>{meanAbsoluteErrorRatio === null ? '—' : `${formatNumber(meanAbsoluteErrorRatio * 100)} 个百分点`}</td>
      </tr>)}
    </DataTable>
  </details>;
}

function CalendarNotes({ samples }: { samples: CpiSample[] }) {
  const annotated = samples.filter((sample) => sample.calendarNotes?.length);
  if (!annotated.length) return <p className="research-muted">暂无同日发布计划的归档备注，仍可能有其他事件影响市场。</p>;
  return <details className="research-details">
    <summary>同日其他发布计划（涉及 {annotated.length} 期 CPI）</summary>
    <p className="research-muted">以下计划来自各期 CPI 公告前最近一份归档报告，仅提示其他事件可能影响市场，无法确认计划是否实际发布。没有备注的日期也可能受其他事件影响。</p>
    <ul className="research-list">{annotated.flatMap((sample) => sample.calendarNotes.map((note, index) =>
      <li className="research-list-item" key={`${sample.referenceMonth}-${index}`}>
        <strong>{sample.referenceMonth} CPI</strong> · <SourceLink url={note.url} label={note.title} />
        <p>{sourceLabel[note.source] ?? note.source} · {note.scheduledAt ? <>计划于 <UtcTime value={note.scheduledAt} /></> : '计划时刻未列明'}</p>
        <p className="research-muted"><Link className="text-link" to={reportPath(note.reportId)}>查看归档报告</Link> · 归档于 <UtcTime value={note.archivedAt} seconds /></p>
      </li>))}</ul>
  </details>;
}

function EvidenceDetail({ item }: { item: CpiEvidence }) {
  return <li className="research-list-item">
    <strong>{qualityLabel[item.quality] ?? item.quality} · {change(item.valuePp)}</strong>{' '}
    <SourceLink label={sourceLabel[item.source] ?? item.source} url={item.sourceUrl} />
    {item.evidenceNote && <p>{item.evidenceNote}</p>}
    {item.missingReason && <p>{reasonLabel[item.missingReason] ?? item.missingReason}</p>}
    <p>{item.timePrecision === 'date' ? '保守可见时间' : '公开可知'} <UtcTime value={item.knownAt} seconds /> · {precisionLabel[item.timePrecision] ?? item.timePrecision}</p>
    {item.publishedAt && <p>发布 <UtcTime value={item.publishedAt} seconds /></p>}
    <p>本机采集 <UtcTime value={item.capturedAt} seconds /></p>
    {item.vintageDate && <p>历史版本日 {item.vintageDate}</p>}
    <p className="research-muted">版本 <code>{item.id}</code></p>
    <p className="research-muted">哈希 <code>{item.rawHash}</code></p>
  </li>;
}

function Releases({ samples }: { samples: CpiSample[] }) {
  return <details className="research-details">
    <summary>逐期初值、预期与修订证据（{samples.length} 期）</summary>
    <p className="research-muted">修订和历史版本推算仅供核对。发布日期与本机采集时间分开记录。</p>
    <DataTable stickyFirst caption="CPI 公告与预期证据" labels={['参考月', 'BLS 公布时间', '初值', '预期', '预期差', '修订值与公布日', '来源与版本']}>
      {samples.map((sample) => {
        const { actual, expectation, revisions, vintage, missingReason } = sample;
        const evidence = [actual, expectation, ...revisions, vintage].filter((item): item is CpiEvidence => !!item);
        return <tr key={sample.referenceMonth}>
          <th scope="row"><SourceLink label={sample.referenceMonth} url={sample.url} /></th>
          <td><UtcTime value={sample.releasedAt} seconds /></td><td>{change(actual?.valuePp)}</td>
          <td>{change(expectation?.valuePp)}{expectation && <p className="research-muted">{qualityLabel[expectation.quality] ?? expectation.quality}</p>}</td>
          <td>{change(sample.surprisePp, ' 个百分点')}
            {sample.surpriseClass && <p>{groupLabel[sample.surpriseClass]}</p>}
            {missingReason && <p className="research-muted">{reasonLabel[missingReason] ?? missingReason}</p>}</td>
          <td>{revisions.length ? revisions.map((revision) => <p key={revision.id}>
            {change(revision.valuePp)} · <SourceLink label={revision.publishedAt?.slice(0, 10) ?? revision.knownAt?.slice(0, 10) ?? '查看来源'} url={revision.sourceUrl} />
          </p>) : '—'}</td>
          <td>{evidence.length ? <details className="cpi-evidence"><summary>证据（{evidence.length}）</summary><ul className="research-list">
            {evidence.map((item) => <EvidenceDetail key={item.id} item={item} />)}
          </ul></details> : '—'}</td>
        </tr>;
      })}
    </DataTable>
  </details>;
}

function WindowReturns({ samples }: { samples: CpiSample[] }) {
  const [horizon, setHorizon] = useState<CpiHorizon>(0);
  return <details className="research-details"><summary>逐期收益与行情证据（{samples.length} 期）</summary>
    <label className="research-field research-filter-select"><span>查看期限</span>
      <select value={horizon} onChange={(event) => setHorizon(Number(event.target.value) as CpiHorizon)}>
        {Object.entries(horizonLabel).map(([id, label]) => <option key={id} value={id}>{label}</option>)}
      </select></label>
    <DataTable stickyFirst numericColumns={[4, 5, 6]} caption="CPI 公告逐期收益" labels={['参考月', '状态', '基准交易日', '目标交易日', 'SOXX', 'QQQ', '收益差', '行情版本']}>
      {samples.map((sample) => {
        const window = sample.windows.find((item) => item.horizon === horizon);
        const result = sample.returns.find((item) => item.horizon === horizon);
        return <tr key={sample.referenceMonth}>
          <th scope="row"><SourceLink label={sample.referenceMonth} url={sample.url} /></th>
          <td>{window ? windowLabel[window.status] : '—'}
            {window?.reason && <p className="research-muted">{reasonLabel[window.reason] ?? window.reason}</p>}</td>
          <td>{window?.baseDate ?? '—'}</td><td>{window?.targetDate ?? '—'}</td>
          <td className="table-number">{ratio(result?.soxxReturnRatio)}</td><td className="table-number">{ratio(result?.qqqReturnRatio)}</td>
          <td className="table-number">{signed(result ? result.excessReturnRatio * 100 : null, 'pp')}</td>
          <td>{window?.quoteEvidence.length ? <details className="cpi-evidence"><summary>查看</summary>
            {window.quoteEvidence.map((item) => <p key={item} className="research-muted"><code>{item}</code></p>)}
          </details> : '—'}</td>
        </tr>;
      })}
    </DataTable>
  </details>;
}

export function CpiStudyResult({ study }: { study: CpiStudy }) {
  const exploratory = study.mode === 'exploratory';
  const samples = [...study.samples].reverse();
  return <section className="research-subsection personal-result" id="cpi-result" aria-label="CPI 公告事件研究结果" tabIndex={-1}>
    <div className="research-row-title"><h3>CPI 公告研究 · SOXX 相对 QQQ</h3>
      <span className={exploratory ? 'research-tag nature-rumor' : 'research-tag'}>{cpiModeLabel[study.mode]}</span>
    </div>
    <p className="research-note">{study.startMonth} 至 {study.endMonth} · {cpiMetricLabel[study.metric]} · {cpiKindLabel[study.expectationKind]}
      （{study.provider}） · 截至 <UtcTime value={study.asOf} seconds /></p>
    <p className="research-note">预期差等于初值减去预期，以百分点计。
      {study.expectationKind === 'consensus'
        ? '市场一致预期四舍五入到一位小数后与初值相同，归为「符合预期」。'
        : '模型即时预测与初值的绝对差小于 0.05 个百分点，归为「符合预期」。'}</p>
    {study.mode === 'as_operated' && <p className="research-note">本机模式以公告时刻为决策点。预期须在公告前已采集，公告后采集的初值不参与预期差计算。</p>}
    {exploratory && <p className="research-note">探索模式允许缺少公告前时间证据的预期，结果仅供比较，不能用作预测信号。</p>}
    <Coverage study={study} />
    {!samples.length && <p className="research-note">截至所选时间没有可回放的公告，请核对参考月与同步状态。</p>}
    {!!samples.length && <>
      <section className="research-subsection">
        <h3>全部公告的市场反应</h3>
        <p className="research-muted">D0 是公告后首次收盘，D1 和 D5 分别顺延 1 和 5 个交易日。收益以 D0 前一交易日收盘为基准，包含隔夜和公告前波动。事后复权收益不代表公告后可执行的交易收益。</p>
        <SummaryTable title="CPI 公告窗口汇总" rows={study.summaries} exploratory={exploratory} />
        <p className="research-muted">各期限独立统计收盘收益中位数与 SOXX 跑赢 QQQ 的次数。{!exploratory && '区间为跑赢比例的 Wilson 95% 置信区间。'}样本少于 10 期时请谨慎解读。</p>
      </section>
      {study.coverage.nEligible > 0 ? <details className="research-details">
        <summary>按预期差分组（{study.coverage.nEligible} 期）</summary>
        {study.groupSummaries.map((group) => <section className="research-subsection" key={group.surpriseClass}>
          <h3>{groupLabel[group.surpriseClass]}</h3>
          <SummaryTable title={groupLabel[group.surpriseClass]} rows={group.summaries} exploratory={exploratory} />
        </section>)}
      </details> : <p className="research-note">没有可计算预期差的样本，暂不分组。</p>}
      {study.mode === 'strict_archive' && <WalkForward study={study} />}
      <Releases samples={samples} />
      <WindowReturns samples={samples} />
      <CalendarNotes samples={samples} />
    </>}
  </section>;
}
