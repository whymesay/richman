import type { Valuation } from './contract';

type Basis = Pick<Valuation, 'price' | 'eps' | 'discount' | 'years'>;
type Scenario = Valuation['cases'][number];
export type Assumptions = Basis & Scenario;
export type ValuationFields = Record<keyof Assumptions, string>;

export const limits = {
  price: [0.000001, 1e7], eps: [0.000001, 1e6], discount: [0, 100],
  years: [1, 10], growth: [-95, 200], multiple: [0.01, 500],
} as const;

function inside(field: keyof Assumptions, n: number) {
  const [min, max] = limits[field];
  return Number.isFinite(n) && n >= min && n <= max && (field !== 'years' || Number.isInteger(n));
}

export function assumptions(fields: ValuationFields): Assumptions | null {
  const result = {} as Assumptions;
  for (const field of Object.keys(limits) as (keyof Assumptions)[]) {
    const raw = fields[field];
    const n = Number(raw);
    if (!raw?.trim() || !inside(field, n)) return null;
    result[field] = n;
  }
  return result;
}

export function project(basis: Basis, { growth, multiple }: Scenario) {
  const eps = basis.eps * (1 + growth / 100) ** basis.years;
  const terminal = eps * multiple;
  const present = terminal / (1 + basis.discount / 100) ** basis.years;
  const gap = 100 * (present / basis.price - 1);
  return { eps, terminal, present, gap: Math.abs(gap) < 1e-9 ? 0 : gap, growth, multiple };
}

// Reprice EPS at the initial multiple first, then isolate multiple expansion
// or compression at the projected EPS. Both effects are nominal dollars per share.
export function priceDrivers(basis: Basis, point: ReturnType<typeof project>) {
  const initial = basis.price / basis.eps;
  const constant = point.eps * initial;
  const annual = ((point.terminal / basis.price) ** (1 / basis.years) - 1) * 100;
  return {
    initial, constant, earnings: constant - basis.price, rerating: point.terminal - constant,
    change: point.terminal - basis.price, annual: Math.abs(annual) < 1e-9 ? 0 : annual,
    comparable: inside('multiple', initial),
  };
}

export function implied(basis: Basis, multiple: number) {
  const price = basis.price * (1 + basis.discount / 100) ** basis.years;
  const eps = price / multiple;
  const growth = ((eps / basis.eps) ** (1 / basis.years) - 1) * 100;
  return { price, eps, growth: Math.abs(growth) < 1e-9 ? 0 : growth };
}

// Keep the central cell exactly at the user's input. Blank cells outside the
// record editor's bounds instead of silently clamping assumptions.
export function sensitivity(basis: Assumptions) {
  const steps = [-2, -1, 0, 1, 2];
  const multiples = steps.map(i => i ? Number((basis.multiple * (1 + i / 10)).toFixed(6)) : basis.multiple);
  const rows = steps.map(i => {
    const growth = i ? Number((basis.growth + i * 5).toFixed(6)) : basis.growth;
    const values = multiples.map(multiple => inside('growth', growth) && inside('multiple', multiple)
      ? project(basis, { growth, multiple }) : null);
    return { growth, values };
  });
  return { multiples, rows };
}

export function draftCases(chosen: Scenario) {
  return [-1, 0, 1].map(step => ({
    growth: step ? Math.min(200, Math.max(-95, Number((chosen.growth + 5 * step).toFixed(6)))) : chosen.growth,
    multiple: step ? Math.min(500, Math.max(0.01, Number((chosen.multiple * (1 + step / 10)).toFixed(6)))) : chosen.multiple,
  }));
}
