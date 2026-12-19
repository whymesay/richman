import { safeSourceUrl } from '../../shared/display';
import { cashLines } from './cashLines';
import { caveats, confirmation, gapLabels } from './opportunityGap';
import { studyTopic } from './topics';
import { downloadCsv } from '../downloadCsv';
import type { WatchRange, LoadShape, AgentTrace, ArchivedReading, Packet } from './contract';

export const labels = { observation: '主要观察', counterpoint: '反向解释', nextCheck: '后续核查' } as const;

export function exportEvidence(packet: Packet, previous = false) {
  downloadCsv('evidence-' + packet.focus + (previous ? '-previous' : ''),
    ['研究对象', '引用', '指标', '数值', '单位', '起始日', '观测日', '披露日', '口径', '来源', '原文'],
    packet.facts.map((f, i) => [
      packet.subject, 'E' + (i + 1), f.label, f.value, f.unit, f.start, f.date, f.filed,
      f.basis, f.source, safeSourceUrl(f.url),
    ]), [0, 1, 5, 6, 7]);
}

export function boundsLine(range: WatchRange, unit: string) {
  return (range.registeredAt ? '后续登记于 ' + range.registeredAt : '研判时留存') + ' · 含基准的 ' +
    range.points.length + ' 期范围 ' + range.low + ' 至 ' + range.high + ' ' + unit +
    ' · ' + range.points.map(p => p.date + ' ' + p.value).join(' / ');
}

export function shapeLines(study: LoadShape) {
  return [
    '用电时段对照  前十八小时较同期 ' + study.earlierPct + '%，末六小时较同期 ' + study.lastPct + '%。',
    '按前段电量和历史四周末段与前段电量比中位数试算 ' + study.referenceMWh + ' MWh，实测相差 ' +
      study.shapePct + '%。未按气温调整，不能归因算力。',
    ...study.windows.map(w => '截至 ' + w.through + '  前十八小时 ' + w.earlierMWh + ' MWh，末六小时 ' + w.lastMWh + ' MWh'),
  ];
}

export function agentLines(agent: AgentTrace) {
  const verdict = { supports: '证据支持', challenges: '出现反证', unresolved: '仍待验证' }[agent.verdict];
  const trigger = { increase: '上升', decrease: '下降', change: '发生变化' }[agent.trigger];
  const lines = [agent.recoveredTopic === 'muCash' ? '现金覆盖对单项调整敏感' : '跨来源核查 · ' + verdict, agent.comparison.text, '引用  ' + agent.comparison.refs.join('、'),
    '下次核对  ' + agent.watchRef + ' · 关注' + trigger, '交互轮次  ' + agent.turns];
  if (agent.crossWatch) lines.push('第二跟踪条件  ' + agent.crossWatch.ref +
    (agent.crossWatch.trigger === 'increase' ? ' 上升' : ' 下降'));
  if (agent.crossUpdate) {
    const { ref, baseline, trigger } = agent.crossUpdate;
    const fact = agent.evidence.find(e => e.ref === ref)?.fact;
    if (fact) lines.push('上轮第二条件触发  ' + fact.label + ' · ' + baseline.date + ' 的 ' + baseline.value +
      ' ' + fact.unit + (trigger === 'increase' ? ' 上升至 ' : ' 下降至 ') + ref);
  }
  if (agent.opportunityGap) lines.push('暂未列为机会  ' + gapLabels[agent.opportunityGap]);
  if (agent.opportunity) {
    const { hypothesis, expected, alternative } = agent.opportunity;
    lines.push('以下机会单独验证，跨来源判断只评价原研究问题。');
    const test = confirmation(agent.opportunity.confirmation, expected, agent.watchRange);
    lines.push(...caveats(agent.opportunity).map(s => '仍需核对  ' + s));
    lines.push('机会假设  ' + hypothesis, '验证条件  ' + agent.watchRef + (expected === 'increase' ? ' 上升' : ' 下降'),
      ...(test ? ['验证门槛  ' + test.label] : []), '其他解释  ' + alternative, '指标方向符合预期不能验证投资收益。');
  }
  if (agent.priorExpectation) lines.push('上轮指标预期  ' + (agent.priorExpectation === 'increase' ? '上升' : '下降'));
  const priorTest = agent.priorExpectation && confirmation(agent.priorConfirmation, agent.priorExpectation, agent.priorRange);
  if (priorTest) lines.push('原验证门槛  ' + priorTest.label);
  for (const r of agent.carried ?? []) {
    if (r.topic !== agent.pendingGrid) lines.push('继续等待  ' + studyTopic(r.topic) + ' · 首次申请 ' + r.requestedAt);
  }
  if (agent.pendingGrid) lines.push('归档时待补齐  ' + studyTopic(agent.pendingGrid));
  if (agent.proposedBy) lines.push('立项来源  ' + agent.proposedBy);
  if (agent.pursueEvent) lines.push('建议另行核查  ' + agent.pursueRef + ' · 关联预警 ' + agent.pursueEvent);
  if (agent.recoveryOf) lines.push('补入持仓同期行情后接续 · 上次网关调用用量为零 · 调用记录 ' + agent.recoveryOf);
  if (agent.previousId) lines.push('前次报告  ' + agent.previousId);
  if (agent.priorSeries?.length) {
    const prior = agent.steps.find(s => s.tool === 'previous')?.refs[0];
    const fact = agent.evidence.find(e => e.ref === prior)?.fact;
    if (fact) {
      if (agent.firstUpdate) lines.push('上轮后首次记录  ' + agent.firstUpdate.date + ' · ' +
        agent.firstUpdate.value + ' ' + fact.unit + (agent.firstUpdate.date === fact.date ? ' · 本期已有修订' : ''));
      lines.push('复核带入的历史观测  ' + fact.label + ' · ' + fact.basis);
      for (const row of [...agent.priorSeries].reverse()) {
        const state = { supports: '证据支持', challenges: '出现反证', unresolved: '仍待验证' }[row.verdict];
        const watched = { increase: '上升', decrease: '下降', change: '发生变化' }[row.trigger];
        lines.push(row.date + '  ' + row.value + ' ' + fact.unit + ' · 当时' + state + ' · 关注' + watched);
      }
    }
  }
  if (agent.watchRange) lines.push(boundsLine(agent.watchRange, agent.evidence.find(r => r.ref === agent.watchRef)?.fact.unit ?? ''));
  if (agent.priorRange) {
    const ref = agent.steps.find(s => s.tool === 'previous')?.refs[0];
    lines.push('上轮基准 · ' + boundsLine(agent.priorRange, agent.evidence.find(r => r.ref === ref)?.fact.unit ?? ''));
  }
  for (const step of agent.steps) {
    lines.push('工具  ' + [step.tool, step.topic, step.outcome, step.refs.join('、')].join(' · '));
    if (step.officialDate) lines.push('财政部数据核对日  ' + step.officialDate + ' · 网页摘要不作引用');
    if (step.cashColumn) lines.push(...cashLines(step.cashColumn));
    if (step.loadShape) lines.push(...shapeLines(step.loadShape));
    if (step.rateHistory) {
      const { asOf, retrievedAt, windows } = step.rateHistory;
      lines.push('实际利率与半导体历史对照  数据截至 ' + asOf + ' · 采集于 ' + retrievedAt,
        '十年期实际利率变动五个交易日，从下一收盘起比较五个交易日。小样本不代表未来概率。');
      for (const { start, signal, changeBp, yields, entry, exit, move } of windows) {
        lines.push(start + ' 至 ' + signal + '  ' + yields.map(v => v === null ? '缺' : v + '%').join(' / ') +
          '  ' + (changeBp === null ? '配对不完整，排除' : changeBp + ' bp'),
          entry.day + ' 至 ' + exit.day + '  SOX ' + entry.sox + ' → ' + exit.sox + '  NDX ' + entry.ndx + ' → ' +
          exit.ndx + (move ? '  相对表现 ' + move.relativePp + ' 个百分点' : ''));
      }
    }
    const series = step.series;
    if (series) lines.push('历史对照  前 ' + series.sample + ' 条观测，中位数 ' + series.priorMedian +
      '，范围 ' + series.priorLow + ' 至 ' + series.priorHigh + '，相邻差额 ' + series.change + ' ' + series.changeUnit);
  }
  for (const { ref, topic, fact } of agent.evidence) {
    lines.push([ref, topic, fact.label, fact.value, fact.unit, [fact.start, fact.date].filter(Boolean).join(' 至 '),
      fact.basis, safeSourceUrl(fact.url) ?? fact.source].join('  '));
  }
  return lines;
}

export function exportReading({ packet, result }: Pick<ArchivedReading, 'packet' | 'result'>, topic: string) {
  const lines = [
    `Richman · ${packet.subject} · ${topic}`, `研判时间  ${result.createdAt}`,
    `Claude Code 返回模型  ${result.model}`, `留档编号  ${result.id}`,
    `CLI 费用估算（美元）  ${result.estimatedUsd ?? '未知'}`,
    `输入 tokens  ${result.inputTokens ?? '未知'}    输出 tokens  ${result.outputTokens ?? '未知'}`,
    '根据历史公开数据生成。请核对原文，不作为交易建议。',
  ];
  for (const section of Object.keys(labels) as (keyof typeof labels)[]) {
    const { text, refs } = result.reading[section];
    lines.push('', labels[section], text, '依据  ' + refs.join('、'));
  }
  if (result.agent) lines.push('', ...agentLines(result.agent));
  lines.push('', '生成时公开证据');
  packet.facts.forEach((fact, i) => {
    const days = [fact.start, fact.date].filter(Boolean).join(' 至 ');
    lines.push('', `E${i + 1}  ${fact.label}  ${fact.value} ${fact.unit}`,
      days + (fact.filed ? '  披露日 ' + fact.filed : ''), fact.basis + ' · ' + fact.source,
      safeSourceUrl(fact.url) ?? '无公开链接');
  });
  const url = URL.createObjectURL(new Blob(['\ufeff', lines.join('\r\n')], { type: 'text/plain;charset=utf-8' }));
  const link = document.createElement('a');
  link.href = url;
  link.download = 'richman-' + packet.focus + '-' + result.id + '.txt';
  link.click();
  window.setTimeout(() => URL.revokeObjectURL(url), 1000);
}
