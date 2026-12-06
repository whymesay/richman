import { useState } from 'react';
import type { PropsWithChildren, ReactNode } from 'react';
import { Form, Link, useRevalidator, useRouteError, useSearchParams, isRouteErrorResponse } from 'react-router';
import type { LinkProps } from 'react-router';
import { FixtureBadge, UtcTime, safeSourceUrl } from '../shared/display';
import type { Instrument, SourceMeta } from '../stocks/contract';
import { stockPath } from '../stocks/contract';
import { researchApi } from './api';
import type { ClaimSource } from './api';
import type { CalendarRelease, Claim, CounterEvidenceDecision, CounterEvidenceRef, Evidence, FinancialEvent, Method, ModelDiagnostic,
  Monitor, Nature, Period, ReportClaimRef, ResearchMaterial, Thesis, ThesisReview, ThesisStatus, Trigger, Unit } from './contract';
import { describeMacroSource } from './macroSources';
import { citedInstruments, claimAnchor, claimDraftPath, claimPath, counterEvidenceDraftPath, dispositionLabel, eventDraftPath } from './researchActions';

export const periodLabel: Record<Period, string> = { premarket: '盘前', intraday: '盘中', close: '盘后', weekly: '每周总结' };
export const triggerLabel: Record<Trigger, string> = {
  interval: '固定间隔', premarket: '美股盘前', close: '美股收盘', weekly: '交易周收盘', probability: '隐含概率异动', signal: '新研究信号',
};
export const natureLabel: Record<Nature, string> = { official: '官方公告', report: '媒体报道', rumor: '市场传闻' };
export const thesisLabel: Record<ThesisStatus, string> = { watch: '跟踪中', supported: '暂获支持', challenged: '受到挑战', invalidated: '已失效' };
export const sourceLabel: Record<string, string> = {
  demo: '本地样例', alpaca: 'Alpaca', massive: 'Massive', aihot: 'AIHOT', polymarket: 'Polymarket', coinbase: 'Coinbase',
  yfinance: 'Yahoo Finance', alpha_vantage: 'Alpha Vantage', finnhub: 'Finnhub',
  binance: 'Binance', 'binance-futures': 'Binance 合约', okx: 'OKX', none: '未接入', fresh: '可用', stale: '已过期', empty: '暂无数据', unavailable: '暂不可用',
  calculation: '本地计算',
  'bls:cpi': 'BLS 官方 CPI 公告', 'kibot:SOXX': 'Kibot 访客 · SOXX', 'kibot:QQQ': 'Kibot 访客 · QQQ',
};
const modelStatusLabel: Record<ModelDiagnostic['status'], string> = {
  ok: '连接成功，结构化输出和引用有效。', not_configured: '未配置研究模型。', invalid_config: '研究模型配置无效。',
  busy: '研究模型正在处理另一项请求。', no_evidence: '本轮没有可供模型分析的证据。',
  connection_failed: '研究模型连接失败。', timeout: '研究模型请求超时。', http_error: '研究模型返回 HTTP 错误',
  invalid_json: '研究模型返回无效 JSON。', invalid_output: '研究模型输出不符合要求的结构。', invalid_citations: '研究模型引用无效。',
};
const titleFormat = new Intl.NumberFormat('zh-CN', { maximumFractionDigits: 2, minimumFractionDigits: 2 });
const pairedReturnFormat = new Intl.NumberFormat('zh-CN', { style: 'percent', maximumSignificantDigits: 6 });
const dateFormat = new Intl.DateTimeFormat('zh-CN', { month: '2-digit', day: '2-digit', hour: '2-digit', minute: '2-digit', hourCycle: 'h23' });
const errorLabel: Record<string, string> = {
  research_running: '已有研究正在运行，请稍后刷新。', report_not_found: '找不到这份研究报告。',
  invalid_credentials: '凭据无效，请检查填写的密钥。',
  calendar_subscription_duplicate: '已保存相同的日历订阅。',
  calendar_subscriptions_changed: '发布日历已由其他页面修改。列表已刷新，请核对后再保存。',
  calendar_storage_unavailable: '暂时无法保存日历订阅，请检查研究归档。',
  thesis_changed: '主题刚被更新，请刷新后重试。', monitor_changed: '任务刚被更新，请刷新后重试。',
  counter_evidence_outdated: '原假设或失效条件已更新，请核对当前修订。',
  counter_evidence_not_found: '找不到这条归档反证。', research_claim_not_found: '找不到这条归档判断。',
  prediction_evidence_report_mismatch: '预测证据与原判断来自不同报告，请重新从原报告打开草稿。',
  unknown_research_evidence: '找不到所选版本的证据，请刷新引用后重试。', probability_market_required: '隐含概率监控需要填写 Polymarket 条件 ID。',
  probability_market_not_found: '找不到该 Polymarket 合约，请返回市场详情核对。',
  probability_market_closed: '合约已关闭或到期，请选择仍可交易的合约。',
  probability_outcome_unavailable: '所选结果已不可用，请重新打开合约详情核对。',
  probability_upstream_unavailable: 'Polymarket 数据暂不可用，请稍后重试。',
  polymarket_association_reason_required: '请填写并确认所选标的与合约的关联依据。',
  polymarket_association_instruments_required: '请为这条关联依据选择标的。',
  polymarket_rolling_interval_too_long: '滚动一小时模式的检查间隔为 15 至 60 分钟。',
  prediction_execution_close_invalid: '请选择有效的交易日收盘。',
  prediction_execution_close_outside_window: '指定收盘须晚于发布时间，并在预测到期收盘或之前。',
  prediction_execution_close_unexpected: '指定收盘规则才需要填写收盘日。',
  prediction_baseline_unavailable: '该标的没有可用于预测的最新完整日线。', portfolio_csv_header: 'CSV 表头至少包含 instrumentId 和 quantity。',
  portfolio_csv_empty: 'CSV 没有可导入的持仓。', instrument_not_found: '找不到所选标的。',
  market_source_unavailable: '行情源暂不可用。添加关注需要最新完整日线。',
  invalid_archive_date_range: '开始日期须早于或等于结束日期。',
};

export function formatNumber(value: number | null | undefined) {
  return value === null || value === undefined ? '—' : titleFormat.format(value);
}
export function signed(value: number | null, unit: Unit = 'percent') {
  if (value === null) return '—';
  const sign = value > 0 ? '+' : value < 0 ? '−' : '';
  return `${sign}${formatNumber(Math.abs(value))}${{ percent: '%', pp: ' 个百分点', points: ' 点' }[unit]}`;
}
export function ratio(value: number | null | undefined) {
  return value === null || value === undefined ? '—' : `${formatNumber(value * 100)}%`;
}
export function labelSymbol(value: string) {
  return value.split(':').at(-1) ?? value;
}
export function MethodLabel({ method }: { method: Method }) {
  return <span className="research-tag">{method === 'local_model' ? '自部署模型' : '本地规则'}</span>;
}
export function modelDiagnosticLabel({ status, httpStatus }: ModelDiagnostic) {
  return httpStatus === null ? modelStatusLabel[status] : `${modelStatusLabel[status]}（${httpStatus}）。`;
}
export function LocalTime({ value }: { value: string | null }) {
  return value ? <time dateTime={value} title={new Date(value).toISOString()}>{dateFormat.format(new Date(value))}</time> : <span>—</span>;
}

export function PageHeading({ title, description, children }: { title: string; description?: string; children?: ReactNode }) {
  return (
    <header className="research-heading">
      <div><h1 tabIndex={-1}>{title}</h1>{description && <p>{description}</p>}</div>
      {children && <div className="research-actions">{children}</div>}
    </header>
  );
}

export function Empty({ title, children }: PropsWithChildren<{ title: string }>) {
  return <div className="research-empty"><h2>{title}</h2>{children}</div>;
}

export function Panel({ title, action, children }: PropsWithChildren<{ title: string; action?: ReactNode }>) {
  return <section className="research-panel"><div className="research-panel-heading"><h2>{title}</h2>{action}</div>{children}</section>;
}

export function DataTable({ labels, children, caption }: PropsWithChildren<{ labels: string[]; caption: string }>) {
  return (
    <div className="research-table-scroll" role="region" aria-label={caption} tabIndex={0}>
      <table className="research-table"><caption className="sr-only">{caption}</caption>
        <thead><tr>{labels.map((label) => <th key={label} scope="col">{label}</th>)}</tr></thead>
        <tbody>{children}</tbody>
      </table>
    </div>
  );
}

export type EvidenceLinkFor = (id: string) => Pick<LinkProps, 'to' | 'state' | 'replace' | 'preventScrollReset'>;

export function EvidenceLinks({ ids, evidence = [], reportId, evidenceLink }: {
  ids: string[]; evidence?: Evidence[]; reportId?: string; evidenceLink?: EvidenceLinkFor;
}) {
  const titles = new Map(evidence.map((item) => [item.id, item.title]));
  const query = reportId ? `?reportId=${encodeURIComponent(reportId)}` : '';
  return <span className="research-citations">{[...new Set(ids)].map((id, index) => (
    <Link {...(evidenceLink?.(id) ?? { to: `/history/evidence/${encodeURIComponent(id)}${query}` })}
      title={titles.get(id)} key={id} aria-label={`证据 ${index + 1}${titles.has(id) ? ` · ${titles.get(id)}` : ''}`}>{index + 1}</Link>
  ))}</span>;
}

function MaterialDetails({ material, nature }: { material: ResearchMaterial; nature: Nature | null }) {
  const outlook = material.outlook;
  const outlookUrl = safeSourceUrl(outlook?.url);
  const originUrl = safeSourceUrl(material.reportedFromUrl);
  return <>
    {material.accession && <p>SEC 文件编号 {material.accession} · {material.form}
      {material.filed && ` · 申报日 ${material.filed}`}{material.reportDate && ` · 报告日期 ${material.reportDate}`}</p>}
    {material.financials.length > 0 && <DataTable caption="已披露财务数据" labels={['指标', '报告期', '披露值', '对照期', '对照值', '变动']}>
      {material.financials.map((row) => {
        const url = safeSourceUrl(row.url);
        const delta = row.previousValue === null ? null : row.value - row.previousValue;
        return <tr key={row.label}>
          <th scope="row">{url ? <a className="text-link" href={url} target="_blank" rel="noreferrer">{row.label} ↗</a> : row.label}</th>
          <td>{row.start ? `${row.start} 至 ` : '截至 '}{row.end}</td><td>{formatNumber(row.value)} {row.unit}</td>
          <td>{row.previousEnd ? `${row.previousStart ? `${row.previousStart} 至 ` : '截至 '}${row.previousEnd}` : '—'}</td>
          <td>{row.previousValue === null ? '—' : `${formatNumber(row.previousValue)} ${row.unit}`}</td>
          <td>{delta === null ? '—' : `${delta > 0 ? '+' : ''}${formatNumber(delta)} ${row.unit === '%' ? '个百分点' : row.unit}`}</td>
        </tr>;
      })}
    </DataTable>}
    {outlook && <>
      <p>{outlookUrl ? <a className="text-link" href={outlookUrl} target="_blank" rel="noreferrer">{outlook.period} 管理层指引 ↗</a> : `${outlook.period} 管理层指引`}
        {outlook.comparisonPeriod && ` · 公告对照财季 ${outlook.comparisonPeriod}`} · 待实际披露验证</p>
      <DataTable caption="管理层指引区间" labels={['指标', '口径', '下限', '上限']}>
        {outlook.ranges.map((row) => <tr key={`${row.label}-${row.basis}`}>
          <th scope="row">{row.label}</th><td>{row.basis}</td>
          {row.approximate ? <td colSpan={2}>约 {formatNumber(row.low)} {row.unit}</td>
            : <><td>{formatNumber(row.low)} {row.unit}</td><td>{formatNumber(row.high)} {row.unit}</td></>}
        </tr>)}
      </DataTable>
    </>}
    {originUrl ? <p>转述来源 <a className="text-link" href={originUrl} target="_blank" rel="noreferrer">{material.reportedFrom ?? new URL(originUrl).hostname} ↗</a></p>
      : material.reportedFrom && <p>转述来源 {material.reportedFrom}</p>}
    {(nature === 'report' || nature === 'rumor') && <p className="research-muted">
      {material.reportedFrom || originUrl ? '转述内容待核对原始披露。' : '订阅未声明是否转述，报道内容待交叉核对。'}
    </p>}
    {material.excerpts.map((excerpt) => {
      const url = safeSourceUrl(excerpt.url);
      return <p className="source-text" key={`${excerpt.label}-${excerpt.text}`}>
        <strong>{url ? <a className="text-link" href={url} target="_blank" rel="noreferrer">{excerpt.label} ↗</a> : excerpt.label}</strong>{' · '}{excerpt.text}
      </p>;
    })}
  </>;
}

export function EvidenceRow({ item, evidence, reportId, evidenceLink }: {
  item: Evidence; evidence?: Evidence[]; reportId?: string; evidenceLink?: EvidenceLinkFor;
}) {
  const url = safeSourceUrl(item.url);
  const local = item.url?.match(/^\/(?:stocks|crypto|prediction-markets|api\/v1\/demo\/news)\/[\w%:.-]+$/)?.[0];
  const { filing, calculation } = item;
  const conceptUrl = safeSourceUrl(filing?.conceptUrl);
  const sampleWindow = calculation?.window;
  const pairedReturns = sampleWindow?.pairedReturns;
  const sampleSources = Object.entries(sampleWindow?.sources ?? {});
  const rules = item.polymarket?.rulesText;
  return (
    <li className="research-list-item">
      <div className="research-row-title">
        {url ? <a className="text-link" href={url} target="_blank" rel="noreferrer">{item.title} ↗</a>
          : local?.startsWith('/api/') ? <a className="text-link" href={local} target="_blank" rel="noreferrer">{item.title} ↗</a>
            : local ? <Link className="text-link" to={local}>{item.title}</Link> : <strong>{item.title}</strong>}
        {item.value !== null && <strong>{formatNumber(item.value)} {item.unit}</strong>}
      </div>
      <p className="research-muted">{sourceLabel[item.source] ?? item.source} {item.eventDate && `· ${item.eventDate}`} {item.publishedAt && <>· 发布 <UtcTime value={item.publishedAt} /></>}</p>
      {item.observedAt && <p className="research-muted">采集 <UtcTime value={item.observedAt} /></p>}
      {filing && <>
        <dl className="research-facts">
          {filing.start && <div><dt>会计期初</dt><dd>{filing.start}</dd></div>}
          <div><dt>会计期末</dt><dd>{filing.end}</dd></div>
          <div><dt>申报日期</dt><dd>{filing.filed}</dd></div>
        </dl>
        <p>{filing.form} · 文件编号 {filing.accession}</p>
        {conceptUrl && <p><a className="text-link" href={conceptUrl} target="_blank" rel="noreferrer">us-gaap:{filing.field} ↗</a></p>}
      </>}
      {item.detail && <p>{item.detail}</p>}
      {item.material && <MaterialDetails material={item.material} nature={item.nature} />}
      {rules && !item.detail?.includes(rules) && <>
        <h3>归档判定规则</h3>
        <p className="source-text">{rules}</p>
      </>}
      {calculation && <>
        <dl className="research-facts">
          <div><dt>计算公式</dt><dd>{calculation.formula}</dd></div>
          {sampleWindow && <>
            <div><dt>请求起止日期</dt><dd>{sampleWindow.startDate} 至 {sampleWindow.endDate}</dd></div>
            <div><dt>样本起止日期</dt><dd>{sampleWindow.firstSampleDate && sampleWindow.lastSampleDate
              ? `${sampleWindow.firstSampleDate} 至 ${sampleWindow.lastSampleDate}` : '—'}</dd></div>
            <div><dt>共同样本数</dt><dd>{sampleWindow.sampleCount}</dd></div>
            <div><dt>日线来源</dt><dd>{sampleSources.length > 0 ? <ul className="research-list">
              {sampleSources.map(([id, source]) => <li key={id}>{id} · {sourceLabel[source] ?? source}</li>)}
            </ul> : '暂无可用行情'}</dd></div>
            <div><dt>截点与对齐</dt><dd>{sampleWindow.alignment}</dd></div>
          </>}
        </dl>
        {sampleWindow && (pairedReturns == null ? <p className="research-muted">此归档未保存逐日收益。</p>
          : pairedReturns.length === 0 ? <p className="research-muted">此窗口没有匹配的日收益。</p>
            : <>
              <DataTable caption="计算使用的逐日收益" labels={['会话日期', ...item.instruments]}>
                {pairedReturns.map(({ sessionDate, leftReturn, rightReturn }) => <tr key={sessionDate}>
                  <th scope="row">{sessionDate}</th>
                  <td>{pairedReturnFormat.format(leftReturn)}</td>
                  <td>{pairedReturnFormat.format(rightReturn)}</td>
                </tr>)}
              </DataTable>
              <p><a className="text-link" target="_blank" rel="noreferrer"
                href={`${researchApi}/evidence/${encodeURIComponent(item.id)}${reportId ? `?reportId=${encodeURIComponent(reportId)}` : ''}`}>
                查看完整精度数据（JSON） ↗</a></p>
            </>)}
        {calculation.inputEvidenceIds.length > 0 && <p>计算输入（按公式顺序）
          <EvidenceLinks ids={calculation.inputEvidenceIds} evidence={evidence} reportId={reportId} evidenceLink={evidenceLink} /></p>}
      </>}
    </li>
  );
}

function ClaimContent({ item, evidence, reportId, evidenceLink }: {
  item: Claim; evidence: Evidence[]; reportId?: string; evidenceLink?: EvidenceLinkFor;
}) {
  const { startDate, endDate, startAt, endAt } = item.numericFact ?? {};
  return <>
    {item.numericFact && <><span className="research-tag">可核验数字</span>{' '}</>}
    {item.text}<EvidenceLinks ids={item.evidenceIds} evidence={evidence} reportId={reportId} evidenceLink={evidenceLink} />
    {(startDate || endDate || startAt || endAt) && <span className="research-meta">
      {(startDate || endDate) && <span>数据日期 {[startDate, endDate].filter(Boolean).join(' 至 ')}</span>}
      {(startAt || endAt) && <span>{startAt && endAt ? '观测时段' : '观测时点'} <UtcTime value={startAt ?? endAt ?? null} />
        {startAt && endAt && <> 至 <UtcTime value={endAt} /></>}</span>}
    </span>}
  </>;
}

export function Claims({ items, evidence, reportId, evidenceLink, section }: {
  items: Claim[]; evidence: Evidence[]; reportId?: string; evidenceLink?: EvidenceLinkFor; section?: ReportClaimRef['section'];
}) {
  if (!items.length) return <p className="research-muted">暂无可引用的结论。</p>;
  return <ul className="research-claims">{items.map((item, claimIndex) => {
    const reference = reportId && section ? { reportId, section, claimIndex } : null;
    return <li key={claimIndex} id={section && claimAnchor(section, claimIndex)} tabIndex={section ? -1 : undefined}>
      <ClaimContent item={item} evidence={evidence} reportId={reportId} evidenceLink={evidenceLink} />
      {reference && item.evidenceIds.length > 0 && <div className="research-actions research-claim-actions">
        <Link className="text-link" to={claimDraftPath('/agents', reference)}>建立监控</Link>
        {citedInstruments(evidence, item.evidenceIds).length > 0 &&
          <Link className="text-link" to={claimDraftPath('/lab', reference)}>起草方向预测</Link>}
      </div>}
    </li>;
  })}</ul>;
}

export function ArchivedClaim({ source }: { source: ClaimSource }) {
  return <div className="research-origin">
    <p><ClaimContent item={source.claim} evidence={source.report.evidence} reportId={source.report.id} /></p>
    <div className="research-actions"><MethodLabel method={source.report.method} />
      <Link className="text-link" to={claimPath(source.reference)}>查看原报告中的判断</Link></div>
  </div>;
}

export function CounterEvidenceActions({ thesisId, source, dispositions = ['confirmed', 'dismissed', 'deferred'] }: {
  thesisId: string; source: CounterEvidenceRef; dispositions?: CounterEvidenceDecision['disposition'][];
}) {
  return <div className="research-actions research-claim-actions" role="group" aria-label="反证处置">
    {dispositions.map((disposition) => <Link className="text-link" key={disposition}
      to={counterEvidenceDraftPath(thesisId, source, disposition)}>{dispositionLabel[disposition]}</Link>)}
  </div>;
}

export function ThesisReviewDetails({ review, evidence, reportId }: { review: ThesisReview; evidence: Evidence[]; reportId?: string }) {
  const cited = new Set(review.hypothesisReviews.flatMap((item) => [
    ...item.supportEvidenceIds, ...item.invalidationMatches.flatMap((match) => match.evidenceIds),
  ]));
  return <>
    <p>{review.conclusion}<EvidenceLinks ids={review.evidenceIds.filter((id) => !cited.has(id))} evidence={evidence} reportId={reportId} /></p>
    {review.hypothesisReviews.length > 0 ? <>
      <p className="research-muted">对照主题修订 {review.revision}</p>
      <ul className="research-list">{review.hypothesisReviews.map((item) => <li key={item.hypothesisIndex} className="research-list-item">
        <strong>假设 {item.hypothesisIndex + 1} · {item.text}</strong>
        <p className="research-muted">已保存判断 · {thesisLabel[item.savedStatus]}</p>
        <ul className="research-claims">
          {item.invalidationMatches.map((match, matchIndex) => <li key={matchIndex}>
            挑战线索 · 失效条件「{match.text}」<EvidenceLinks ids={match.evidenceIds} evidence={evidence} reportId={reportId} />
            {reportId && <CounterEvidenceActions thesisId={review.thesisId} source={{ reportId, hypothesisIndex: item.hypothesisIndex, matchIndex }} />}
          </li>)}
          {item.supportEvidenceIds.length > 0 && <li>支持线索<EvidenceLinks ids={item.supportEvidenceIds} evidence={evidence} reportId={reportId} /></li>}
        </ul>
        <p className="research-muted">下一步 · {item.nextCheck}</p>
      </li>)}</ul>
    </> : review.nextCheck && <p className="research-muted">下一步 · {review.nextCheck}</p>}
  </>;
}

export function EventList({ events, detailed = false, reportId, thesisActions = false }: {
  events: FinancialEvent[]; detailed?: boolean; reportId?: string; thesisActions?: boolean;
}) {
  if (!events.length) return <p className="research-muted">暂无匹配情报。</p>;
  return (
    <ul className="research-list">{events.map((event) => (
      <li className="research-list-item" key={event.id} id={thesisActions ? `event-${event.id}` : undefined} tabIndex={thesisActions ? -1 : undefined}>
        <div className="research-row-title"><h3>{event.title}</h3><span className={`research-tag nature-${event.nature}`}>{natureLabel[event.nature]}</span></div>
        <p className="research-meta"><LocalTime value={event.publishedAt} /> <span>{event.evidence.length} 条来源</span>
          {event.analysisPending && <span className="research-tag">分析待更新</span>}
          {event.evidence.some((item) => item.source === 'demo') && <FixtureBadge />}
          {event.instruments.slice(0, 5).map((asset) => <Link className="text-link" key={asset} to={stockPath(asset)}>{labelSymbol(asset)}</Link>)}
          {event.topics.map((topic) => <span key={topic}>{topic}</span>)}
        </p>
        {detailed && <details className="research-details">
          <summary>影响逻辑与证据</summary>
          <dl className="research-facts">
            {event.analysis && <div><dt>最近分析</dt><dd>
              <LocalTime value={event.analysis.analyzedAt} /> · {event.analysis.model} ·{' '}
              <Link className="text-link" to={`/history/${encodeURIComponent(event.analysis.reportId)}`}>第 {event.analysis.revision} 版报告</Link>
              <EvidenceLinks ids={event.analysis.evidenceIds} evidence={event.evidence} reportId={event.analysis.reportId} />
            </dd></div>}
            <div><dt>影响方向 / 周期</dt><dd>{{ positive: '偏正面', negative: '偏负面', uncertain: '待确认' }[event.direction]} · {event.horizon}</dd></div>
            <div><dt>影响逻辑</dt><dd>{event.reasoning}</dd></div><div><dt>反面因素</dt><dd>{event.counterpoint}</dd></div>
            <div><dt>预期差</dt><dd>{event.expectation}</dd></div><div><dt>后续验证</dt><dd>{event.nextCheck}</dd></div>
            {event.thesisIds.length > 0 && <div><dt>相关主题</dt><dd>{event.thesisIds.map((id, index) => <Link className="text-link" key={id} to={`/thesis?id=${id}`}>主题 {index + 1} </Link>)}</dd></div>}
          </dl>
          <ul className="research-list">{event.evidence.map((item) => <EvidenceRow key={item.id} item={item} />)}</ul>
        </details>}
        {!detailed && <EvidenceLinks ids={event.evidence.map((item) => item.id)} evidence={event.evidence} reportId={reportId} />}
        {thesisActions && <Link className="text-link research-event-action" to={eventDraftPath(event.id, reportId)}>加入主题</Link>}
      </li>
    ))}</ul>
  );
}

export function CalendarList({ releases }: { releases: CalendarRelease[] }) {
  return releases.length ? <ul className="research-list">{releases.map((release) => (
    <li className="research-list-item research-row-title" key={release.id}>
      <a href={safeSourceUrl(release.url) ?? undefined} target="_blank" rel="noreferrer" className="text-link">{release.title}</a>
      {release.scheduledAt ? <UtcTime value={release.scheduledAt} /> : <time dateTime={release.date}>{release.date}</time>}
    </li>
  ))}</ul> : <p className="research-muted">暂无已接入的官方发布日期。</p>;
}

export function SourcesTable({ items, caption = '来源和时效' }: { items: SourceMeta[]; caption?: string }) {
  return items.length ? <DataTable caption={caption} labels={['来源', '状态', '范围', '数据截止', '最近获取']}>
    {items.map((item, index) => {
      const macro = describeMacroSource(item);
      const pending = item.source.startsWith('kibot:') && item.status === 'empty' && !item.fetchedAt;
      return <tr key={`${item.source}-${index}`}><th scope="row">{macro?.name ?? sourceLabel[item.source] ?? item.source}</th>
        <td>{macro?.status ?? (pending ? '等待首次取数' : sourceLabel[item.status])}</td><td>{item.venue ?? '—'}</td>
        <td><UtcTime value={item.through} /></td><td><UtcTime value={item.fetchedAt} /></td></tr>;
    })}
  </DataTable> : <p className="research-muted">完成首轮研究后将显示来源状态。</p>;
}

export function InstrumentOptions({ items }: { items: Instrument[] }) {
  return <>{items.map(({ id, symbol, name }) => <option key={id} value={id}>{symbol}{symbol === name ? '' : ` · ${name}`}</option>)}</>;
}

export function ArchiveForm({ instruments, theses, monitors, children }: PropsWithChildren<{
  instruments: Instrument[]; theses: Thesis[]; monitors: Monitor[];
}>) {
  const [query] = useSearchParams();
  return <Form className="research-form research-filters" key={query.toString()} method="get">
    {children}
    <label className="research-field"><span>开始日期（UTC）</span><input name="start" type="date" defaultValue={query.get('start') ?? ''} /></label>
    <label className="research-field"><span>结束日期（UTC）</span><input name="end" type="date" defaultValue={query.get('end') ?? ''} /></label>
    <label className="research-field"><span>标的</span><select name="instrument" defaultValue={query.get('instrument') ?? ''}>
      <option value="">全部标的</option><InstrumentOptions items={instruments} />
    </select></label>
    <label className="research-field"><span>投资主题</span><select name="thesis" defaultValue={query.get('thesis') ?? ''}>
      <option value="">全部主题</option>{theses.map(({ id, title }) => <option value={id} key={id}>{title}</option>)}
    </select></label>
    <label className="research-field"><span>研究任务</span><select name="task" defaultValue={query.get('task') ?? ''}>
      <option value="">全部任务</option>{monitors.map(({ id, name }) => <option value={id} key={id}>{name}</option>)}
    </select></label>
    <div className="research-actions"><button type="submit" className="research-primary">筛选</button><Link className="text-link" to=".">清除</Link></div>
  </Form>;
}

export function ArchivePager({ previousCursor, nextCursor }: { previousCursor: string | null; nextCursor: string | null }) {
  const [query] = useSearchParams();
  if (!previousCursor && !nextCursor) return null;
  function url(cursor: string) {
    const params = new URLSearchParams(query);
    params.set('cursor', cursor);
    return `?${params}`;
  }
  return <nav className="research-actions research-pagination" aria-label="分页">
    {previousCursor && <Link className="text-link" to={url(previousCursor)}>上一页</Link>}
    {nextCursor && <Link className="text-link" to={url(nextCursor)}>下一页</Link>}
  </nav>;
}

export function UseChosenEvidence({ items, name = 'evidenceIds', selected = [] }: { items: Evidence[]; name?: string; selected?: string[] }) {
  if (!items.length) return null;
  const refs = new Set(selected);
  const options = [...items.filter((item) => refs.has(item.id)), ...items.filter((item) => !refs.has(item.id))];
  return <label className="research-field"><span>关联证据（可选，可多选）</span>
    <select name={name} multiple size={4} defaultValue={selected}>{options.slice(0, 36).map((item) => <option key={item.id} value={item.id}>{item.title}</option>)}</select>
  </label>;
}

export function useResearchAction() {
  const revalidator = useRevalidator();
  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState('');
  const [problem, setProblem] = useState('');
  function clearFeedback() {
    setProblem('');
    setMessage('');
  }
  async function execute(action: () => Promise<void>, success = '') {
    if (busy) return;
    setBusy(true);
    clearFeedback();
    try {
      await action();
      setMessage(success);
    } catch (error) {
      const code = error instanceof Error ? error.message : '';
      setProblem(errorLabel[code] ?? (code.startsWith('portfolio_csv_row:')
        ? `CSV 第 ${code.split(':')[1]} 行存在无效或重复的持仓。` : '操作未完成，请检查输入或确认本地后端已启动。'));
    } finally {
      setBusy(false);
    }
  }
  return { busy, message, problem, execute, clearFeedback, clearProblem: () => setProblem(''), refresh: revalidator.revalidate };
}

export function Feedback({ message, problem }: { message?: string; problem?: string }) {
  return <>{message && <p className="research-feedback" role="status">{message}</p>}{problem && <p className="research-feedback is-error" role="alert">{problem}</p>}</>;
}

export function NewResearchNotice({ reportId, initialId }: { reportId?: string; initialId?: string }) {
  return <div role="status">{reportId && reportId !== initialId && <p className="research-feedback">
    有新研究可查看。<Link className="text-link" to={`/history/${encodeURIComponent(reportId)}`}>查看归档 ↗</Link>
  </p>}</div>;
}

export function ResearchRouteError() {
  const error = useRouteError();
  const missing = isRouteErrorResponse(error) && error.status === 404;
  const revalidator = useRevalidator();
  return <><PageHeading title={missing ? '找不到研究记录' : '暂时无法加载研究数据'} />
    <Empty title={missing ? '这条记录不可用' : '请确认本地后端已启动'}>
      {missing ? <Link className="text-link" to="/history">查看研究历史</Link> :
        <button className="secondary-button" type="button" disabled={revalidator.state !== 'idle'} onClick={() => void revalidator.revalidate()}>重试</button>}
    </Empty></>;
}
