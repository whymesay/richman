import { marketDate } from '../../stocks/latestQuote';
import { days, sources } from './common';
import type { Company, Filing } from './contract';
import type { ValuationFields } from './valuation';

export type Origin = { label: string; date: string; url?: string | null };
type Inputs = { fields: ValuationFields; price: Origin | null; eps: Origin | null };

function released(row: Filing) {
  return !row.filedKnown && row.observed ? marketDate(Date.parse(row.observed)) : row.filed;
}

function observations(page: Company) {
  const data = page.valuationInputs;
  const price = data?.price && (data.price.source === 'demo') === page.demo && data.price.date <= page.today &&
    data.price.value >= .000001 && data.price.value <= 1e7 &&
    (page.demo || days(page.today, data.price.date) <= 7) ? data.price : null;
  const cutoff = page.demo && price ? price.date : page.today;
  const rows = page.filings.filter(row => (row.source === 'demo') === page.demo &&
    row.end <= cutoff && released(row) <= cutoff);
  const latest = rows[0];
  const annual = rows.filter(row => row.period === 'annual');
  const last = annual[0];
  // Only examine the latest eligible year. A loss or an omitted value must
  // never make an older profitable year appear to be the current EPS.
  const valid = last?.eps != null && last.eps >= .000001 && last.eps <= 1e6 && days(cutoff, last.end) <= 460;
  const loss = latest?.period === 'quarter' && latest.eps != null && latest.eps <= 0 && last && latest.end >= last.end;
  const trailing = data?.trailingEps;
  const recent = !page.demo && trailing?.source === 'yahoo' && trailing.value >= .000001 && trailing.value <= 1e6 &&
    trailing.date <= cutoff && days(cutoff, trailing.date) <= 7 && (!latest || trailing.date >= released(latest));
  return { annual, valid, loss, price, trailing: recent ? trailing : null };
}

export function annualInputs(page: Company) {
  const { annual, valid } = observations(page);
  return { rows: annual, eligible: valid ? annual[0] : null };
}

export function defaults(page: Company): Inputs {
  const { annual, valid, loss, price, trailing } = observations(page);
  const last = annual[0];
  // A Yahoo refresh can remove the trailing EPS after a loss. Never silently
  // pair its quote with an older fiscal year. The dated year is still optional.
  const fallback = valid && !loss && (page.demo || !price) && !page.valuationInputs?.trailingEps;
  const eps = trailing?.value ?? (fallback ? last.eps : null);
  const compatible = price && (!trailing || Math.abs(days(trailing.date, price.date)) <= 5);
  return {
    fields: { price: compatible ? String(price.value) : '', eps: eps != null ? String(eps) : '',
      years: '3', discount: '10', growth: '5', multiple: '18' },
    price: compatible ? { date: price.date, url: price.url, label: price.source === 'demo' ? '样例收盘' : 'Yahoo Finance 常规时段' } : null,
    eps: trailing ? { label: 'Yahoo Finance 滚动 EPS · 采集日', date: trailing.date, url: trailing.url } :
      fallback ? annualOrigin(last) : null,
  };
}

export function annualOrigin(row: Filing): Origin {
  return { label: sources[row.source] + ' 年度稀释 EPS · 期末', date: row.end, url: row.url };
}
