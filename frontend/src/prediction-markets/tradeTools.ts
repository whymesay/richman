import { activityPath } from './contract';
import type { MarketFlow, TradeActivity } from './contract';

const money = new Intl.NumberFormat('zh-CN', { style: 'currency', currency: 'USD', currencyDisplay: 'narrowSymbol', maximumFractionDigits: 2 });
export const number = new Intl.NumberFormat('zh-CN', { maximumFractionDigits: 2 });
export const amount = (value?: number | null) => value == null ? '—' : money.format(value);
export const sign = (value: number) => value > 0 ? 'up' : value < 0 ? 'down' : undefined;
export const netLabel = (value: number) => (value > 0 ? '+' : '') + amount(value);
export const shortWallet = (wallet: string) => wallet.slice(0, 8) + '…' + wallet.slice(-6);
export const performancePath = (wallet: string) =>
  activityPath + '?' + new URLSearchParams({ tab: 'wallets', profile: wallet });
export const walletPath = (wallet: string, tab = 'trades') =>
  activityPath + '?' + new URLSearchParams({ tab, wallet, minimum: '0', minutes: '1440' });

export function appendTrades(sample: TradeActivity, page: TradeActivity): TradeActivity {
  if (sample.asOf !== page.asOf || sample.nextCursor === page.nextCursor) throw new Error('invalid_trade_cursor');
  const ids = new Set(sample.trades.map(t => t.id));
  const trades = sample.trades.slice();
  const flows = new Map(sample.flows.map(flow => [flow.conditionId + flow.outcomeIndex, { ...flow }]));
  for (const trade of page.trades) {
    if (ids.has(trade.id)) continue;
    ids.add(trade.id);
    trades.push(trade);
    const { conditionId, question, outcomeIndex, outcome } = trade;
    const key = conditionId + outcomeIndex;
    const flow: MarketFlow = flows.get(key) ?? { conditionId, question, outcomeIndex, outcome,
      buyAmount: 0, sellAmount: 0, netBuy: 0, count: 0 };
    const field = trade.side === 'BUY' ? 'buyAmount' : 'sellAmount';
    flow[field] = Math.round((flow[field] + trade.amount) * 1e6) / 1e6;
    flow.netBuy = Math.round((flow.buyAmount - flow.sellAmount) * 1e6) / 1e6;
    flow.count++;
    flows.set(key, flow);
  }
  return { ...page, trades, flows: [...flows.values()].sort((a, b) => Math.abs(b.netBuy) - Math.abs(a.netBuy)) };
}
