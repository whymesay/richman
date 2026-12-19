import type { TicMonth } from './contract';

export const officialCode = '99990';

function ordinal(month: string) {
  const match = /^(\d{4})-(0[1-9]|1[0-2])-01$/.exec(month);
  return match ? 12 * Number(match[1]) + Number(match[2]) : NaN;
}

function compare(values: (number | null)[], length: number) {
  function sum(items: (number | null)[]) {
    if (!items.every((n): n is number => n !== null && Number.isSafeInteger(n))) return null;
    const total = items.reduce((s, n) => s + n, 0);
    return Number.isSafeInteger(total) ? total : null;
  }
  const current = sum(values.slice(0, length));
  const previous = sum(values.slice(length));
  const difference = current !== null && previous !== null && Number.isSafeInteger(current - previous) ? current - previous : null;
  return { current, previous, difference, reversed: current !== null && previous !== null && difference !== null && Math.sign(current) * Math.sign(previous) === -1 };
}

export function flowWindows(history: TicMonth[], length: number, category: string, selected: string) {
  if (![1, 3, 6].includes(length) || history.length < 2 * length) return null;
  const rows = history.slice(0, length * 2);
  const end = ordinal(rows[0].month);
  if (rows.some((row, i) => ordinal(row.month) !== end - i)) return null;
  function window(start: number) {
    const last = rows[start].month.slice(0, 7);
    return length === 1 ? last : rows[start + length - 1].month.slice(0, 7) + ' 至 ' + last;
  }
  function series(code: string, asset: string) {
    return rows.map(row => {
      const segments = code ? row.segments?.filter(s => s.code === code) : [row];
      if (segments?.length !== 1) return null;
      const cells = segments[0].categories.filter(c => c.name === asset);
      return cells.length === 1 && Number.isSafeInteger(cells[0].netPurchases) ? cells[0].netPurchases : null;
    });
  }
  // The official memorandum row separates the two sectors.
  // Geographic rows are separate comparisons, never added to the sector split.
  const all = series('', category), official = series(officialCode, category);
  const rest = all.map((n, i) => {
    const v = official[i];
    return n !== null && v !== null && Number.isSafeInteger(n - v) ? n - v : null;
  });
  const sectors = [
    { name: '境外合计', ...compare(all, length) },
    { name: '境外官方机构', ...compare(official, length) },
    { name: '合计减官方', ...compare(rest, length) },
  ];
  const regions = new Map(rows.flatMap(row => (row.segments ?? []).filter(s => s.code !== officialCode)
    .map(s => [s.code, s.name] as const)));
  const areas = [...regions].map(([code, name]) => ({ code, name, ...compare(series(code, category), length) }))
    .sort((a, b) => (b.difference === null ? -1 : Math.abs(b.difference)) - (a.difference === null ? -1 : Math.abs(a.difference)));
  const assets = rows[0].categories.map(({ name }) => ({ name, ...compare(series(selected, name), length) }));
  return { previous: window(length), current: window(0), sectors, areas, assets };
}
