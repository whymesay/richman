import type { CashConversion, QuarterSeries } from './contract';

type Row = QuarterSeries['rows'][number];

function matchesBaseline(row: Row, baseline: CashConversion) {
  if (!row.cash || row.url !== baseline.url) return false;
  const { current: a, prior: b } = row.cash;
  return row.current.end === baseline.quarter && row.prior.end === baseline.prior
    && row.current.net === baseline.profit && row.prior.net === baseline.priorProfit
    && a.operatingCash === baseline.operating && a.purchases === baseline.capex
    && a.principal === baseline.principal && a.freeCash === baseline.cash
    && b.operatingCash === baseline.priorOperating && b.purchases === baseline.priorCapex
    && b.principal === baseline.priorPrincipal && b.freeCash === baseline.priorCash;
}

export function nextComparator(series: QuarterSeries, baseline?: CashConversion) {
  const { rows, instrument } = series;
  if (!series.continuous || series.annualConflict || rows.length !== 4
      || series.anchor !== rows[0].period || (baseline && !matchesBaseline(rows[0], baseline))) return null;
  // Fiscal period locators need not coincide with the actual issuer closing dates.
  const dates = [...rows.map(r => r.current.end), rows[0].prior.end].map(d => Date.parse(d));
  if (!dates.slice(1).every((d, i) => {
    const days = (dates[i] - d) / 86400000;
    return days >= 77 && days <= 105;
  })) return null;
  const row = rows[3];
  if (!row.cash || !Number.isSafeInteger(row.current.net) || row.current.net <= 0) return null;
  const { basis, baseUrl, current: cash } = row.cash;
  const nv = instrument === 'XNAS:NVDA';
  const derived = instrument === 'XNAS:AAPL' && !row.period.endsWith('-12-31');
  if (basis !== (nv ? 'nvidia' : derived ? 'difference' : 'direct') || (derived && !baseUrl)) return null;
  const { freeCash, purchases, principal, operatingCash } = cash;
  if ((nv ? !Number.isSafeInteger(principal) : principal !== null)
      || ![freeCash, purchases, operatingCash].every(Number.isSafeInteger)
      || purchases < 0 || (principal ?? 0) < 0 || operatingCash - purchases - (principal ?? 0) !== freeCash) return null;
  return { row, cash, baseUrl };
}

// The reference profit cancels from FCF / profit > FCF₀ / profit₀.
// Count hundredths of dollars until the final strict whole-million boundary.
function firstMillionAbove(cents: bigint) {
  const unit = 100_000_000n;
  const quotient = cents / unit;
  return Number(cents < 0n && cents % unit !== 0n ? quotient : quotient + 1n);
}

export function cashThreshold(reference: NonNullable<ReturnType<typeof nextComparator>>, profitPct: number, spendPct: number) {
  const { row, cash } = reference;
  const free = BigInt(cash.freeCash) * BigInt(100 + profitPct);
  const purchases = BigInt(cash.purchases) * BigInt(100 + spendPct);
  const principal = BigInt(cash.principal ?? 0) * 100n;
  return {
    profit: row.current.net * (100 + profitPct) / 100,
    purchases: Number(purchases) / 100,
    free: firstMillionAbove(free),
    operating: firstMillionAbove(free + purchases + principal),
  };
}
