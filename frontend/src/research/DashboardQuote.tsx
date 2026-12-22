import { QuoteDisplayNotice, useQuoteDisplay } from '../shared/QuoteDisplay';
import { createContext, memo, useCallback, useContext, useEffect, useLayoutEffect, useState } from 'react';
import type { ReactNode } from 'react';
import { sourceLabel } from '../shared/sourceLabel';
import { useMarketSession } from '../shared/SessionClock';
import { useInstrumentQuote } from '../stocks/useInstrumentQuote';
import {
  afterHoursChange, extendedLabels, extendedSources, inQuoteSession, isClosingTrade, quoteAfter,
  quoteMovement, quoteLabel, quoteSources, settledEquityDate,
} from '../stocks/latestQuote';
import type { ExtendedSession, LatestQuote } from '../stocks/contract';
import type { Period } from './contract';
import type { MarketMark } from './boards/useWatchMarket';
import type { QuoteBaseline, QuoteMovement, TimedQuote } from '../stocks/latestQuote';

const labels = { connecting: '等待报价', reconnecting: '重连中', unavailable: '推送不可用', live: '等待报价' };
type Feed = ReturnType<typeof useInstrumentQuote>;
type Reading = {
  price: number | null;
  move: number | null;
  movement?: QuoteMovement | null;
  afterHours?: ReturnType<typeof afterHoursChange>;
  label: string;
  state: 'paused' | 'stale' | 'live' | 'closed';
  time: string | null;
  provider: string | null;
  closeSource?: string;
  source: string | null;
  session?: ExtendedSession;
  kind?: LatestQuote['kind'];
  regularClose?: LatestQuote['regularClose'];
  check?: Feed['retry'];
  needsRetry?: boolean;
};
const Quotes = createContext<ReadonlyMap<string, Reading>>(new Map());
export const useDashboardQuotes = () => useContext(Quotes);

const TrackedQuotes = createContext<{
  enabled: boolean;
  prices: ReadonlyMap<string, TimedQuote>;
  register: (ids: string[]) => () => void;
  checks: Feed['retry'][];
}>({ enabled: false, prices: new Map(), register: () => () => {}, checks: [] });

export function useQuoteChecks() {
  return useContext(TrackedQuotes).checks;
}

// A watchlist or ledger can subscribe to instruments that are absent from the current report.
export function useInstrumentPrices(ids: string[]) {
  const { enabled, register, prices } = useContext(TrackedQuotes);
  const key = ids.join(',');
  useLayoutEffect(() => {
    if (!enabled || !key) return;
    return register(key.split(','));
  }, [enabled, register, key]);
  const settled = settledEquityDate(useMarketSession());
  return { enabled, prices, settled };
}

export function isDailyMarket(mark: MarketMark) {
  return (mark.category === 'equity' || mark.category === 'crypto') && !mark.id.endsWith(':intraday');
}

export function regularMark(mark: MarketMark, lastClose?: string) {
  if (!lastClose || mark.category !== 'equity' || mark.unit !== 'USD' || mark.source === 'demo' ||
      mark.date !== lastClose.slice(0, 10) || !mark.asOf || Date.parse(mark.asOf) !== Date.parse(lastClose) ||
      mark.value == null || !Number.isFinite(mark.value) || mark.value <= 0) return null;
  return { price: mark.value, source: mark.source, asOf: mark.asOf };
}

// Each instrument has one stream and one polling fallback, regardless of how many panels display it.
const QuoteFeed = memo(function QuoteFeed({ id, lastClose, extended, publish }: {
  id: string; lastClose?: string; extended?: ExtendedSession; publish: (id: string, feed: Feed | null) => void;
}) {
  const { data, status, polled, delayed, retry } = useInstrumentQuote({ instrumentId: id, lastClose, extended });
  useLayoutEffect(() => publish(id, { data, status, polled, delayed, retry }), [id, data, status, polled, delayed, retry, publish]);
  useLayoutEffect(() => () => publish(id, null), [id, publish]);
  return null;
});

function readingFor(mark: MarketMark, feed: Feed | undefined, paused: string | null, settled: boolean,
  lastClose?: string, extended?: ExtendedSession, priorClose?: string): Reading {
  const data = quoteAfter(feed?.data, mark.asOf, mark.date);
  const closing = data && lastClose && isClosingTrade(data, lastClose);
  if (!data || !inQuoteSession(data, lastClose, extended) || (paused && !closing && !data.session)) {
    return {
      price: mark.value, move: settled ? mark.move : null, label: paused ?? labels[feed?.status ?? 'connecting'],
      state: 'paused', time: mark.date, provider: null, source: null, closeSource: sourceLabel[mark.source] ?? mark.source,
      check: feed?.retry, needsRetry: !!feed,
    };
  }
  const delayed = !closing && !!feed?.delayed;
  const polled = feed?.polled || feed?.status !== 'live';
  const baseline: QuoteBaseline = {
    assetClass: mark.category === 'crypto' ? 'crypto' : 'equity', source: mark.source, sessionDate: mark.date, close: mark.value, priorClose,
  };
  const movement = delayed || (closing && extended === 'premarket') ? null : quoteMovement(data, baseline);
  return {
    price: data.price, move: movement?.pct ?? null, movement, afterHours: delayed ? null : afterHoursChange(data, baseline),
    label: quoteLabel({ session: data.session, delayed, polled, closing: !!closing, asOf: data.asOf, priorClose }),
    state: closing ? 'closed' : delayed ? 'stale' : 'live',
    check: closing && !extended ? undefined : feed?.retry, needsRetry: delayed || !!(closing && extended),
    time: new Date(data.asOf).toISOString(), source: data.source, provider: quoteSources[data.source] ?? data.source, session: data.session,
    kind: data.kind, regularClose: data.regularClose,
  };
}

export function DashboardQuotes({ marks, period, enabled: allowed, children }: {
  marks?: MarketMark[]; period?: Period; enabled: boolean; children: ReactNode;
}) {
  const display = useQuoteDisplay();
  const enabled = allowed && display;
  const session = useMarketSession();
  const [visible, setVisible] = useState(() => !document.hidden);
  // Independent panels may watch the same symbols. Removing one must not detach the others.
  const [groups, setGroups] = useState<string[][]>([]);
  const register = useCallback((ids: string[]) => {
    setGroups(previous => [...previous, ids]);
    return () => setGroups(previous => previous.filter(group => group !== ids));
  }, []);
  const [feeds, setFeeds] = useState(() => new Map<string, Feed>());
  const publish = useCallback((id: string, feed: Feed | null) => {
    setFeeds(previous => {
      const next = new Map(previous);
      if (feed) next.set(id, feed);
      else next.delete(id);
      return next;
    });
  }, []);

  useEffect(() => {
    if (!enabled) return;
    function check() { setVisible(!document.hidden); }
    check();
    document.addEventListener('visibilitychange', check);
    return () => document.removeEventListener('visibilitychange', check);
  }, [enabled]);

  const readings = new Map<string, Reading>();
  const checks: Feed['retry'][] = [];
  const active = new Map<string, string | undefined>();
  const prices = new Map<string, TimedQuote>();
  const lastClose = visible && session && !session.isOpen ? session.lastClose : undefined;
  const extended = lastClose && session?.extended || undefined;
  const settledDay = settledEquityDate(session);
  if (enabled) {
    const tracked = new Set(groups.flat());
    for (const mark of marks ?? []) {
      if (!isDailyMarket(mark) || mark.source === 'demo' || readings.has(mark.id)) continue;
      const paused = !visible ? '推送已暂停' : mark.category === 'crypto' || session?.isOpen ? null
        : extended ? `暂无${extendedLabels[extended]}价` : session ? '美股休市' : '等待开市状态';
      const closing = mark.category === 'equity' && lastClose && (extended || !mark.date || mark.date < lastClose.slice(0, 10))
        ? lastClose : undefined;
      if (!paused || closing) active.set(mark.id, closing);
      const settled = (period !== 'weekly' || 'watch' in mark) && mark.category === 'equity' && !!settledDay && mark.date === settledDay;
      readings.set(mark.id, readingFor(mark, feeds.get(mark.id), paused, settled, closing, extended, session?.lastClose));
      // A report can finish before a portfolio refresh. Keep the official close as the fallback
      // when a subsequent extended-hours print expires. Never mark an intraday estimate as a close.
      const regular = tracked.has(mark.id) && regularMark(mark, lastClose);
      if (regular) prices.set(mark.id, { ...regular, dayChangePct: settled ? mark.move : null,
        closing: true, delayed: false, polled: false });
    }
    for (const id of tracked) {
      const crypto = id.startsWith('CRYPTO:');
      if (!visible || (!crypto && !session?.isOpen && !lastClose)) continue;
      const closing = crypto ? undefined : lastClose;
      active.set(id, closing);
      const feed = feeds.get(id);
      if (feed) checks.push(feed.retry);
      if (!feed?.data || !inQuoteSession(feed.data, closing, extended)) continue;
      if (prices.has(id) && !feed.data.session) continue;
      const closed = !!closing && !feed.data.session;
      prices.set(id, {
        ...feed.data, delayed: !closed && feed.delayed,
        polled: feed.polled || feed.status !== 'live', closing: closed, priorClose: crypto ? undefined : session?.lastClose,
      });
    }
  }
  return <Quotes.Provider value={readings}>
    {[...active].map(([id, close]) => <QuoteFeed key={id} id={id} lastClose={close} extended={close ? extended : undefined} publish={publish} />)}
    {allowed && !display && <QuoteDisplayNotice />}
    <TrackedQuotes.Provider value={{ enabled, register, prices, checks }}>{children}</TrackedQuotes.Provider>
  </Quotes.Provider>;
}

export function DashboardQuote({ reading }: { reading: Reading }) {
  const { label, state, time, provider } = reading;
  const today = new Date().toISOString().slice(0, 10);
  const origin = reading.session && extendedSources[reading.kind ?? 'minute'];
  const title = provider && time ? [provider, origin, time.slice(0, 19).replace('T', ' ') + ' UTC']
    : [reading.closeSource, label, time && time + ' 收盘'];
  return <span className="tile-quote" data-state={state} data-session={reading.session}
    data-archive={!provider && time ? true : undefined} title={title.filter(Boolean).join(' · ')}>
    <span className={`dash-dot ${state === 'live' ? 'is-fresh' : state === 'stale' ? 'is-stale' : ''}`} aria-hidden="true" />
    <span className="tile-quote-label">{label}</span>
    {provider && time ? <><span className="sr-only">{provider}</span><time dateTime={time}>
      {time.slice(0, 10) === today ? <>{time.slice(11, 16)}<span className="tile-seconds">{time.slice(16, 19)}</span></>
        : time.slice(5, 16).replace('T', ' ')}<span className="tile-zone"> UTC</span>
    </time></> : time ? <time dateTime={time}>
      <span className={time.slice(0, 4) === today.slice(0, 4) ? 'tile-current-year' : undefined}>{time.slice(0, 5)}</span>{time.slice(5)} 收盘
    </time> : reading.price != null && '归档行情'}
  </span>;
}
