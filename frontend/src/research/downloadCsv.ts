type Cell = number | string | null;

function encode(value: Cell, quote: boolean) {
  if (value === null) return '';
  if (typeof value === 'number') return Number.isFinite(value) ? String(value) : '';
  // User text cannot become an executable formula. Keep genuine numeric negatives numeric.
  const guard = /^[\s\u200b]*['=+\-@＝＋－＠]/u.test(value);
  const safe = guard ? "'" + value : value;
  return quote || guard || /[,"\t\r\n]/.test(value) ? `"${safe.replaceAll('"', '""')}"` : safe;
}

export function downloadCsv(name: string, columns: string[], rows: Cell[][], quoteColumns: number[] = []) {
  const lines = rows.map(row => row.map((cell, i) => encode(cell, quoteColumns.includes(i))).join(','));
  const csv = [columns.join(','), ...lines, ''].join('\r\n');
  const url = URL.createObjectURL(new Blob(['\ufeff', csv], { type: 'text/csv;charset=utf-8' }));
  const link = document.createElement('a');
  link.href = url;
  link.download = `richman-${name}.csv`;
  link.click();
  window.setTimeout(() => URL.revokeObjectURL(url), 1_000);
}
