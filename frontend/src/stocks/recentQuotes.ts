import type { LatestQuote } from './contract';
import { closingReference, isClosingTrade, isDelayed, marketDate, newerQuote } from './latestQuote';

type Received = { data: LatestQuote; polled: boolean };
export type PriceBook = { id: string; regular?: Received; extended?: Received };

// A trade can arrive before the slower chart query supplies its comparison prices.
// Keep the newest price and attach only same-session references, in either arrival order.
export function mergePrice(book: PriceBook, next: LatestQuote, polled: boolean, lastClose?: string, now = Date.now()) {
  if (!newerQuote(null, next, now)) return book;
  const reference = next.session ? closingReference(next, lastClose) : next;
  const regular = newerQuote(book.regular?.data ?? null, reference, now);
  const result = regular && regular !== book.regular?.data
    ? { ...book, regular: { data: regular, polled: polled || !!next.session || regular.source === 'coinbase_rest' } }
    : book;
  const current = book.extended?.data ?? null;
  const latest = next.session ? newerQuote(current, next, now) : current;
  if (!latest) return result;
  const other = latest === current ? next : current;
  const matches = other && other.session === latest.session && other.source === latest.source &&
    marketDate(Date.parse(other.asOf)) === marketDate(Date.parse(latest.asOf));
  const prior = latest.previousClose ?? (matches ? other.previousClose : null);
  const close = closingReference(latest, lastClose) ?? (regular && closingReference({ ...latest, regularClose: regular }, lastClose));
  let data = latest;
  if (close && !latest.regularClose) data = { ...data, regularClose: close };
  if (prior != null && Number.isFinite(prior) && prior > 0 && latest.previousClose == null) {
    data = { ...data, previousClose: prior, dayChangePct: (data.price / prior - 1) * 100 };
  }
  if (data === current) return result;
  return { ...result, extended: { data, polled: latest === current ? book.extended!.polled : polled } };
}

// Only bridge the gap between routes in this tab. No sockets, storage or portfolio data live here.
const books = new Map<string, PriceBook>();
const limit = 128;

export function recentPrices(id: string, now = Date.now(), lastClose?: string): PriceBook {
  const book = books.get(id);
  function usable(item?: Received) {
    if (!item || !newerQuote(null, item.data, now)) return;
    if (!isDelayed(item.data, now)) return item;
    // A verified auction remains the fallback across navigation until a daily bar supersedes it.
    if (lastClose && !id.startsWith('CRYPTO:') && Date.parse(item.data.asOf) >= Date.parse(lastClose)
        && isClosingTrade(item.data, lastClose)) return item;
  }
  return { id, regular: usable(book?.regular), extended: usable(book?.extended) };
}

export function rememberPrices(book: PriceBook) {
  if (!book.regular && !book.extended) return;
  books.delete(book.id);
  books.set(book.id, book);
  if (books.size > limit) books.delete(books.keys().next().value!);
}

export function clearRecentPrices() {
  books.clear();
}
