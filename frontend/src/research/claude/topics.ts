import type { Focus } from './contract';

export const topics: Record<Focus, string> = {
  weekReview: '收盘周报', nuclearSupply: '美国核电机组计划增容', chipDivergence: '半导体相对走势分歧', positionTurn: '期货净仓反向变化', ticDivergence: '境外美股部门分歧', capitalRotation: '季度股债交易对照', capexCycle: '云厂商投入与供应商回款', funding: '隔夜融资与准备金利差', grid: 'PJM 电力负荷', gridDemand: '实测用电与天气', etf: 'ETF 净发行', reserves: '美联储资产负债与银行准备金', macroBrief: '宏观合读', curve: '美债收益率曲线', realRates: '十年期实际利率分解', policy: '美联储议息窗口', policyPath: '议息前后利率分解', inflation: '通胀与就业', flows: '跨境资金',
  positions: '机构期货持仓', positionRates: '利率与净仓', quality: '盈利质量', cash: '现金流与资本开支',
  balance: '资产负债表', profitBridge: '营业利润分解', perShare: '每股收益分解', workingCapital: '营运资金与流动负债覆盖',
};

export function studyTopic(key: string | null) {
  if (!key) return '跟踪指标';
  if (key === 'pjmShape') return 'PJM · 前十八小时和末六小时用电对照';
  if (key === 'realYieldSox') return '实际利率与半导体历史对照';
  if (key === 'supplyLoad') return 'PJM · 规划公告附近的六小时负荷与气温';
  if (key === 'policyBridge') return '议息前后 · 期限与隔夜融资';
  if (key === 'positionBackdrop') return '股指期货持仓同期 · 科技板块';
  if (key === 'ticResidual') return '境外官方机构与其余投资者 · 月度交易';
  if (key === 'muCash') return '美光 · 经营现金流调整项';
  if (key === 'muQuarter') return '美光 · 同一公告的上季对照';
  if (key === 'rateBridge') return '跨报告证据 · 半导体与银行融资';
  if (key === 'chipTape') return '半导体相对纳斯达克 100';
  if (key === 'chipRates') return '半导体原窗口 · 实际利率变化';
  if (key === 'reserveFunding') return '准备金同期 · 周三融资利差';
  if (key === 'sofrOrigin') return '回购高端利差早期观察';
  if (key === 'sofrBand') return 'SOFR 成交分布与成交量';
  if (key === 'ticSectors') return '境外长期证券 · 官方机构与其余投资者';
  if (key === 'ticPace') return '境外股债交易 · 季度持平门槛';
  if (key === 'collectionStress') return '回款延后 · 假设试算';
  if (key === 'pjmBounds') return 'PJM 预测缺口与同向小时上限';
  if (key === 'pjmPeers') return 'PJM 逐周排除试算';
  if (key === 'computeCash') return '云厂商投入与芯片厂商现金流';
  if (key === 'pjmPersistence') return 'PJM 后续实测偏离';
  if (/^ir\.(MSFT|NVDA|MU)$/.test(key)) return key.slice(3) + ' · 单季财报原文核对';
  if (key === 'etfOfficial') return '美联储 · ETF 季度流量原表';
  if (key === 'tipsOfficial') return '美国财政部 · 十年期实际收益率';
  if (key === 'yieldOfficial') return '美国财政部 · 十年期名义收益率';
  if (key === 'fomcOfficial') return '美联储 · 议息声明原文核对';
  if (key === 'pjmOfficial') return 'EIA · PJM 原时段逐小时核对';
  if (key === 'pjmAfter6') return 'PJM 预警后第 1 至 6 小时';
  if (key === 'pjmAfter24') return 'PJM 预警后第 19 至 24 小时';
  if (key === 'pjmEarly') return 'PJM 后续三小时实测';
  if (key === 'pjmPartial') return 'PJM 原窗口部分小时配对';
  if (key === 'pjmWindow') return 'PJM 原时段预测与分区实测';
  if (key === 'pjmRegion') return 'Dominion 与其余 PJM · 原窗口';
  if (key === 'pjmForecast') return 'PJM 原时段日前预测';
  if (key === 'tff.13874A') return '标普 500 E-mini · 多空持仓';
  if (key === 'tff.043602') return '美国 10 年期国债 · 多空持仓';
  if (key === 'tff.133741') return '比特币 · 多空持仓';
  if (key === 'cloudNotice') return '区域计算服务公告';
  if (/^pjm\.\d{2}$/.test(key)) return 'PJM · 美东 ' + key.slice(-2) + ':00';
  const [symbol, focus] = key.split('.');
  if (focus === 'conversion') return symbol + ' · 现金兑现与资金占用';
  const label = topics[(focus || symbol) as Focus];
  if (!label || typeof label !== 'string') return key;
  return focus ? symbol + ' · ' + label : label;
}

export const directions = [
  ['宏观与政策', ['macroBrief', 'inflation', 'curve', 'realRates', 'policy', 'policyPath']],
  ['资金与持仓', ['reserves', 'etf', 'flows', 'positions', 'positionRates']],
  ['财报分析', ['quality', 'cash', 'balance', 'profitBridge', 'perShare', 'workingCapital']],
] satisfies [string, Focus[]][];
