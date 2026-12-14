import type { SourceMeta } from '../stocks/contract';

export const fredProvider = 'FRED / ALFRED';
export const gdeltMacroProvider = 'GDELT Cloud（宏观）';
export const macroSeries: Record<string, string> = {
  CPIAUCSL: '美国 CPI（季调）',
  UNRATE: '美国失业率',
  DGS10: '美国 10 年期国债收益率',
  DTWEXBGS: '广义美元指数',
  DGS2: '美国 2 年期国债收益率',
  T10Y2Y: '美国 10 年期与 2 年期国债利差',
};

export const macroStatusLabel: Record<SourceMeta['status'], string> = {
  fresh: '可用',
  stale: '沿用归档',
  empty: '暂无数据',
  unavailable: '暂不可用',
};

export function macroUnit(unit?: string) {
  if (unit === 'Percent') return ' %';
  if (unit === 'Percentage Points') return ' 个百分点';
  return '';
}

export function hasMacroProvider(configured: string[]) {
  return configured.includes(fredProvider) || configured.includes(gdeltMacroProvider);
}

export function getMacroSource(statuses: SourceMeta[], id: string) {
  const matching = statuses.filter((item) => item.source === `fred:${id}` || item.source === `gdelt_cloud:macro:${id}`);
  return matching.find(({ status }) => status === 'fresh') ?? matching.find(({ status }) => status === 'stale')
    ?? matching.find(({ status }) => status === 'empty') ?? matching[0];
}

export function describeMacroSource({ source, status }: SourceMeta) {
  const [vendor, category, series] = source.split(':');
  if (vendor !== 'fred' && (vendor !== 'gdelt_cloud' || category !== 'macro')) return;
  const name = vendor === 'fred' ? 'FRED' : 'GDELT Cloud';
  const id = vendor === 'fred' ? category : series;
  if (id === 'config' && status === 'unavailable') return { name: `${name} API Key`, status: '未配置或无效' };
  const label = id === 'release-dates' ? '发布日历' : macroSeries[id] ?? id;
  return { name: `${name} · ${label}`, status: macroStatusLabel[status] };
}

export const releaseTitles: Record<string, string> = {
  'Employment Situation': '美国就业报告',
  'Consumer Price Index': '美国消费者价格指数（CPI）',
  'Gross Domestic Product': '美国国内生产总值（GDP）',
  'Personal Income and Outlays': '美国个人收入与支出',
  'Unemployment Insurance Weekly Claims Report': '美国每周失业金申请报告',
};
