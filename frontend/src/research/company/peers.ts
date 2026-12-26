import { days, margin, previous, series } from './common';
import type { Company, CompanyQuality, Filing } from './contract';
import { statementCash } from './statementCash';

export type PeerPeriod = Filing['period'] | 'ttm';

function perHundred(amount: number | null, revenue: number) {
  return amount == null || revenue <= 0 ? null : 100 * amount / revenue;
}

function reported(row: Filing, rows: Filing[]) {
  const prior = previous(rows, row);
  const cash = statementCash(row);
  const operating = margin(row, 'operating');
  const before = prior && margin(prior, 'operating');
  return {
    row, prior, revenue: row.revenue, gross: margin(row, 'gross'), net: margin(row, 'net'), operating,
    growth: prior ? (row.revenue / prior.revenue - 1) * 100 : null,
    marginChange: before != null && operating != null ? operating - before : null,
    cfo: perHundred(cash.cash, row.revenue), purchases: perHundred(cash.charge, row.revenue),
    free: cash.amount, freeMargin: perHundred(cash.amount, row.revenue),
    productive: cash.productive, inferred: cash.derived,
  };
}

function trailing(quality: CompanyQuality | null, id: string, demo: boolean) {
  if (!quality?.rollingEvidence || !quality.rolling || !quality.current || !quality.prior ||
      quality.instrumentId !== id || quality.demo !== demo || (quality.current.source === 'demo') !== demo ||
      !['ready', 'partial'].includes(quality.status)) return null;
  const { revenue, cash, capex, operating } = quality.rollingEvidence.current;
  const free = cash != null && capex != null ? cash - capex : null;
  return {
    row: quality.current, prior: quality.prior, revenue, gross: null, net: null,
    operating: perHundred(operating, revenue), growth: quality.rolling.growthPct,
    marginChange: quality.rolling.marginChangePp, cfo: perHundred(cash, revenue),
    purchases: perHundred(capex, revenue), free, freeMargin: perHundred(free, revenue),
    productive: quality.rolling.purchaseBasis === 'productivePurchases', inferred: false,
  };
}

function aligned(first: Filing, second: Filing) {
  return Math.abs(days(first.end, second.end)) <= 31;
}

// Select on dates and coverage only. Do not search backwards through stale
// statements for a period with a more favorable gap.
export function peers(page: Company, period: PeerPeriod) {
  if (!page.peer || page.peer.id === page.instrument.id) return null;
  const rolling = period === 'ttm';
  const company = rolling ? [] : series(page.filings, period);
  const other = rolling ? [] : series(page.peerFilings, period);
  const first = company[0];
  const matches = first ? other.filter(row => aligned(first, row)) : [];
  const a = rolling ? trailing(page.quality, page.instrument.id, page.demo) : first && reported(first, page.filings);
  const b = rolling ? trailing(page.peerQuality, page.peer.id, page.demo) :
    matches.length === 1 && reported(matches[0], page.peerFilings);
  if (!a || !b || !aligned(a.row, b.row) || (a.row.source === 'demo') !== (b.row.source === 'demo')) return null;
  if (!rolling && a.row.start && b.row.start &&
      Math.abs(days(a.row.end, a.row.start) - days(b.row.end, b.row.start)) > 7) return null;
  const revenue = a.row.revenueBasis === b.row.revenueBasis;
  const purchase = a.productive === b.productive;
  const yoy = !!(a.prior && b.prior && aligned(a.prior, b.prior));
  return { a, b, rolling, revenue, purchase, yoy };
}
