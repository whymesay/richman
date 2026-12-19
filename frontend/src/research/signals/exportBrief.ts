import { cashLines } from '../claude/cashLines';
import { radarLink } from './api';
import { safeSourceUrl } from '../../shared/display';
import { amount, period, triggers } from '../claude/factFormat';
import { usd } from '../claude/usd';
import { agentLines, boundsLine, labels, shapeLines } from '../claude/exportReading';
import { comparisonRows } from './PositionReview';
import type { Dashboard, RadarEvent } from './contract';

const names = { risk: '风险提示', mixed: '双向观察', opportunity: '机会线索' };
const outcome = { support: '符合假设', challenge: '出现反证', mixed: '未确认' };
const clean = (s: string) => s.replace(/[\u0000-\u001f\u007f\u202a-\u202e\u2066-\u2069]/g, ' ').trim();

export function publicBrief(data: Dashboard, events: RadarEvent[], scope: string) {
  const usage = data.usage;
  const lines = [
    'Richman · ' + (data.demo ? '模拟预警' : '公开预警') + ' · ' + scope,
    '截至 ' + data.now + ' · UTC · 本页 ' + events.length + ' 条' + (data.nextBefore ? '，还有更早记录' : ''),
    '仅含本页公开研究记录。不同事件可能引用同一证据。未分析预期收益，不构成交易建议。',
  ];
  if (usage) {
    lines.push('累计账本按每次估算向上取整至百万分之一美元。单份研报列出原始回执，已包含在累计金额中，实际费用以网关账单为准。');
    lines.push('今日自动模型 ' + usage.calls + (data.policy.dailyCalls == null ? ' 次（不限）' : '/' + data.policy.dailyCalls + ' 次') + '，自动采集 ' +
      usage.requests + '/' + data.policy.dailyRequests + ' 次。自动模型账本估算 $' + usage.estimatedUsd.toFixed(6) +
      (usage.unpriced ? '，另有 ' + usage.unpriced + ' 次费用未知' : '') + '。复用不重复计费。');
  }
  for (const [index, event] of events.entries()) {
    const { lead, result } = event;
    lines.push('', (index + 1) + '. ' + names[lead.direction] + ' · ' + lead.title,
      '标的  ' + lead.symbols.join(' / ') + '　' + (event.closedAt || Date.parse(event.validUntil) <= Date.parse(data.now) ? '原预警已结束' : '跟踪中'),
      '记录  ' + event.id, '观测  ' + lead.observedAt + '　发现  ' + event.openedAt,
      '依据  ' + lead.observation, '传导  ' + lead.chain.join(' → '), '研究条件  ' + lead.opportunity,
      '其他解释  ' + lead.alternative, '失效条件  ' + lead.invalidation, '复核窗口  ' + lead.horizon);
    for (const link of lead.weeklyReports ?? []) {
      lines.push('本周原研判  ' + link.topic + '  ' + link.report + '  ' + link.verdict);
    }
    const review = event.assessment;
    if (review) {
      lines.push('后续核查与模型判断  支持 ' + review.supporting + ' · 反证 ' + review.challenging + ' · 待定 ' + review.undecided,
        review.headline + '  ' + review.updatedAt + '  ' + review.evidence, '优先核对  ' + review.nextCheck);
    }
    const mission = data.missions?.find(m => m.eventId === event.id && m.reportId === result?.id);
    const last = data.missions?.find(m => m.eventId === event.id);
    if (last?.state === 'failed' && (!result || Date.parse(last.startedAt) > Date.parse(result.createdAt))) {
      lines.push('最近一次研判未形成报告　' + last.startedAt + ' · CLI 估算 ' + usd(last.estimatedUsd));
    }
    for (const { ref, baseline, current } of mission?.companions ?? []) {
      lines.push('同期对照 · 非独立证据  ' + ref + '  ' + baseline.label + '  ' + baseline.basis +
        '  ' + period(baseline) + '  ' + amount(baseline) + '  ' + (safeSourceUrl(baseline.url) ?? baseline.source) +
        (current ? ' → ' + period(current) + '  ' + amount(current) + '  ' + (safeSourceUrl(current.url) ?? current.source)
          : ' · 尚无匹配的新观测'));
    }
    if (mission?.watchRange?.registeredAt && mission.watch) lines.push(boundsLine(mission.watchRange, mission.watch.unit));
    if (lead.policyFunding) {
      lines.push('议息前后 · 声明发布 ' + lead.policyFunding.publishedAt);
      for (const q of lead.policyFunding.quotes) {
        lines.push(q.day + ' · 两年期美债 ' + q.twoYearPct + '% · SOFR ' + q.sofr + '% · IORB ' + q.iorb +
          '% · 利差 ' + ((q.sofr - q.iorb) * 100).toFixed(2) + ' bp');
      }
    }
    if (event.treasuryPlan) {
      const p = event.treasuryPlan;
      lines.push('国债需求条件 · ' + p.reportId + ' · 登记于 ' + p.registeredAt,
        '截至 ' + p.first.slice(0, 7) + ' 连续三个月境外中长期国债净买入（百万美元）' + p.monthly.join(' / '),
        p.nextMonth.slice(0, 7) + ' 单月净买入是否为正？',
        '截至 ' + p.quarterEnd + ' 境外季度净买入是否为正，且 ETF 国债净取得季调年率是否不低于 ' + p.etfAnnualRate + ' 十亿美元？');
    }
    if (event.etfDebt) {
      const m = event.etfDebt;
      lines.push('ETF 债务证券净取得 · 季调年率环比差额（十亿美元）' + m.previous + ' 至 ' + m.current,
        '合计 ' + m.debtChange + '，美国国债 ' + m.treasuryChange + '，剔除国债后 ' + m.exTreasuryChange,
        '市政债 ' + m.municipalChange + '，公司债和外国债 ' + m.corporateForeignChange + '。分项已含在合计中。');
    }
    if (event.policyReversal) {
      const w = event.policyReversal;
      lines.push('议息原窗口后 · 十年期名义收益率 · ' + w.baseDate + ' 基准 ' + w.basePct +
        '% · ' + w.endDate + ' 期末 ' + w.endPct + '%');
      if (w.revised) lines.push('原窗口数据已修订，暂停计算差额。');
      for (const p of w.points) lines.push(p.day + ' · 名义 ' + p.nominalPct + '% · 实际 ' +
        p.realPct + '% · 名义相对基准 ' + p.gapBp + ' bp · ' + (p.beforeDiscovery ? '截至发现日' : '发现后'));
    }
    if (lead.linkedResearch) {
      lines.push('关联研报  半导体 ' + lead.linkedResearch.marketReport + ' · 准备金 ' + lead.linkedResearch.reserveReport,
        '同一组数据跨报告复用，不代表多项独立证据。');
    }
    if (event.chipRates) {
      const r = event.chipRates;
      lines.push('本机同期核查 · 十年期实际收益率 · ' + r.capturedAt,
        r.week.day + '  ' + r.week.real + '% · ' + r.previous.day + '  ' + r.previous.real + '% · ' +
        r.end.day + '  ' + r.end.real + '% · 单日 ' + r.dayBp + ' bp · 五日 ' + r.weekBp + ' bp');
    }
    if (event.reserveFunding) {
      const { start, end, capturedAt } = event.reserveFunding;
      lines.push('本机同期核查 · 周三融资与准备金余额利率 · ' + capturedAt);
      for (const r of [start, end]) lines.push(r.day + ' · SOFR ' + r.sofr + '% · IORB ' + r.iorb + '% · 利差 ' + r.spreadBp + ' bp');
    }
    if (event.positionContext) {
      const c = event.positionContext;
      lines.push('持仓观测至 ' + c.second.end + ' · 常规发布计划 ' + c.scheduledAt + ' · 行情采集 ' + c.fetchedAt,
        '下列科技指数仅作同期背景，不能代表标普现货或预警后表现。');
      for (const w of [c.first, c.second]) lines.push(w.start + ' 至 ' + w.end + ' · ' + w.sessions +
        ' 个交易日 · 费城半导体 ' + w.soxPct + '% · 纳斯达克 100 ' + w.ndxPct + '%');
    }
    if (event.collectionPlan) {
      const p = event.collectionPlan;
      lines.push('回款验证 · ' + p.reportId + ' · ' + p.registeredAt,
        '下季营收不低于 ' + p.sales + ' 美元，应收余额低于 ' + p.receivables + ' 美元，应收调整转正且剔除其他非流动负债调整后经营现金流覆盖利润。',
        '另比较扣除固定资产购置支出的现金余量 · 基准 ' + p.cashAfterSpend + ' 美元。');
    }
    if (event.micronTiming) {
      const t = event.micronTiming;
      lines.push('美光同一公告 · ' + t.base + ' 至 ' + t.end + ' · 本机核验 ' + t.capturedAt,
        '应收环比 ' + t.receivablesGrowthPct + '% · 单季收入环比 ' + t.salesGrowthPct + '% · 差 ' + t.spreadPp + ' 个百分点',
        '净利率 ' + t.priorMarginPct + '% → ' + t.marginPct + '% · 经营现金流率减净利率 ' +
        t.priorGapPp + ' → ' + t.gapPp + ' 个百分点。余额变化不足以确认收款速度。');
      if (t.cash) {
        lines.push('现金流量表核验 ' + t.cash.checkedAt + ' · 应收余额环比变动 ' + t.cash.balanceChange + ' 美元',
          ...cashLines(...t.cash.columns));
      }
      const origin = safeSourceUrl(t.url);
      if (origin && !data.demo) lines.push('本季公告  ' + origin);
    }
    if (event.earlyDemand) {
      const { through, fetchedAt, first, latest, rows, referenceChanged } = event.earlyDemand;
      lines.push('PJM 预警后首三小时 · 截至 ' + through + ' · 首次采集 ' + fetchedAt,
        '实测 ' + first.actualMWh + ' MWh · 前 ' + first.weeks + ' 周同期中位数 ' + first.usualMWh +
        ' MWh · 变化 ' + first.changePct + '% · 门槛 ' + first.thresholdPct + '% · 属于后续六小时的前半段');
      for (const [i, h] of rows.entries()) lines.push(h.hour + (i < 3 ? ' 计入' : ' 窗外') + ' · 首次 ' +
        h.firstMWh + (h.repeated ? '（同前时）' : '') + ' · 当前 ' + (h.latestMWh ?? '缺') + ' MWh');
      lines.push((referenceChanged ? '历史对照变化或缺失 · ' : '') +
        (latest ? '按当前缓存重算 ' + latest.changePct + '% · 门槛 ' + latest.thresholdPct + '%' : '当前无法重算'));
    }
    if (mission?.gridSlots?.length) {
      lines.push('PJM 当前缓存 · MWh · 导出时的小时覆盖，原始报告保持不变');
      for (const h of mission.gridSlots) lines.push(h.hour + ' · 实测 ' + (h.demand ?? '缺') +
        ' · 日前预测 ' + (h.forecast ?? '缺') + ' · Dominion ' + (h.dominion ?? '缺'));
    }
    if (mission?.watch) {
      if (mission.trigger) lines.push('关注方向  ' + triggers[mission.trigger] + ' · 指标变化触发复核');
      if (mission.nextCheck) lines.push('下一次可查时间  ' + mission.nextCheck);
      lines.push('跟踪基准  ' + mission.watch.date + '  ' + mission.watch.label + '  ' + mission.watch.value + ' ' + mission.watch.unit);
      for (const step of mission.changes ?? []) {
        lines.push('核对  ' + step.detectedAt + '  ' + step.fact.date + '  ' + step.fact.value + ' ' + step.fact.unit +
          '  ' + (step.direction === 'unchanged' ? '回到基准' : step.matched ? '符合方向' : '方向相反'));
      }
    }
    const url = safeSourceUrl(lead.sourceUrl);
    if (url && !data.demo) lines.push('来源  ' + lead.sourceName + '  ' + url);
    if (result && lead.packet) {
      const mode = result.cached ? '复用' : mission?.mode === 'manual' ? '手动启动' : '自动研判';
      lines.push('Claude Code · ' + mode + ' · 实际模型 ' + result.model,
        '研报  ' + result.id + '　生成  ' + result.createdAt,
        '生成时 CLI 估算（原始回执）  ' + (result.estimatedUsd == null ? '未返回' : '$' + result.estimatedUsd) + ' · 输入 ' + (result.inputTokens ?? '未知') +
        ' · 输出 ' + (result.outputTokens ?? '未知') + ' Token' + (result.cached ? ' · 本次复用未重新调用' : ''));
      if (mission?.studyCost) {
        const cost = mission.studyCost;
        lines.push('该预警所有会话累计（含失败）  ' + cost.calls + ' 次 · 已归档 ' + cost.published +
          ' 份 · ' + usd(cost.estimatedUsd) + (cost.unpriced ? ' · 另有 ' + cost.unpriced + ' 次费用未知' : ''));
      }
      const used = new Set<string>();
      for (const section of Object.keys(labels) as (keyof typeof labels)[]) {
        const claim = result.reading[section];
        lines.push(labels[section] + '  ' + claim.text + '（' + claim.refs.join('、') + '）');
        for (const ref of claim.refs) used.add(ref);
      }
      if (result.agent) {
        lines.push(...agentLines(result.agent));
        for (const ref of result.agent.comparison.refs) used.add(ref);
      }
      lead.packet.facts.forEach((fact, i) => {
        const ref = 'E' + (i + 1);
        if (used.has(ref)) lines.push(ref + '  ' + fact.label + '  ' + fact.value + ' ' + fact.unit + '  ' +
          [fact.start, fact.date].filter(Boolean).join(' 至 ') + '  ' + fact.basis + '  ' + (safeSourceUrl(fact.url) ?? fact.source));
      });
    }
    if (event.sensitivity) {
      const s = event.sensitivity;
      if (s.shape) lines.push(...shapeLines(s.shape));
      lines.push('排除单个对照周 · ' + s.retained + ' / 4 次保留原预警条件 · 样本重叠，不能解释为概率');
      for (const c of s.cases) {
        lines.push('排除截至 ' + c.omittedThrough + ' 的一周 · ' + c.windows.map(w => w.hours + ' 小时 '
          + w.changePct + '% / 门槛 ' + w.thresholdPct + '% · 同向 ' + w.aligned + ' 小时').join(' · '));
      }
    }
    if (event.supplyContext) {
      const load = event.supplyContext;
      lines.push('对照窗口 · PJM 六小时实测截至 ' + load.through,
        '实测 ' + load.energyMwh + ' MWh · 历史同期中位数 ' + load.medianMwh + ' MWh · 偏离 ' + load.deviationPct
        + '% · 气温绝对偏离变化中位数 ' + load.weatherDelta + ' ℃。',
        '计划容量不能直接与电量相加或作为企业订单。' + radarLink(load.eventId));
    }
    if (event.strengthPlan) {
      const s = event.strengthPlan;
      lines.push('本机条件 · 登记于 ' + s.registeredAt + ' · 原报告 ' + s.reportId,
        '原始基准 ' + s.baseline.day + ' · 实际收益率 ' + s.real + '% · 费城半导体 ' + s.baseline.sox + ' · 纳斯达克 100 ' + s.baseline.ndx,
        s.due + ' 预检实际收益率上升时，费城半导体是否上涨且跑赢。下跌且落后时提示风险。' + s.final + ' 单独复核。');
    }
    if (event.flowSplit) {
      lines.push('美国财政部 TIC · 境外长期证券净交易（百万美元）· 预警前入库 ' + event.flowSplit.retrievedAt,
        '资产顺序为合计、中长期国债、机构债、公司及其他债券、股票。其余境外投资者等于合计减官方机构。');
      for (const m of event.flowSplit.months) {
        lines.push(m.month.slice(0, 7) + ' · 全部 ' + m.total.join(' / ') + ' · 官方机构 ' + m.official.join(' / ')
          + ' · 其余 ' + m.total.map((x, i) => x - m.official[i]).join(' / '));
      }
    }
    if (event.rotationBasis) {
      lines.push('股债预警前已知的十年期利率 · 美国财政部 · 最后入库 ' + event.rotationBasis.retrievedAt);
      for (const r of event.rotationBasis.rows) {
        lines.push(r.sessionDate + ' · 名义 ' + r.nominalPct.toFixed(2) + '% · 实际 ' + r.realPct.toFixed(2)
          + '% · 通胀补偿 ' + r.compensationPct.toFixed(2) + '%');
      }
    }
    if (event.powerBaseline) {
      lines.push('用电预警的财报基准 · 最后入库 ' + event.powerBaseline.lastRetrievedAt + ' · 仅供经营背景核查');
      for (const row of event.powerBaseline.rows) {
        const metric = row.spendGrowth != null ? '购置支出同比 ' + row.spendGrowth : '收入同比 ' + row.revenueGrowth;
        lines.push(row.symbol + ' · 截至 ' + row.end + ' · ' + row.filed + ' 披露 · ' + metric
          + '% · 经营现金流与净利润之比 ' + row.cashToProfit.toFixed(2) + ' 倍 · ' + (safeSourceUrl(row.url) ?? ''));
      }
    }
    if (event.positionReview) {
      lines.push('CFTC 多空持仓变化（张） · ' + event.positionReview.contractCode + ' · ' + event.positionReview.capturedAt);
      for (const r of comparisonRows(event.positionReview)) {
        lines.push(r.span + ' · ' + r.name + '　多头 ' + r.long + '　空头 ' + r.short + '　净仓 ' + r.net + ' · ' + r.description);
      }
    }
    for (const check of event.checks) {
      if (check.pairedLoad) {
        const { current, weeks, hours } = check.pairedLoad;
        lines.push('EIA · ' + hours + ' 小时配对电量（MWh） · 分区差额按同组周均值计算');
        for (const r of [current, ...weeks]) {
          lines.push(r.through + ' · Dominion ' + r.domMWh + ' · 其余 PJM ' + r.restMWh + ' · 合计 ' + (r.domMWh + r.restMWh));
        }
      }
      lines.push('后续复核 · ' + outcome[check.outcome] + ' · ' + check.recordedAt + '  ' + check.title, check.text);
      if (check.reportPair) lines.push('原机会研报 ' + check.reportPair.original + ' · 关联研报 ' + check.reportPair.review);
      const url = safeSourceUrl(check.sourceUrl);
      if (url && !data.demo) lines.push('复核来源  ' + url);
    }
  }
  return lines.map(clean).join('\r\n');
}

export function exportBrief(data: Dashboard, events: RadarEvent[], scope: string) {
  const report = publicBrief(data, events, scope);
  const url = URL.createObjectURL(new Blob(['\ufeff', report], { type: 'text/plain;charset=utf-8' }));
  const link = document.createElement('a');
  link.href = url;
  link.download = 'richman-radar-' + (data.demo ? 'demo-' : '') + data.now.slice(0, 10) + '.txt';
  link.click();
  window.setTimeout(() => URL.revokeObjectURL(url), 1000);
}
