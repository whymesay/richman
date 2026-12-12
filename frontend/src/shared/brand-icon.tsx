const paths = {
  watchlist: 'm8 1.7 2 4 4.5.7-3.2 3.1.8 4.5L8 11.9 4 14l.8-4.5-3.3-3.1L6 5.7Z',
  daily: 'M2 12h12M4.5 10a3.5 3.5 0 1 1 7 0M8 2v1.5M2 4.5l1.2 1.2M14 4.5l-1.2 1.2M5 14h6',
  alerts: 'M3 11h10l-1-2V7a4 4 0 0 0-8 0v2zM6.5 13a1.6 1.6 0 0 0 3 0M8 2v1',
  quality: 'M1.5 8h3l2-5 3 10 2-5h3',
  overview: 'M2 2h4v4H2zm8 0h4v4h-4zM2 10h4v4H2zm8 0h4v4h-4z',
  intelligence: 'M3 2h8l2 2v10H3zM6 6h4M6 9h4M6 12h2',
  radar: 'M8 14a6 6 0 1 1 6-6M8 11a3 3 0 1 1 3-3M8 8l5-5m-1 8h.01',
  thesis: 'M4 2h8v12l-4-3-4 3zM6 5h4M6 8h3',
  stocks: 'M4 2v3m0 4v5M12 2v5m0 4v3M2.5 5h3v4h-3zm8 2h3v4h-3z',
  crypto: 'm8 1.75 5.5 3.1v6.3L8 14.25l-5.5-3.1v-6.3zM8 5.5 10.5 8 8 10.5 5.5 8z',
  polymarket: 'M2 3h12v8H8l-4 3v-3H2zM5 6h6M5 8.5h4',
  macro: 'M8 14a6 6 0 1 0 0-12 6 6 0 0 0 0 12ZM2 8h12M8 2c4 3 4 9 0 12-4-3-4-9 0-12Z',
  derivative: 'M2 12h12M3 10l3-4 3 2 4-5M10 3h3v3',
  portfolio: 'M2 5h12v8H2zM6 5V3h4v2M2 8h12m-7 0v2h2V8',
  lab: 'M6 2h4M7 2v5l-4 6c-.3.5.1 1 .7 1h8.6c.6 0 1-.5.7-1l-4-6V2M5 11h6',
  workspace: 'M2 3h12v8H7l-3 3v-3H2zM5 6h6M5 8.5h3',
  agents: 'M3 7a5 5 0 0 1 8.1-3.9L13 5m0-3v3h-3M13 9a5 5 0 0 1-8.1 3.9L3 11m0 3v-3h3',
  history: 'M3 6a5.5 5.5 0 1 1 0 4M2 3v3h3m3-.5V8l2 1',
  sources: 'M3 4c0-1.1 2.2-2 5-2s5 .9 5 2-2.2 2-5 2-5-.9-5-2Zm0 0v8c0 1.1 2.2 2 5 2s5-.9 5-2V4M3 8c0 1.1 2.2 2 5 2s5-.9 5-2',
  settings: 'M2 4h7m3 0h2M2 8h2m3 0h7M2 12h8m3 0h1M9 2.5h3v3H9zm-5 4h3v3H4zm6 4h3v3h-3z',
  search: 'M7 2.5a4.5 4.5 0 1 0 0 9 4.5 4.5 0 0 0 0-9Zm3.3 7.8 3.2 3.2',
  calendar: 'M2 4h12v10H2zM5 2v4m6-4v4M2 8h12',
  menu: 'M2.5 4h11m-11 4h11m-11 4h11',
  close: 'm4 4 8 8m0-8-8 8',
  empty: 'M2.5 5h11v7h-11zM6 8.5h4',
  info: 'M8 14a6 6 0 1 0 0-12 6 6 0 0 0 0 12ZM8 7.5v3m0-5h.01',
  alert: 'M8 2 1.8 13h12.4zM8 6.5v2.75m0 1.75h.01',
  check: 'm3.5 8.5 2.8 2.8 6.2-6.6',
} as const;

export type BrandIconName = keyof typeof paths;

export function BrandIcon({ name, className }: { name: BrandIconName; className?: string }) {
  return <svg className={className} width={16} height={16} viewBox="0 0 16 16" fill="none"
    stroke="currentColor" strokeWidth={1.5} strokeLinecap="round" strokeLinejoin="round" aria-hidden="true" focusable="false">
    <path d={paths[name]} />
  </svg>;
}
