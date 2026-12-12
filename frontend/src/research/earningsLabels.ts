import type { EarningsCalendar, EarningsProvider } from './contract';

export const providerLabels: Record<EarningsProvider, string> = {
  issuer: '发行方公告', 'alpha_vantage:earnings': 'Alpha Vantage', 'finnhub:earnings': 'Finnhub', 'massive:benzinga': 'Benzinga',
};
export const calendarStatusLabels: Record<EarningsCalendar['status'], string> = {
  not_configured: '尚未配置', ok: '采集正常', access_denied: '来源访问受限',
  rate_limited: '来源请求受限', unavailable: '来源暂不可用', demo: '样例模式',
};
