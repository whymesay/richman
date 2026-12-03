import type { SourceMeta } from '../stocks/contract';

export const fredProvider = 'FRED / ALFRED';
export const macroSeries: Record<string, string> = {
  CPIAUCSL: '美国 CPI（季调）',
  UNRATE: '美国失业率',
  DGS10: '美国 10 年期国债收益率',
  DTWEXBGS: '广义美元指数',
};

export const macroStatusLabel: Record<SourceMeta['status'], string> = {
  fresh: '可用',
  stale: '沿用归档',
  empty: '暂无数据',
  unavailable: '暂不可用',
};

export function getFredStatus(statuses: SourceMeta[], id: string) {
  return statuses.find((item) => item.source === `fred:${id}`)?.status;
}

export function describeFredSource({ source, status }: SourceMeta) {
  if (!source.startsWith('fred:')) return;
  const id = source.slice('fred:'.length);
  if (id === 'config' && status === 'unavailable') return { name: 'FRED API Key', status: '格式无效' };
  const label = id === 'release-dates' ? '发布日历' : macroSeries[id] ?? id;
  return { name: `FRED · ${label}`, status: macroStatusLabel[status] };
}
