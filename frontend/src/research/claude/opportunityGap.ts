import type { Confirmation, Opportunity, OpportunityGap, WatchRange } from './contract';

export const gapLabels: Record<OpportunityGap, string> = {
  unsupportedTest: '所选门槛与预期方向或登记区间不匹配，已剔除',
  timing: '观测时段错位',
  conflict: '交叉证据相互矛盾',
  mechanism: '受益环节缺少证据',
  unmeasurable: '缺少可跟踪的验证指标',
  excluded: '机会字段未通过校验，原报告未记录具体原因',
  tradeTerms: '含买卖措辞或收益承诺，已剔除',
  quantified: '含数字、金额符号或链接，已剔除',
  sameExplanation: '假设与替代解释相同，已剔除',
  ideaFormat: '机会字段格式、长度或验证方向不符合要求，已剔除',
};

export function confirmation(rule: Confirmation | null | undefined, expected: Opportunity['expected'],
  range?: WatchRange | null, current?: number) {
  if (!rule) return null;
  const up = expected === 'increase';
  const limit = rule === 'crossZero' ? 0 : up ? range?.high : range?.low;
  if (limit == null) return null;
  const label = rule === 'crossZero' ? (up ? '严格转正' : '严格转负')
    : (up ? '高于登记上限 ' : '低于登记下限 ') + limit.toLocaleString('zh-CN', { maximumFractionDigits: 8 });
  const met = current == null ? null : up ? current > limit : current < limit;
  return { label, met };
}

// Reading aids for conditional language. These never trigger a model call or count as evidence.
const additionalConditions: [RegExp, string][] = [
  [/转为净买入|转正|由负转正/, '转正要求净值严格大于零。负值回升或持平于零都未转正。'],
  [/转为净卖出|转负|由正转负/, '转负要求净值严格小于零。正值回落或持平于零都未转负。'],
  [/信用利差|公司债利差|信用风险溢价/, '公司债信用利差尚无同口径数据，国债收益率无法验证这项条件。'],
  [/发行供给|国债供给|净发行/, '还需核对同期发行量和到期量，资金净流入只能说明需求的一部分。'],
  [/客户付款|回款加快|回款速度|收款加快/, '还需核对收入、账期和应收款调整，余额下降可能来自销售放缓。'],
  [/算力需求|算力利用率|机柜上架/, '还需服务商披露使用率、订单或交付量，区域活动只能提供间接线索。'],
  [/库存去化|去库存/, '还需区分发货、终端销售与库存减值，库存减少未必来自需求改善。'],
];

export function caveats(idea: Opportunity) {
  return additionalConditions.filter(([pattern]) => pattern.test(idea.hypothesis)).map(([, text]) => text);
}
