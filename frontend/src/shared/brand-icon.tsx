import {
  Bell, Blocks, BookMarked, BriefcaseBusiness, CalendarDays, ChartCandlestick, ChartNoAxesCombined,
  ChartPie, Check, CircleAlert, CircleDollarSign, Clock3, Database, Globe2, HeartPulse, Inbox,
  Info, LayoutDashboard, Menu, Newspaper, Radar, ReceiptText, Search, Settings2, Sparkles, Star, Sunrise, Wallet, X,
} from 'lucide-react';

const icons = {
  wealth: Wallet, cashflow: ReceiptText, watchlist: Star, daily: Sunrise, alerts: Bell, quality: HeartPulse,
  overview: LayoutDashboard, intelligence: Newspaper, radar: Radar, thesis: BookMarked,
  stocks: ChartCandlestick, crypto: CircleDollarSign, polymarket: ChartPie, macro: Globe2,
  derivative: ChartNoAxesCombined, portfolio: BriefcaseBusiness, lab: ChartNoAxesCombined,
  workspace: Sparkles, agents: Blocks, history: Clock3, sources: Database,
  settings: Settings2, search: Search, calendar: CalendarDays, menu: Menu, close: X,
  empty: Inbox, info: Info, alert: CircleAlert, check: Check,
};

export type BrandIconName = keyof typeof icons;

export function BrandIcon({ name, className }: { name: BrandIconName; className?: string }) {
  const Icon = icons[name];
  return <Icon className={className} size={16} strokeWidth={1.8} aria-hidden="true" />;
}
