// Keep ordinary USD quotes at cents, but don't round low-priced tokens to a fictitious zero.
export function priceDigits(value: number) {
  const amount = Math.abs(value);
  return amount > 0 && amount < 1 ? Math.min(12, 3 - Math.floor(Math.log10(amount))) : 2;
}

const formats = new Map<number, Intl.NumberFormat>();

const move = new Intl.NumberFormat('zh-CN', { minimumFractionDigits: 2, maximumFractionDigits: 2, signDisplay: 'exceptZero' });
const smallMove = new Intl.NumberFormat('zh-CN', { minimumFractionDigits: 2, maximumFractionDigits: 4, signDisplay: 'exceptZero' });

// Use the same sign and precision on the quote, chart, change dialog and rankings.
export function formatChange(value: number | null | undefined) {
  if (value == null || !Number.isFinite(value)) return '—';
  const formatter = Math.abs(value) < .005 ? smallMove : move;
  return formatter.format(value).replace('-', '−') + '%';
}

export function formatPrice(value: number | null | undefined) {
  if (value == null || !Number.isFinite(value)) return '—';
  const digits = priceDigits(value);
  if (value !== 0 && Math.abs(value) < 1e-12) return value.toExponential(3);
  let formatter = formats.get(digits);
  if (!formatter) {
    formatter = new Intl.NumberFormat('zh-CN', { minimumFractionDigits: 2, maximumFractionDigits: digits });
    formats.set(digits, formatter);
  }
  return formatter.format(value);
}
