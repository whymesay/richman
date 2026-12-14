export async function readCsvFile(file: File, kind: 'portfolio' | 'cashflow') {
  const limit = kind === 'portfolio' ? 65_536 : 131_072;
  if (file.size > 4 * limit + 3) throw new Error(`${kind}_csv_too_large`);
  let text: string;
  try {
    text = new TextDecoder('utf-8', { fatal: true }).decode(await file.arrayBuffer());
  } catch {
    throw new Error(`${kind}_csv_encoding`);
  }
  if (!text.trim()) throw new Error(`${kind}_csv_empty`);
  if ([...text].length > limit) throw new Error(`${kind}_csv_too_large`);
  return text;
}
