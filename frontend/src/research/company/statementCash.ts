import type { Filing } from './contract';

// Display a reconciled single-period difference separately from the original
// statement. Never combine a direct line with a calculated one or mix concepts.
export function statementCash(row: Filing) {
  const proof = row.source === 'sec' && row.period === 'quarter' &&
    row.cash == null && row.capex == null && row.productivePurchases == null ? row.secCash : null;
  const productive = proof ? proof.purchaseBasis === 'productivePurchases' :
    row.source === 'sec' && row.capex == null && row.productivePurchases != null;
  const charge = proof ? proof.capex : productive ? row.productivePurchases : row.capex;
  const cash = proof ? proof.cash : row.cash;
  const derived = !!proof || row.source === 'issuer' && !!row.baseUrl;
  const amount = cash != null && charge != null && charge >= 0 ? cash - charge : null;
  return { productive, cash, charge, amount, derived };
}
