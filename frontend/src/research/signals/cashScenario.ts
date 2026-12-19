import type { RadarEvent } from './contract';

export interface CashBase {
  end: string;
  operating: number;
  purchases: number;
  principal: number;
  profit: number;
  free: number;
}

export function statements(event: RadarEvent) {
  const bridge = event.lead.appleCash;
  if (bridge) return [bridge.current, bridge.comparator].map(row => ({
    end: row.end, operating: row.operatingCash, purchases: row.capex, principal: 0,
    profit: row.netIncome, free: row.freeCash,
  }));
  const raw = event.cash;
  if (!raw) return null;
  return [
    { end: raw.quarter, operating: raw.operating, purchases: raw.capex, principal: raw.principal ?? 0,
      profit: raw.profit, free: raw.cash },
    { end: raw.prior, operating: raw.priorOperating, purchases: raw.priorCapex, principal: raw.priorPrincipal ?? 0,
      profit: raw.priorProfit, free: raw.priorCash },
  ];
}

export function stress(base: CashBase, operatingDrop: number, extraPurchases: number) {
  const { operating, purchases, principal, profit, free } = base;
  if (![operating, purchases, principal, profit, free, operatingDrop, extraPurchases].every(Number.isFinite) ||
      purchases < 0 || principal < 0 || operatingDrop < 0 || operatingDrop > 100 || extraPurchases < 0 ||
      operating - purchases - principal !== free) return null;
  const expense = purchases * (1 + extraPurchases / 100) + principal;
  const remaining = operating - Math.abs(operating) * operatingDrop / 100 - expense;
  return {
    remaining,
    conversion: profit > 0 ? remaining / profit : null,
    breakEven: operating > 0 && expense <= operating ? (operating - expense) / operating : null,
  };
}
