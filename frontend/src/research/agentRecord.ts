import type { AgentSourceCheck, AgentComparison, AgentCondition, AgentEventWindow, AgentMetricCheck, AgentModelCall, AgentTaskResult, AgentTracking, Claim } from './contract';
import { downloadText } from './downloadText';
import { comparisonLabel, returnComparisons, signedReturn } from './agentWindows';

export const statusLabel: Record<AgentTaskResult['status'], string> = {
  queued: '排队中', running: '执行中', completed: '已完成', failed: '执行失败', needs_review: '待人工复核', cancelled: '已取消',
};

export function agentTopicLabel(topic: string) {
  const contract = /^(0x[0-9a-f]{64}):(.+)$/i.exec(topic);
  if (!contract) return topic;
  const [, id, outcome] = contract;
  return `Polymarket · ${outcome} · ${id.slice(0, 6)}…${id.slice(-6)}`;
}

export function taskStatusLabel(task: Pick<AgentTaskResult, 'status' | 'waitingForEvidence'>
  & Partial<Pick<AgentTaskResult, 'retryBlocked'>>) {
  if (task.retryBlocked === 'expired') return '报告已过期';
  if (task.status !== 'needs_review' || !task.waitingForEvidence) return statusLabel[task.status];
  return task.retryBlocked === 'superseded' ? '当时缺少对照' : '等待补证';
}

const toolNames = new Map(Object.entries({
  search_sources: '自主联网检索', verify_source: '外部数据核对', external_window: '补采区间收益',
  compare_report: '本期报告对照', previous_observations: '历史观测', price_window: '区间收益',
  relative_window: '同期基准对照', risk_window: '回撤与波动率', event_window: '公告后复盘',
  quote_change: '同一合约快照差额', volume_window: '相对成交量', macro_window: '宏观序列变化',
  macro_revision: '宏观前值修订', filing_comparison: '财报同表对照',
  list_instruments: '标的目录', list_crypto_instruments: '加密资产目录', get_instrument_overview: '标的行情',
  get_crypto_overview: '加密资产行情', get_latest_report: '最近一期报告', get_research_history: '研究历史',
  search_financial_events: '事件检索', get_macro_updates: '宏观更新', run_price_replay: '价格回放',
  get_portfolio_risk: '组合风险', list_prediction_markets: '预测市场目录',
  get_prediction_market: '预测市场详情', get_prediction_market_history: '历史盘口',
}));
const toolIssues = new Map(Object.entries({
  incompatible_benchmark: '没有同类、同币种的可比基准', incomplete_sessions: '完整交易日不足或日线不连续',
  missing_volume: '缺少成交量或交易单位', invalid_volume_baseline: '对照期均量不可用',
  missing_macro_history: '该版宏观序列的历史记录不足', no_fresh_snapshot: '没有符合截止时间的有效行情快照',
  snapshot_mismatch: '快照与归档观测不一致', no_comparable_filing: '申报中缺少口径一致的可比列',
  unknown_tool: '未提供此工具', scope_denied: '当前任务未授权该数据范围',
  invalid_arguments: '请求参数不符合工具要求', tool_unavailable: '工具暂时不可用',
  instrument_not_found: '找不到标的', crypto_instrument_required: '需要加密资产标的',
  overview_unavailable: '标的行情暂不可用', prediction_history_not_found: '找不到历史盘口',
  prediction_market_not_found: '找不到合约', prediction_markets_unavailable: '预测市场暂不可用',
}));

export function toolName(tool: string) {
  return toolNames.get(tool) ?? tool;
}

export function toolStatus(step: AgentTaskResult['steps'][number]) {
  if (step.tool === 'search_sources' && step.status === 'ok') return '已检索，候选来源须核对后使用';
  if (step.tool === 'verify_source' && step.status === 'ok') {
    const check = (step.output as { packet?: { check?: AgentSourceCheck } } | null)?.packet?.check;
    if (!check) return '核对记录缺失';
    const primary = check.sessionDate + ' · ' + check.primary + ' ' + check.primaryValue + ' ' + check.unit;
    const compared = check.state === 'matched' ? '当期在容差内' : '当期冲突';
    return primary + (check.alternate
      ? ' / ' + check.alternate + ' ' + check.alternateValue + ' ' + check.unit + ' · ' + compared
      : ' · 仅单源') + ' · 核对时间 ' + check.checkedAt;
  }
  if (step.status === 'ok') return step.evidenceIds.length ? '成功' : '查询完成，未返回可引用证据';
  return toolIssues.get(step.error ?? '') ?? step.error ?? '查询失败';
}

export const verdictLabel: Record<AgentTracking['verdict'], string> = {
  initial: '首次研判', supported: '新证据支持', challenged: '新证据挑战', inconclusive: '仍待验证',
};
export const watchLabel: Record<AgentTracking['watch'], string> = {
  any: '相关证据', price: '价格', news: '公告与正文', fundamental: '财务数据', macro: '宏观观测',
  probability: '合约概率', derivative: '衍生品数据',
};

export const directions: Record<AgentCondition['direction'], string> = { higher: '高于', lower: '低于', unchanged: '等于' };
export const conditionResults: Record<AgentComparison['result'], string> = {
  met: '已满足', missed: '未满足', pending: '等待新观测', revision: '同一期数据修订', incomparable: '观测口径不可比',
  unobserved: '缺少可比的目标日收盘价',
};

export const metricState: Record<AgentMetricCheck['status'], string> = {
  pending: '等待新收盘', continued: '方向延续', changed: '方向改变',
  unavailable: '样本不足', incomparable: '口径不一致',
};

export function metricBasis(check: AgentMetricCheck) {
  return check.referenceValue === 1 ? '相对此前均量' : '相对零值';
}

// A previous close by itself cannot establish the previous rolling return.
// Keep the link to the archived calculation even across intervening news.
export function citedRetest(task: AgentTaskResult, claim: Claim) {
  if (!task.reading || !task.metricChecks?.length) return;
  // A finding can cite the same calculation in all four sections. Attach
  // its baseline once, to the first claim in display and export order.
  const { summary, risks, nextChecks, pendingJudgments } = task.reading;
  const claims = [...summary, ...risks, ...nextChecks, ...(pendingJudgments ?? [])];
  return task.metricChecks.find(check => {
    const ref = check.observedEvidenceId;
    if (!check.sourceTaskId || check.sourceTaskId === task.id || !check.sourceEvidenceId
      || !ref || claims.find(row => row.evidenceIds.includes(ref)) !== claim
      || !check.observedDate || check.observedDate <= check.eventDate
      || (check.status !== 'continued' && check.status !== 'changed')
      || check.observedValue == null || !Number.isFinite(check.observedValue) || !Number.isFinite(check.value)) return false;
    const current = task.evidence.find(row => row.id === ref);
    const same = Math.sign(check.value - check.referenceValue) === Math.sign(check.observedValue - check.referenceValue);
    return current?.kind === 'calculation' && current.eventDate === check.observedDate
      && current.value === check.observedValue && current.unit === check.unit && same === (check.status === 'continued');
  });
}

export function retestQuestion(check: AgentMetricCheck) {
  const repeat = check.test === 'repeat';
  const answer = repeat === (check.status === 'continued') ? '是' : '否';
  return `方向是否${repeat ? '延续' : '改变'}？${answer}`;
}

export const eventState: Record<AgentEventWindow['status'], string> = {
  observed: '已复盘', pending: '等待完整日线', missing: '缺少可比样本',
};

export const callLabel: Record<AgentModelCall['outcome'], string> = {
  tools: '请求工具', final: '提交判断', insufficient: '证据不足', invalid: '未通过校验', timeout: '超时', error: '请求失败',
};

export function conditionPeriod(condition: AgentCondition, topic: string, task: AgentTaskResult, planned = false) {
  if (task.evidence.some(row => row.id === condition.evidenceId && row.kind === 'macro')) {
    return planned ? '后续报告中首次可比的读数是否' : '后续报告中首次可比的读数';
  }
  const suffix = planned ? '同口径观测是否' : '';
  if (!condition.sessions || !condition.targetDate) return '下一期' + suffix;
  const unit = topic.startsWith('CRYPTO:') ? '完整 UTC 日' : '交易日';
  return `第 ${condition.sessions} 个${unit}（${condition.targetDate}）` + suffix;
}

export function macroComparisonNote(task: AgentTaskResult) {
  const comparison = task.comparison;
  if (!comparison || !['met', 'missed'].includes(comparison.result)) return;
  const before = task.evidence.find(row => row.id === comparison.condition.evidenceId);
  const after = task.evidence.find(row => row.id === comparison.observedId);
  if (before?.kind !== 'macro' || after?.kind !== 'macro' || !before.eventDate || !after.eventDate
    || before.eventDate >= after.eventDate || before.source !== after.source
    || before.unit !== after.unit || before.title !== after.title) return;
  const start = before.eventDate;
  const end = after.eventDate;
  const between = task.evidence.some(row => row.kind === 'macro' && row.title === before.title
    && row.source === before.source && row.unit === before.unit && row.eventDate && row.eventDate > start && row.eventDate < end);
  return `跨报告核对 ${start} 与 ${end} 的读数。` + (between ? '两者之间还有其他统计期，本次核对跨越多期。' : '');
}

export function evidenceNumbers(task: AgentTaskResult) {
  return new Map(task.evidence.map((row, index) => [row.id, task.evidenceNumbers?.[index] ?? index + 1]));
}

export function macroRevision(task: AgentTaskResult) {
  const step = task.steps.find(row => row.tool === 'macro_revision' && row.status === 'ok' && row.requestedBy === 'system');
  const data = step?.output;
  if (!step || !data || typeof data !== 'object'
    || !('previousReportId' in data) || typeof data.previousReportId !== 'string' || !data.previousReportId
    || !('samePeriod' in data) || typeof data.samePeriod !== 'boolean'
    || !('vintageDates' in data) || !Array.isArray(data.vintageDates)) return null;
  const dates: unknown[] = data.vintageDates;
  const count = data.samePeriod ? 1 : 3;
  const inputs = data.samePeriod ? 2 : 3;
  if (step.evidenceIds.length !== count + inputs || dates.length !== inputs
    || dates.some(day => typeof day !== 'string' || !/^\d{4}-\d{2}-\d{2}$/.test(day))) return null;
  const rows = step.evidenceIds.map(id => task.evidence.find(row => row.id === id));
  if (rows.some((row, index) => !row || !row.eventDate || row.value == null
    || (index < count ? !row.calculation : row.kind !== 'macro'))) return null;
  const points = rows.slice(count).map((row, index) => ({
    title: ['旧版前值', '修订前值', '本期读数'][index], row: row!, vintage: String(dates[index]),
  }));
  const changes = rows.slice(0, count).map((row, index) => ({
    title: ['前值修订', '同版相邻观测变化', '跨报告净变化'][index], row: row!,
  }));
  return { previousReportId: data.previousReportId, samePeriod: data.samePeriod, points, changes };
}

export function quotePair(task: AgentTaskResult) {
  const step = task.steps.find(row => row.tool === 'quote_change' && row.status === 'ok' && row.requestedBy === 'system');
  if (!step || step.evidenceIds.length !== 3) return null;
  const [delta, current, earlier] = step.evidenceIds.map(id => task.evidence.find(item => item.id === id));
  if (!delta || !current || !earlier || !current.observedAt || !earlier.observedAt
    || current.kind !== earlier.kind || !['probability', 'derivative'].includes(current.kind)
    || delta.calculation?.inputEvidenceIds[0] !== current.id || delta.calculation.inputEvidenceIds[1] !== earlier.id) return null;
  return { delta, current, earlier, title: current.kind === 'probability' ? '同一结果盘口中点' : '同一合约指标' };
}

export function canExportTask(task: AgentTaskResult) {
  return task.status === 'completed' && task.origin && task.tracking
    && !!task.reading?.summary.length && task.reviews?.at(-1)?.outcome === 'verified';
}

// Export the verified reading and the inputs needed to check it. Omit URLs, raw tool
// output, conversation data, personal associations and third-party article text.
export function agentRecord(task: AgentTaskResult) {
  const { reading, origin, comparison, tracking } = task;
  if (!canExportTask(task) || !reading || !origin || !tracking) return;
  const numbers = evidenceNumbers(task);
  const evidence = new Map(task.evidence.map(row => [row.id, { row, ref: `[E${numbers.get(row.id)}]` }]));
  const cited = new Set<string>();
  function cite(id: string) {
    cited.add(id);
    return evidence.get(id)?.ref ?? '[缺失引用]';
  }
  const lines = [
    `Richman · 自主研究 · ${origin.topic}`,
    reading.headline,
    task.evidence.some(row => row.source === 'demo') ? '本地样例，仅用于演示。' : '仅供研究。请核对原始资料。',
    `证据截止  ${origin.asOf}    创建时间  ${task.createdAt}`,
    `研究任务  ${task.id}    触发报告  ${origin.reportId}`,
    `选题依据  ${origin.reason}`,
    `本次判断  ${verdictLabel[tracking.verdict]}    继续跟踪  ${watchLabel[tracking.watch]}`,
  ];
  if (origin.reportAsOf && origin.reportAsOf !== origin.asOf) lines.push('报告时间  ' + origin.reportAsOf);
  if (task.archiveCorrections?.length) {
    lines.push('', '按原始证据复算 · 仅核对所引收盘数据');
    for (const row of task.archiveCorrections) {
      lines.push(row.locations.join('、') + '  ' + row.text + '  ' + row.evidenceIds.map(cite).join(' '));
    }
  }
  if (task.archiveWarnings?.length) lines.push('', '按现行规则复查 · 保留原文', ...task.archiveWarnings);
  if (origin.previousTaskId) {
    lines.push('', `上一份研究  ${origin.previousTaskId}`, origin.previousHeadline ?? '', origin.previousCheck ?? '');
  }
  if (comparison) {
    const { condition, observedId, deltaId } = comparison;
    lines.push(`核查结果  ${conditionResults[comparison.result]}    ${conditionPeriod(condition, origin.topic, task)}${directions[condition.direction]} ${cite(condition.evidenceId)}`);
    const comparisonNote = macroComparisonNote(task);
    if (comparisonNote) lines.push(comparisonNote);
    if (observedId) lines.push(`实际观测  ${cite(observedId)}    变化量  ${deltaId ? cite(deltaId) : '—'}`);
    if (comparison.revisedInReportId) lines.push('基准修订报告  ' + comparison.revisedInReportId);
    if (comparison.fromSeries) lines.push('目标日收盘价来自后续报告的历史日线，可能经过修订。');
    if (comparison.observedInReportId) lines.push('首次可比观测报告  ' + comparison.observedInReportId);
  }
  for (const [title, claims] of [
    ['关键依据', reading.summary], ['风险与反例', reading.risks],
    ['下一步核查', reading.nextChecks], ['待验证判断', reading.pendingJudgments],
  ] as const) {
    if (!claims?.length) continue;
    lines.push('', title);
    for (const row of claims) {
      lines.push(row.text + '  ' + row.evidenceIds.map(cite).join(' '));
      const check = citedRetest(task, row);
      if (check && check.observedEvidenceId) {
        lines.push(`  同口径复测  ${check.title}  ${retestQuestion(check)}`,
          `  登记  ${check.eventDate}  ${check.value} ${check.unit}  任务 ${check.sourceTaskId}  证据 ${check.sourceEvidenceId}`,
          `  本次  ${check.observedDate}  ${check.observedValue} ${check.unit}  ${cite(check.observedEvidenceId)}`);
      }
    }
  }
  if (tracking.condition) {
    lines.push(`观察条件  ${conditionPeriod(tracking.condition, origin.topic, task, true)}${directions[tracking.condition.direction]} ${cite(tracking.condition.evidenceId)}`);
  }
  const revision = macroRevision(task);
  if (revision) {
    lines.push('', '宏观前值修订', '旧版报告  ' + revision.previousReportId);
    for (const { title, row, vintage } of revision.points) {
      lines.push(`${title}  统计期 ${row.eventDate}  查询版本 ${vintage}  ${cite(row.id)}`);
    }
    for (const { title, row } of revision.changes) lines.push(title + '  ' + cite(row.id));
    lines.push(revision.samePeriod ? '仅同一统计期的读数更新。' : '跨报告净变化等于前值修订加上同版相邻观测变化。');
  }
  const pair = quotePair(task);
  if (pair) {
    lines.push('', pair.title, `前次快照  ${pair.earlier.observedAt}  ${cite(pair.earlier.id)}`,
      `本次快照  ${pair.current.observedAt}  ${cite(pair.current.id)}`, `差额  ${cite(pair.delta.id)}`);
  }
  for (const row of returnComparisons(task)) {
    lines.push('', `${comparisonLabel(row)}  ${row.start} 至 ${row.end}  ${cite(row.id)}`,
      `区间    ${row.subject}    ${row.benchmark}    收益差（百分点）`);
    for (const [i, [own, peer, spread]] of [row.day, row.interval].entries()) {
      lines.push(`${i ? `近${row.sessions}期` : '单日'}    ${signedReturn(own)}%    ${signedReturn(peer)}%    ${signedReturn(spread)}`);
    }
  }
  if (task.crossChecks?.length) {
    lines.push('', '方向分歧 · 程序复核');
    for (const pair of task.crossChecks) lines.push(pair.detail + '  ' + pair.evidenceIds.map(cite).join(' '));
  }
  if (task.metricChecks?.length) {
    lines.push('', '指标复测', '按原参数比较两次指标各自相对于固定基准的方向。');
    for (const check of task.metricChecks) {
      const original = check.sourceTaskId === task.id ? cite(check.sourceEvidenceId) : check.sourceEvidenceId;
      lines.push(`${check.title}  ${metricState[check.status]}  ${metricBasis(check)}`,
        `登记任务  ${check.sourceTaskId}    依据  ${original}`,
        `原始观测  ${check.eventDate}  ${check.value} ${check.unit}    核查方向是否${check.test === 'repeat' ? '延续' : '改变'}`);
      if (check.observedEvidenceId) lines.push(`本次观测  ${check.observedDate}  ${check.observedValue} ${check.unit}  ${cite(check.observedEvidenceId)}`);
    }
  }
  if (task.eventWindows?.length) {
    lines.push('', '公告后复盘', '从材料可用后的首个完整交易日收盘起算。事件可能重叠，不能据此推断因果。');
    for (const event of task.eventWindows) {
      lines.push(`${event.title}  可用时间  ${event.availableAt}`,
        `登记任务  ${event.sourceTaskId}    依据  ${event.sourceTaskId === task.id ? cite(event.sourceEvidenceId) : event.sourceEvidenceId}`,
        `${event.sessions} 期  ${event.entryDate} 至 ${event.endDate}  ${eventState[event.status]}`);
      if (event.returnEvidenceId) lines.push('收盘收益  ' + cite(event.returnEvidenceId));
      if (event.relativeEvidenceId) lines.push('同期收益差  ' + cite(event.relativeEvidenceId));
    }
  }
  if (task.limitations.length) lines.push('', '研究局限', ...task.limitations);
  lines.push('', '引用证据与计算输入');
  // Set iteration includes added input IDs. A shared input is exported only once.
  for (const id of cited) {
    for (const input of evidence.get(id)?.row.calculation?.inputEvidenceIds ?? []) cited.add(input);
  }
  for (const [id, { row, ref }] of evidence) {
    if (!cited.has(id)) continue;
    const { calculation, filing, material } = row;
    const value = row.value == null ? '' : `  ${row.value} ${row.unit ?? ''}`;
    lines.push('', `${ref}  ${row.title}${value}`, `来源  ${row.source}    证据编号  ${id}`);
    if (row.eventDate) lines.push('观测期  ' + row.eventDate);
    if (row.publishedAt) lines.push('发布  ' + row.publishedAt);
    if (row.observedAt) lines.push('采集  ' + row.observedAt);
    if (filing || material?.accession) {
      lines.push(`披露  ${filing?.form ?? material?.form}  ${filing?.accession ?? material?.accession}`);
    }
    for (const excerpt of material?.excerpts ?? []) {
      if (excerpt.archive) lines.push(`新闻档案  ${excerpt.archive.id}    版本  ${excerpt.archive.version}`);
    }
    if (calculation) {
      lines.push('公式  ' + calculation.formula, '输入  ' + calculation.inputEvidenceIds.map(cite).join(' '));
      if (row.detail) lines.push(row.detail);
      const window = calculation.window;
      if (window) lines.push(`区间  ${window.startDate} 至 ${window.endDate}    样本  ${window.sampleCount}`, window.alignment);
      if (window?.pairedReturns?.length) {
        lines.push('交易日  标的收益率（小数）  对照收益率（小数）');
        for (const pair of window.pairedReturns) lines.push(`${pair.sessionDate}  ${pair.leftReturn}  ${pair.rightReturn}`);
      }
    }
  }
  lines.push('', '取证与复核');
  if (origin.recovery) {
    const queries = [origin.recovery, ...(origin.recovery.additionalQueries ?? [])];
    lines.push(`上次缺少对照的任务  ${origin.recovery.taskId}`);
    for (const query of queries) {
      const used = query.evidenceIds.filter(id => cited.has(id)).map(cite);
      lines.push(`补证  ${toolName(query.tool)}  ${used.join(' ') || '未直接引用'}`);
    }
  }
  for (const step of task.steps) {
    const used = step.evidenceIds.filter(id => cited.has(id)).map(cite);
    lines.push(`第 ${step.round} 轮  ${toolName(step.tool)}  ${toolStatus(step)}  ${used.join(' ')}`.trimEnd());
  }
  for (const check of task.reviews) {
    lines.push(`第 ${check.round} 轮  ${check.detail}`);
    for (const row of check.directionChecks ?? []) {
      const item = evidence.get(row.evidenceId);
      if (item) lines.push(`方向核对  ${item.ref}  ${item.row.title}  ${directions[row.direction]} ${row.referenceValue}`);
    }
  }
  lines.push('', '模型调用回执', '配置模型  ' + (task.model ?? '未报告'));
  if (task.reviewModel) lines.push('指定复核模型  ' + task.reviewModel);
  for (const row of task.modelCalls ?? []) {
    lines.push(`尝试 ${row.attempt}  第 ${row.round} 轮  ${row.phase === 'challenge' ? '反证复核' : '分析'}  ${callLabel[row.outcome]}  ${row.durationMs} ms`,
      `请求模型  ${row.requestedModel ?? '未记录'}    返回模型  ${row.reportedModel ?? '未报告'}    输入 Token  ${row.inputTokens ?? '未报告'}    输出 Token  ${row.outputTokens ?? '未报告'}`);
  }
  return lines.map(line => line.replace(/[\r\n\u202a-\u202e\u2066-\u2069]/gu, ' ')
    .replace(/(?:https?|file):\/\/[^\s]+/giu, '[链接已省略]'));
}

export function exportTask(task: AgentTaskResult) {
  const lines = agentRecord(task);
  if (lines) downloadText('research-' + task.id, lines);
}
