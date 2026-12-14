import type { FxCurrency } from '../contract';

export type Currency = 'USD' | FxCurrency;
export type BalanceCategory = 'cash' | 'deposit' | 'other' | 'liability';
export type Category = BalanceCategory | 'equity' | 'crypto';
export type Exclusion = 'missing_quote' | 'stale_quote' | 'mixed_sources' | 'unsupported_currency' | 'missing_fx';

export interface WealthLine {
  id: string;
  name: string;
  category: Category;
  currency: string | null;
  amount: number | null;
  value: number | null;
  updatedAt: string | null;
  source: string | null;
  excluded: Exclusion | null;
}

export interface BalanceEdit {
  revision: number;
  name: string;
  category: BalanceCategory;
  currency: Currency;
  amount: number;
}

export interface WealthTotals { assets: number; liabilities: number; netWorth: number }
export interface WealthPoint extends WealthTotals { id: string; recordedAt: string }
export interface WealthValuation {
  demo: boolean;
  currency: Currency;
  revision: number;
  positionRevision: number;
  items: WealthLine[];
  rates: { quote: FxCurrency; rate: number; day: string; source: string }[];
  totals: WealthTotals | null;
}
export interface WealthSnapshot { id: string; recordedAt: string; valuation: WealthValuation }
export interface WealthOverview { current: WealthValuation; version: string; history: WealthPoint[] }

export const currencyNames: Record<Currency, string> = {
  CNY: '人民币', USD: '美元', HKD: '港元', JPY: '日元', EUR: '欧元', GBP: '英镑',
};

export const categories: Record<Category, string> = {
  cash: '活期与现金', deposit: '定期存款', equity: '美股与基金', crypto: '加密货币', other: '其他资产', liability: '负债',
};

export const exclusionReasons: Record<Exclusion, string> = {
  missing_quote: '缺少报价', stale_quote: '行情已过期', mixed_sources: '样例和实际来源不同',
  unsupported_currency: '暂不折算此币种', missing_fx: '缺少有效汇率',
};
