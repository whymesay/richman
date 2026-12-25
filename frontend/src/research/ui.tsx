import { formatChange, formatPrice } from '../shared/price';
import { createContext, useContext, useEffect, useId, useRef, useState } from 'react';
import type { PropsWithChildren, ReactNode } from 'react';
import { FileSearch } from 'lucide-react';
import { Form, Link, isRouteErrorResponse, useLocation, useNavigation, useNavigationType, useRevalidator, useRouteError, useSearchParams } from 'react-router';
import type { LinkProps } from 'react-router';
import { DateInput } from '../shared/date-field';
import { FixtureBadge, UtcTime, safeSourceUrl } from '../shared/display';
import { newsArchivePath } from '../shared/newsArchive';
import { sourceLabel } from '../shared/sourceLabel';
import { SearchField } from '../shared/search-field';
import { RetryButton, StatePanel } from '../shared/states';
import { Notice, TableFrame } from '../shared/surfaces';
import { TrendLine } from '../shared/TrendLine';
import type { Instrument, SourceMeta } from '../stocks/contract';
import { stockPath } from '../stocks/contract';
import { formatVolume } from '../stocks/display';
import { researchApi } from './api';
import type { ClaimSource } from './api';
import type { AgentIssue, CalendarRelease, Claim, CounterEvidenceDecision, CounterEvidenceRef, Evidence, FinancialEvent, Method, ModelDiagnostic,
  Monitor, Nature, Period, ReportClaimRef, ResearchMaterial, Thesis, ThesisReview, ThesisStatus, Trigger, Unit } from './contract';
import { describeMacroSource } from './macroSources';
import { citedInstruments, claimAnchor, claimDraftPath, claimPath, counterEvidenceDraftPath, dispositionLabel, eventDraftPath } from './researchActions';

export { sourceLabel };
export const periodLabel: Record<Period, string> = { premarket: '盘前', intraday: '盘中', close: '盘后', weekly: '每周总结' };
export const triggerLabel: Record<Trigger, string> = {
  interval: '固定间隔', premarket: '美股盘前', intraday: '美股盘中', close: '美股收盘', weekly: '交易周收盘',
  probability: '隐含概率异动', signal: '新研究信号',
};
export const natureLabel: Record<Nature, string> = { official: '官方公告', report: '媒体报道', rumor: '市场传闻' };
export const thesisLabel: Record<ThesisStatus, string> = { watch: '跟踪中', supported: '暂获支持', challenged: '受到挑战', invalidated: '已失效' };
const modelStatusLabel: Record<ModelDiagnostic['status'], string> = {
  ok: '连接成功，结构化输出和引用有效。', not_configured: '未配置研究模型。', invalid_config: '研究模型配置无效。',
  busy: '研究模型正在处理另一项请求。', no_evidence: '本轮没有可供模型分析的证据。',
  connection_failed: '研究模型连接失败。', timeout: '研究模型请求超时。', http_error: '研究模型返回 HTTP 错误',
  invalid_json: '研究模型返回无效 JSON。', invalid_output: '研究模型输出不符合要求的结构。', invalid_citations: '研究模型引用无效。',
};
const titleFormat = new Intl.NumberFormat('zh-CN', { maximumFractionDigits: 2, minimumFractionDigits: 2 });
const pairedReturnFormat = new Intl.NumberFormat('zh-CN', { style: 'percent', maximumSignificantDigits: 6 });
const errorLabel: Record<string, string> = {
  market_check_running: '正在核对市场异动，完成后请刷新记录。',
  quote_check_running: '正在核对最新价，完成后请刷新记录。',
  quote_alerts_disabled: '最新价提醒已关闭。请在系统设置的功能开关中开启。',
  alert_not_found: '这条规则已被移除，请刷新记录。',
  invalid_alert_condition: '条件无效，请核对标的、方向和阈值。',
  wealth_changed: '余额、持仓或行情已更新。请刷新后核对，再保存本次变更。',
  incomplete_valuation: '仍有项目缺少有效估值，暂时无法记录完整快照。',
  balance_not_found: '这条记录已被移除，请刷新页面。',
  balance_limit: '最多可保存 100 条手动余额，请先合并或移除旧记录。',
  feed_order_changed: '其他页面已更新优先级，请刷新后重试。',
  feed_order_locked: '当前模式或部署配置已锁定此项。',
  invalid_feed_order: '请选择此市场支持的来源，不能重复或留空。',
  feed_storage_unavailable: '本地数据源配置保存失败，请稍后重试。',
  position_already_exists: '标的已有持仓，请刷新后选择加仓或编辑。',
  cashflow_changed: '收支记录已更新。请关闭窗口并重新载入账本，再核对后保存。',
  cashflow_future_date: '发生日期不能晚于今天。',
  cashflow_entry_not_found: '这笔收支已移除，请重新载入账本。',
  cashflow_csv_header: '请按模板填写表头。备注列可以省略。',
  cashflow_csv_too_large: '每次最多 500 笔、131,072 个字符。请分批导入。',
  cashflow_csv_encoding: '请将表格另存为 UTF-8 编码的 CSV 文件。',
  cashflow_csv_empty: '文件里没有可导入的收支记录。',
  cashflow_csv_invalid: '表格中有错误。请修正后再导入。',
  cashflow_csv_duplicates: '这些记录都已存在，没有导入新记录。',
  cashflow_csv_stale: '预览后账本已更新。请重新预览，再确认导入。',
  portfolio_changed: '持仓已更新，请刷新后核对。',
  position_oversold: '卖出数量不能超过持有数量。',
  position_cost_missing: '请先补录原持仓单位成本。',
  position_out_of_range: '数量或成本超出支持范围，请核对。',
  research_running: '已有研究正在运行，请稍后刷新。', report_not_found: '找不到这份研究报告。',
  invalid_credentials: '凭据无效，请检查填写的密钥。',
  integrations_changed: '其他页面已更新配置。已保留你的修改，请核对后再保存。',
  integration_locked: '此项已被部署环境锁定，请刷新后核对。',
  invalid_integration: '配置无效，请检查填写的内容。',
  integration_storage_unavailable: '暂时无法保存配置，请检查本机凭据存储。',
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
  intraday_interval_too_long: '美股盘中检查间隔为 15 至 390 分钟。',
  prediction_execution_close_invalid: '请选择有效的交易日收盘。',
  prediction_execution_close_outside_window: '指定收盘须晚于发布时间，并在预测到期收盘或之前。',
  prediction_execution_close_unexpected: '指定收盘规则才需要填写收盘日。',
  prediction_baseline_unavailable: '该标的没有可用于预测的最新完整日线。', portfolio_csv_header: 'CSV 表头至少包含 instrumentId 和 quantity。',
  portfolio_csv_encoding: '无法读取，请另存为 UTF-8 编码的 CSV 文件。',
  portfolio_csv_too_large: 'CSV 最多可包含 65,536 个字符，请拆成小文件后再导入。',
  portfolio_csv_stale: '持仓在预览后发生了变化。请重新核对，再确认导入。',
  portfolio_csv_empty: 'CSV 没有可导入的持仓。', instrument_not_found: '找不到所选标的。',
  market_source_unavailable: '行情源暂不可用。添加关注需要最新完整日线。',
  invalid_cpi_study: '请检查 CPI 参考月份、预期来源和观察截止时间。截止时间不能晚于当前 UTC 时间。',
  invalid_archive_date_range: '开始日期须早于或等于结束日期。',
  news_retry_unavailable: '正文采集已暂停、信源未开启或文章正在采集。请刷新状态后再试。',
  news_article_not_found: '未找到要补采的文章。',
};

export function formatNumber(value: number | null | undefined) {
  return value === null || value === undefined ? '—' : titleFormat.format(value);
}
export function signed(value: number | null, unit: Unit = 'percent') {
  if (value === null) return '—';
  if (unit === 'percent') return formatChange(value);
  const sign = value > 0 ? '+' : value < 0 ? '−' : '';
  return `${sign}${formatNumber(Math.abs(value))}${unit === 'pp' ? ' 个百分点' : ' 点'}`;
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
export const modelIssueLabel: Record<AgentIssue, string> = {
  credentials: '模型鉴权失败。', configuration: '模型拒绝请求，请核对配置。', rate_limit: '模型服务限流。',
  timeout: '模型响应超时。', unavailable: '模型服务暂时无法连接。',
};

export function modelDiagnosticLabel({ status, httpStatus, cooldown }: ModelDiagnostic) {
  if (cooldown) return <>{modelIssueLabel[cooldown.reason]}
    {httpStatus !== null && <>HTTP {httpStatus}。</>}
    本期记录的最早重试时间为 <UtcTime value={cooldown.until} seconds />。
  </>;
  return httpStatus === null ? modelStatusLabel[status] : `${modelStatusLabel[status]}（${httpStatus}）。`;
}
export function Panel({ title, action, headingId, children }: PropsWithChildren<{ title: string; action?: ReactNode; headingId?: string }>) {
  return <section className="research-panel" aria-labelledby={headingId}><div className="research-panel-heading">
    <h2 id={headingId} tabIndex={headingId ? -1 : undefined}>{title}</h2>{action}</div>{children}</section>;
}

export function DataTable({ labels, children, caption, stickyFirst, numericColumns = [] }: PropsWithChildren<{
  labels: string[]; caption: string; stickyFirst?: boolean; numericColumns?: number[];
}>) {
  return (
    <TableFrame label={caption} className="research-table">
      <table className="ui-table research-data-table" data-sticky={stickyFirst ? 'first' : undefined}><caption className="sr-only">{caption}</caption>
        <thead><tr>{labels.map((label, index) => (
          <th key={label} scope="col" className={numericColumns.includes(index) ? 'table-number' : undefined}>{label}</th>
        ))}</tr></thead>
        <tbody>{children}</tbody>
      </table>
    </TableFrame>
  );
}

export const EvidenceNumbers = createContext<ReadonlyMap<string, number> | null>(null);

export type EvidenceLinkFor = (id: string) => Pick<LinkProps, 'to' | 'state' | 'replace' | 'preventScrollReset'>;

export function EvidenceLinks({ ids, evidence = [], reportId, evidenceLink, iconOnly }: {
  ids: string[]; evidence?: Evidence[]; reportId?: string; evidenceLink?: EvidenceLinkFor; iconOnly?: boolean;
}) {
  const numbers = useContext(EvidenceNumbers);
  if (!ids.length) return null;
  const titles = new Map(evidence.map((item) => [item.id, item.title]));
  const query = reportId ? `?reportId=${encodeURIComponent(reportId)}` : '';
  return <span className="research-citations">{[...new Set(ids)].map((id, index) => {
    const number = numbers?.get(id) ?? index + 1;
    return <Link {...(evidenceLink?.(id) ?? { to: `/history/evidence/${encodeURIComponent(id)}${query}` })}
      title={iconOnly ? `查看证据 · ${titles.get(id) ?? id}` : titles.get(id)}
      key={id} aria-label={`证据 ${number}${titles.has(id) ? ` · ${titles.get(id)}` : ''}`}>
      {iconOnly ? <FileSearch aria-hidden="true" size={16} /> : numbers ? `E${number}` : number}
    </Link>;
  })}</span>;
}

function MaterialDetails({ material, nature }: { material: ResearchMaterial; nature: Nature | null }) {
  const outlook = material.outlook;
  const outlookUrl = safeSourceUrl(outlook?.url);
  const originUrl = safeSourceUrl(material.reportedFromUrl);
  return <>
    {material.accession && <p>SEC 文件编号 {material.accession} · {material.form}
      {material.filed && ` · 申报日 ${material.filed}`}{material.reportDate && ` · 报告日期 ${material.reportDate}`}</p>}
    {material.financials.length > 0 && <DataTable caption="已披露财务数据" labels={['指标', '报告期', '披露值', '对照期', '对照值', '变动']}
      numericColumns={[2, 4, 5]}>
      {material.financials.map((row) => {
        const url = safeSourceUrl(row.url);
        const delta = row.previousValue === null ? null : row.value - row.previousValue;
        return <tr key={row.label}>
          <th scope="row">{url ? <a className="text-link" href={url} target="_blank" rel="noreferrer">{row.label} ↗</a> : row.label}</th>
          <td>{row.start ? `${row.start} 至 ` : '截至 '}{row.end}</td><td className="table-number">{formatNumber(row.value)} {row.unit}</td>
          <td>{row.previousEnd ? `${row.previousStart ? `${row.previousStart} 至 ` : '截至 '}${row.previousEnd}` : '—'}</td>
          <td className="table-number">{row.previousValue === null ? '—' : `${formatNumber(row.previousValue)} ${row.unit}`}</td>
          <td className="table-number">{delta === null ? '—' : `${delta > 0 ? '+' : ''}${formatNumber(delta)} ${row.unit === '%' ? '个百分点' : row.unit}`}</td>
        </tr>;
      })}
    </DataTable>}
    {outlook && <>
      <p>{outlookUrl ? <a className="text-link" href={outlookUrl} target="_blank" rel="noreferrer">{outlook.period} 管理层指引 ↗</a> : `${outlook.period} 管理层指引`}
        {outlook.comparisonPeriod && ` · 公告对照财季 ${outlook.comparisonPeriod}`} · 待实际披露验证</p>
      <DataTable caption="管理层指引区间" labels={['指标', '口径', '下限', '上限']} numericColumns={[2, 3]}>
        {outlook.ranges.map((row) => <tr key={`${row.label}-${row.basis}`}>
          <th scope="row">{row.label}</th><td>{row.basis}</td>
          {row.approximate ? <td colSpan={2} className="table-number">约 {formatNumber(row.low)} {row.unit}</td>
            : <><td className="table-number">{formatNumber(row.low)} {row.unit}</td><td className="table-number">{formatNumber(row.high)} {row.unit}</td></>}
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
        <strong>{excerpt.archive
          ? <Link className="text-link" to={newsArchivePath(excerpt.archive)}>{excerpt.label}</Link>
          : url ? <a className="text-link" href={url} target="_blank" rel="noreferrer">{excerpt.label} ↗</a> : excerpt.label}</strong>{' · '}{excerpt.text}
      </p>;
    })}
  </>;
}

const smallRate = new Intl.NumberFormat('zh-CN', { minimumFractionDigits: 2, maximumFractionDigits: 10 });

export function evidenceValue(item: Pick<Evidence, 'value' | 'unit' | 'kind'>) {
  if (item.value == null) return '—';
  if (item.unit === 'probability') return ratio(item.value);
  const reference = item.unit === '倍' ? 1 : 0;
  // Rounded output must never say a displayed zero is above or below zero.
  const nearReference = item.kind === 'calculation' && item.value !== reference
    && Math.abs(item.value - reference) < 0.005;
  const number = item.kind === 'price' ? formatPrice(item.value)
    : item.kind === 'volume' ? formatVolume(item.value)
    : item.kind === 'derivative' && item.unit === '%' && Math.abs(item.value) >= 1e-10 ? smallRate.format(item.value)
    : item.kind === 'derivative' && item.unit === '%' && item.value !== 0 ? String(item.value)
    : nearReference ? String(item.value) : formatNumber(item.value);
  const unit = item.unit === 'percent' ? '%' : item.unit === 'value' ? null : item.unit;
  return unit ? number + ' ' + unit : number;
}

function VolumeInputs({ samples, unit, evidenceLink }: {
  samples: { id: string; day: string; value: number }[]; unit: string; evidenceLink: EvidenceLinkFor;
}) {
  const current = samples[samples.length - 1];
  const previous = samples.slice(0, -1);
  const mean = previous.reduce((sum, row) => sum + row.value / previous.length, 0);
  const peak = Math.max(...samples.map(row => row.value));
  const percent = (value: number) => `${peak ? 100 * (value / peak) : 0}%`;
  return <>
    <figure className="agent-close-history">
      <figcaption>成交量 · {unit}　虚线为此前 {previous.length} 期均量</figcaption>
      <div className="agent-volume-bars" aria-hidden="true">
        {samples.map(row => <span key={row.id} style={{ height: percent(row.value) }} />)}
        <i style={{ bottom: percent(mean) }} />
      </div>
      <div><span>{samples[0].day}</span><span>当期 {current.day}</span></div>
    </figure>
    <DataTable caption="成交量倍数的逐日输入" labels={['日期', `成交量（${unit}）`, '用途']} numericColumns={[1]}>
      {samples.map(row => <tr key={row.id}>
        <th scope="row"><Link className="text-link" {...evidenceLink(row.id)}>{row.day}</Link></th>
        <td className="table-number">{Number.isInteger(row.value) ? formatVolume(row.value) : row.value}</td>
        <td>{row === current ? '当期' : '计算均量'}</td>
      </tr>)}
    </DataTable>
  </>;
}

function CalculationInputs({ ids, evidence, reportId, evidenceLink }: {
  ids: string[]; evidence?: Evidence[]; reportId?: string; evidenceLink?: EvidenceLinkFor;
}) {
  const fallback = <p>计算输入（按公式顺序）
    <EvidenceLinks ids={ids} evidence={evidence} reportId={reportId} evidenceLink={evidenceLink} /></p>;
  if (!evidenceLink || !evidence || (ids.length < 6 && ids.length !== 2)) return fallback;
  const byId = new Map(evidence.map(item => [item.id, item]));
  const first = byId.get(ids[0]);
  if (ids.length === 2) {
    const previous = byId.get(ids[1]);
    const before = previous?.calculation?.inputEvidenceIds;
    const after = first?.calculation?.inputEvidenceIds;
    if (!previous?.calculation || !first?.calculation || !before || !after ||
      ![6, 21, 61].includes(before.length) || before.length !== after.length || before.at(-1) !== after[0] ||
      first.unit !== '%' || previous.unit !== '%' || first.value == null || previous.value == null ||
      first.calculation.formula !== previous.calculation.formula || first.source !== previous.source ||
      first.instruments.length !== 1 || previous.instruments.length !== 1 ||
      first.instruments[0] !== previous.instruments[0]) return fallback;
    const baseline = byId.get(before[0])?.eventDate;
    const boundary = byId.get(after[0])?.eventDate;
    const last = byId.get(after[after.length - 1])?.eventDate;
    if (!baseline || !boundary || !last || baseline >= boundary || boundary >= last ||
      previous.eventDate !== boundary || first.eventDate !== last) return fallback;
    return <DataTable caption="相邻窗口的风险指标" labels={['窗口', '起止收盘日', '指标值']} numericColumns={[2]}>
      {([['前期', baseline, previous], ['本期', boundary, first]] as const).map(([label, start, row]) => <tr key={row.id}>
        <th scope="row"><Link className="text-link" {...evidenceLink(row.id)}>{label} · {before.length - 1} 期</Link></th>
        <td>{start} 至 {row.eventDate}</td>
        <td className="table-number">{evidenceValue(row)}</td>
      </tr>)}
    </DataTable>;
  }
  if (first?.kind === 'volume' && first.unit && ids.length === 21) {
    const samples: { id: string; day: string; value: number }[] = [];
    for (const id of ids) {
      const item = byId.get(id);
      const previous = samples.at(-1);
      if (!item?.eventDate || item.kind !== 'volume' || item.value == null || item.value < 0 ||
        item.source !== first.source || item.unit !== first.unit || item.instruments.length !== 1 ||
        item.instruments[0] !== first.instruments[0] || (previous && previous.day >= item.eventDate)) return fallback;
      samples.push({ id, day: item.eventDate, value: item.value });
    }
    return <VolumeInputs samples={samples} unit={first.unit} evidenceLink={evidenceLink} />;
  }
  const bars: { id: string; day: string; close: number; change: number | null; drawdown: number }[] = [];
  let peak = 0;
  for (const id of ids) {
    const item = byId.get(id);
    const previous = bars.at(-1);
    if (!first || !item?.eventDate || item.kind !== 'price' || item.value == null || item.value <= 0 ||
      item.source !== first.source || item.unit !== first.unit || item.instruments.length !== 1 ||
      item.instruments[0] !== first.instruments[0] || (previous && previous.day >= item.eventDate)) return fallback;
    peak = Math.max(peak, item.value);
    bars.push({ id, day: item.eventDate, close: item.value, drawdown: item.value / peak - 1,
      change: previous ? item.value / previous.close - 1 : null });
  }
  return <>
    <figure className="agent-close-history">
      <figcaption>窗口收盘价 · {first?.unit}</figcaption>
      <TrendLine bars={bars} />
      <div><span>{bars[0].day}</span><span>{bars.at(-1)?.day}</span></div>
    </figure>
    <DataTable caption="风险计算使用的逐日收盘价" labels={['交易日', '收盘价', '日收益', '回撤']} numericColumns={[1, 2, 3]}>
      {bars.map(bar => <tr key={bar.id}>
        <th scope="row"><Link className="text-link" {...evidenceLink(bar.id)}>{bar.day}</Link></th>
        <td className="table-number">{bar.close}</td>
        <td className="table-number">{ratio(bar.change)}</td>
        <td className="table-number">{ratio(bar.drawdown)}</td>
      </tr>)}
    </DataTable>
  </>;
}

export function EvidenceRow({ item, evidence, reportId, evidenceLink, embedded = false }: {
  embedded?: boolean; item: Evidence; evidence?: Evidence[]; reportId?: string; evidenceLink?: EvidenceLinkFor;
}) {
  const number = useContext(EvidenceNumbers)?.get(item.id);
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
        {number != null && <span className="research-tag">E{number}</span>}
        {url ? <a className="text-link" href={url} target="_blank" rel="noreferrer">{item.title} ↗</a>
          : local?.startsWith('/api/') ? <a className="text-link" href={local} target="_blank" rel="noreferrer">{item.title} ↗</a>
            : local ? <Link className="text-link" to={local}>{item.title}</Link> : <strong>{item.title}</strong>}
        {item.value !== null && <strong>{evidenceValue(item)}</strong>}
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
              <DataTable caption="计算使用的逐日收益" labels={['会话日期', ...item.instruments]} numericColumns={[1, 2]}>
                {pairedReturns.map(({ sessionDate, leftReturn, rightReturn }) => <tr key={sessionDate}>
                  <th scope="row">{sessionDate}</th>
                  <td className="table-number">{pairedReturnFormat.format(leftReturn)}</td>
                  <td className="table-number">{pairedReturnFormat.format(rightReturn)}</td>
                </tr>)}
              </DataTable>
              {embedded ? <details><summary>查看任务保存的完整精度数据</summary>
                <pre className="agent-sample-json">{JSON.stringify(pairedReturns, null, 2)}</pre>
              </details> : <p><a className="text-link" target="_blank" rel="noreferrer"
                href={`${researchApi}/evidence/${encodeURIComponent(item.id)}${reportId ? `?reportId=${encodeURIComponent(reportId)}` : ''}`}>
                查看完整精度数据（JSON） ↗</a></p>}
            </>)}
        {calculation.inputEvidenceIds.length > 0 && <CalculationInputs ids={calculation.inputEvidenceIds}
          evidence={evidence} reportId={reportId} evidenceLink={evidenceLink} />}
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

export function Claims({ items, evidence, reportId, evidenceLink, section, annotation }: {
  items: Claim[]; evidence: Evidence[]; reportId?: string; evidenceLink?: EvidenceLinkFor; section?: ReportClaimRef['section'];
  annotation?: (item: Claim) => ReactNode;
}) {
  if (!items.length) return <p className="research-muted">暂无可引用的结论。</p>;
  return <ul className="research-claims">{items.map((item, claimIndex) => {
    const reference = reportId && section ? { reportId, section, claimIndex } : null;
    return <li key={claimIndex} id={section && claimAnchor(section, claimIndex)} tabIndex={section ? -1 : undefined}>
      <span className="research-claim-copy"><ClaimContent item={item} evidence={evidence} reportId={reportId} evidenceLink={evidenceLink} /></span>
      {annotation?.(item)}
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

export function ArchiveLink({ evidence, instrument }: { evidence: Evidence[]; instrument?: string }) {
  const primary = evidence.find(row => row.kind === 'news' && row.material?.excerpts.some(text => text.archive));
  const article = primary?.material?.excerpts.find(text => text.archive)?.archive;
  if (!article || !primary) return null;
  return <Link className="text-link" to={newsArchivePath(article, { instrument })} aria-label={`阅读正文 · ${primary.title}`}>
    阅读正文
  </Link>;
}

export function EventDetails({ event }: { event: FinancialEvent }) {
  return <details className="research-details">
    <summary>影响逻辑与证据</summary>
    <dl className="research-facts">
      {event.analysis && <div><dt>最近分析</dt><dd>
        <UtcTime value={event.analysis.analyzedAt} /> · {event.analysis.model} ·{' '}
        <Link className="text-link" to={`/history/${encodeURIComponent(event.analysis.reportId)}`}>第 {event.analysis.revision} 版报告</Link>
        <EvidenceLinks ids={event.analysis.evidenceIds} evidence={event.evidence} reportId={event.analysis.reportId} />
      </dd></div>}
      <div><dt>影响方向 / 周期</dt><dd>{{ positive: '偏正面', negative: '偏负面', uncertain: '待确认' }[event.direction]} · {event.horizon}</dd></div>
      <div><dt>影响逻辑</dt><dd>{event.reasoning}</dd></div><div><dt>反面因素</dt><dd>{event.counterpoint}</dd></div>
      <div><dt>预期差</dt><dd>{event.expectation}</dd></div><div><dt>后续验证</dt><dd>{event.nextCheck}</dd></div>
      {event.thesisIds.length > 0 && <div><dt>相关主题</dt><dd>{event.thesisIds.map((id, index) => <Link className="text-link" key={id} to={`/thesis?id=${id}`}>主题 {index + 1} </Link>)}</dd></div>}
    </dl>
    <ul className="research-list">{event.evidence.map((item) => <EvidenceRow key={item.id} item={item} />)}</ul>
  </details>;
}

export function EventList({ events, detailed = false, reportId, thesisActions = false }: {
  events: FinancialEvent[]; detailed?: boolean; reportId?: string; thesisActions?: boolean;
}) {
  if (!events.length) return <StatePanel layout="compact" title="暂无匹配情报" />;
  return (
    <ul className="research-list">{events.map((event) => (
      <li className="research-list-item" key={event.id} id={thesisActions ? `event-${event.id}` : undefined} tabIndex={thesisActions ? -1 : undefined}>
        <div className="research-row-title"><h3>{event.title}</h3><span className={`research-tag nature-${event.nature}`}>{natureLabel[event.nature]}</span></div>
        <p className="research-meta"><UtcTime value={event.publishedAt} /> <span>{event.evidence.length} 条来源</span>
          <ArchiveLink evidence={event.evidence} />
          {event.analysisPending && <span className="research-tag">分析待更新</span>}
          {event.evidence.some((item) => item.source === 'demo') && <FixtureBadge />}
          {event.instruments.slice(0, 5).map((asset) => <Link className="text-link" key={asset} to={stockPath(asset)}>{labelSymbol(asset)}</Link>)}
          {event.topics.map((topic) => <span key={topic}>{topic}</span>)}
        </p>
        {detailed && <EventDetails event={event} />}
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
  ))}</ul> : <StatePanel layout="compact" title="暂无官方发布日程" />;
}

export function SourcesTable({ items, caption = '来源和时效', fetchedLabel = '最近获取' }: {
  items: SourceMeta[]; caption?: string; fetchedLabel?: string;
}) {
  return items.length ? <DataTable caption={caption} labels={['来源', '状态', '范围', '数据截止', fetchedLabel]}>
    {items.map((item, index) => {
      const macro = describeMacroSource(item);
      const pending = (item.source.startsWith('kibot:') || item.source === 'bls:cpi' || item.source === 'alfred:cpi')
        && item.status === 'empty' && !item.fetchedAt;
      return <tr key={`${item.source}-${index}`}><th scope="row">{macro?.name ?? sourceLabel[item.source] ?? item.source}</th>
        <td><span className="research-tag" data-state={item.status}>{macro?.status ?? (pending ? '等待首次取数' : sourceLabel[item.status])}</span></td>
        <td>{item.venue ?? '—'}</td>
        <td><UtcTime value={item.through} /></td><td><UtcTime value={item.fetchedAt} /></td></tr>;
    })}
  </DataTable> : <StatePanel layout="compact" title="暂无来源状态" description="完成首轮研究后将显示采集状态。" />;
}

export function InstrumentOptions({ items }: { items: Instrument[] }) {
  return <>{items.map(({ id, symbol, name }) => <option key={id} value={id}>{symbol}{symbol === name ? '' : ` · ${name}`}</option>)}</>;
}

type ArchiveFieldsProps = { instruments: Instrument[]; theses: Thesis[]; monitors: Monitor[]; eventFilters?: boolean };

export function archiveClearPath(query: URLSearchParams) {
  const limit = query.get('limit');
  return limit ? `?${new URLSearchParams({ limit })}` : '.';
}

export function ArchiveForm(props: ArchiveFieldsProps) {
  const [query] = useSearchParams();
  const [reset, setReset] = useState(0);
  const filters = new URLSearchParams(query);
  filters.delete('cursor');
  filters.delete('limit');
  const limit = query.get('limit');
  return <Form className="research-form research-filters" method="get" preventScrollReset>
    {limit && <input type="hidden" name="limit" value={limit} />}
    <ArchiveFields key={`${filters}:${reset}`} query={query} {...props} />
    <div className="research-filter-actions">
      <Link className="research-ghost-link" to={archiveClearPath(query)} preventScrollReset onClick={(event) => {
        if (event.button === 0 && !event.ctrlKey && !event.metaKey && !event.altKey && !event.shiftKey &&
            !filters.size && !query.has('cursor')) {
          event.preventDefault();
          setReset((version) => version + 1);
        }
      }}>清除筛选</Link>
      <button type="submit" className="research-primary">应用筛选</button>
    </div>
  </Form>;
}

function ArchiveFields({ query, instruments, theses, monitors, eventFilters }: ArchiveFieldsProps & { query: URLSearchParams }) {
  const id = useId();
  const [keyword, setKeyword] = useState(query.get('q') ?? '');
  const [start, setStart] = useState(query.get('start') ?? '');
  const [end, setEnd] = useState(query.get('end') ?? '');
  const reversed = Boolean(start && end && start > end);
  const now = new Date();
  const today = now.toISOString().slice(0, 10);
  const recentRanges = [7, 30].map((days) => ({
    days,
    start: new Date(now.getTime() - (days - 1) * 86_400_000).toISOString().slice(0, 10),
  }));

  const advanced = <>
    <label className="research-field"><span>投资主题</span><select name="thesis" defaultValue={query.get('thesis') ?? ''}>
      <option value="">全部主题</option>{theses.map(({ id, title }) => <option value={id} key={id}>{title}</option>)}
    </select></label>
    <label className="research-field"><span>研究任务</span><select name="task" defaultValue={query.get('task') ?? ''}>
      <option value="">全部任务</option>{monitors.map(({ id, name }) => <option value={id} key={id}>{name}</option>)}
    </select></label>
  </>;

  return <>
    {eventFilters && <div className="research-field research-event-search">
      <label htmlFor={`${id}-keyword`}>搜索事件</label>
      <SearchField id={`${id}-keyword`} name="q" value={keyword} onValueChange={setKeyword} maxLength={120}
        placeholder="标题、行业或标的" clearLabel="清除事件关键词" />
    </div>}
    <div className="research-filter-fields">
      <fieldset className="research-date-range">
        <legend>日期范围 <span>UTC</span></legend>
        <div className="research-date-fields">
          <label className="research-field"><span>开始日期</span>
            <DateInput name="start" value={start} onChange={(event) => setStart(event.currentTarget.value)} />
          </label>
          <label className="research-field"><span>结束日期</span>
            <DateInput name="end" value={end} min={start || undefined} onChange={(event) => setEnd(event.currentTarget.value)}
              aria-invalid={reversed || undefined} aria-describedby={reversed ? `${id}-dates` : undefined} />
          </label>
        </div>
        {reversed && <p className="research-date-error" id={`${id}-dates`} role="status">结束日期须在开始日期当天或之后。</p>}
        <div className="research-date-presets" role="group" aria-label="日期快捷选项">
          {recentRanges.map((range) => <button className="button-quiet" key={range.days} type="button"
            aria-pressed={start === range.start && end === today} onClick={() => { setStart(range.start); setEnd(today); }}>
            近 {range.days} 天
          </button>)}
          <button className="button-quiet" type="button" aria-pressed={!start && !end}
            onClick={() => { setStart(''); setEnd(''); }}>不限日期</button>
        </div>
      </fieldset>
      <div className="research-filter-options">
        {eventFilters && <label className="research-field"><span>信息性质</span><select name="nature" defaultValue={query.get('nature') ?? ''}>
          <option value="">不限</option>{Object.entries(natureLabel).map(([value, label]) => <option value={value} key={value}>{label}</option>)}
        </select></label>}
        <label className="research-field"><span>标的</span><select name="instrument" defaultValue={query.get('instrument') ?? ''}>
          <option value="">全部标的</option><InstrumentOptions items={instruments} />
        </select></label>
        {eventFilters ? <details className="research-more-filters" open={!!(query.get('thesis') || query.get('task'))}>
          <summary>投资主题与研究任务</summary>
          <div>{advanced}</div>
        </details> : advanced}
      </div>
    </div>
  </>;
}

export function ArchivePager({ previousCursor, nextCursor, countLabel, resultsHeading }: {
  previousCursor: string | null; nextCursor: string | null; countLabel: string; resultsHeading: string;
}) {
  const [query] = useSearchParams();
  const location = useLocation();
  const navigation = useNavigation();
  const navigationType = useNavigationType();
  const pageTurn = navigationType !== 'POP' && location.state?.archiveResults === resultsHeading;
  const pendingSearch = navigation.state === 'loading' && navigation.location.pathname === location.pathname
    ? navigation.location.search : null;

  useEffect(() => {
    if (!pageTurn) return;
    const heading = document.getElementById(resultsHeading);
    heading?.focus({ preventScroll: true });
    heading?.scrollIntoView({ block: 'start' });
  }, [location.key, pageTurn, resultsHeading]);

  function url(cursor: string | null) {
    if (!cursor) return null;
    const params = new URLSearchParams(query);
    params.set('cursor', cursor);
    return `?${params}`;
  }
  const previousUrl = url(previousCursor);
  const nextUrl = url(nextCursor);
  const directions = [
    { label: '上一页', icon: '‹', to: previousUrl, rel: 'prev' },
    { label: '下一页', icon: '›', to: nextUrl, rel: 'next' },
  ];
  const pendingLabel = directions.find(({ to }) => to && to === pendingSearch)?.label;
  if (!previousUrl && !nextUrl) return null;

  return <nav className="research-pagination" aria-label="分页">
    {directions.map(({ label, icon, to, rel }) => {
      const content = <><span className="research-page-arrow" aria-hidden="true">{icon}</span><span>{label}</span></>;
      return to ? <Link className="button-quiet research-page-control" key={rel} data-direction={rel} rel={rel} to={to}
        preventScrollReset state={{ archiveResults: resultsHeading }} aria-busy={to === pendingSearch}>{content}</Link> :
        <button className="button-quiet research-page-control" key={rel} data-direction={rel} type="button" disabled>{content}</button>;
    })}
    <p className="research-page-count" role="status"><span>{countLabel}</span>
      {pendingLabel && <small>正在打开{pendingLabel}…</small>}</p>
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
  const inFlight = useRef(false);
  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState('');
  const [problem, setProblem] = useState('');
  function clearFeedback() {
    setProblem('');
    setMessage('');
  }
  async function execute(action: () => Promise<void | string>, success = '') {
    if (inFlight.current) return;
    inFlight.current = true;
    setBusy(true);
    clearFeedback();
    try {
      const result = await action();
      setMessage(result ?? success);
    } catch (error) {
      const code = error instanceof Error ? error.message : '';
      setProblem(errorLabel[code] ?? (code.startsWith('portfolio_csv_row:')
        ? `CSV 第 ${code.split(':')[1]} 行存在无效或重复的持仓。` : '操作未完成，请检查输入或确认本地后端已启动。'));
    } finally {
      inFlight.current = false;
      setBusy(false);
    }
  }
  return { busy, message, problem, execute, clearFeedback, clearProblem: () => setProblem(''), refresh: revalidator.revalidate };
}

export function Feedback({ message, problem }: { message?: string; problem?: string }) {
  return <>{message && <Notice tone="success" announce="polite">{message}</Notice>}
    {problem && <Notice tone="error" announce="assertive">{problem}</Notice>}</>;
}

export function NewResearchNotice({ reportId, initialId }: { reportId?: string; initialId?: string }) {
  return <div role="status">{reportId && reportId !== initialId && <Notice>
    有新研究可查看。<Link className="text-link" to={`/history/${encodeURIComponent(reportId)}`}>查看归档 ↗</Link>
  </Notice>}</div>;
}

export function ResearchRouteError() {
  const error = useRouteError();
  const missing = isRouteErrorResponse(error) && error.status === 404;
  const revalidator = useRevalidator();
  if (missing) return <StatePanel layout="page" kind="missing" title="找不到研究记录"
    description="可在研究历史中查找其他已保存的记录。"
    actions={<Link className="secondary-button" to="/history">查看研究历史</Link>} />;
  return <StatePanel layout="page" kind="error" title="暂时无法加载研究数据" description="请确认本地后端已启动，再重试当前页面。"
    actions={<RetryButton pending={revalidator.state !== 'idle'} onRetry={() => void revalidator.revalidate()} />} />;
}
