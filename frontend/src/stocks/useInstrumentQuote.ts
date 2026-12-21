import { useEffect, useState } from 'react';
import { useLiveFeed } from '../shared/useLiveFeed';
import type { LiveStatus } from '../shared/useLiveFeed';
import { readQuote, instrumentLivePath } from './api';
import type { LatestQuote } from './contract';
import { newerQuote } from './latestQuote';

interface InstrumentQuoteOptions {
  instrumentId: string;
  path?: string | null;
  initial?: LatestQuote | null;
  enabled?: boolean;
  pollIntervalMs?: number;
}

/** Prefer streaming data and fall back to a cancellable REST poll. */
export function useInstrumentQuote({
  instrumentId,
  path = instrumentLivePath(instrumentId),
  initial = null,
  enabled = true,
  pollIntervalMs = 15_000,
}: InstrumentQuoteOptions): { data: LatestQuote | null; status: LiveStatus } {
  const live = useLiveFeed<LatestQuote>(enabled ? path ?? null : null, newerQuote, 750);
  const [fallback, setFallback] = useState<LatestQuote | null>(initial);

  useEffect(() => {
    setFallback((previous) => newerQuote(previous, initial));
  }, [initial]);

  useEffect(() => {
    if (!enabled || !path) return;
    let disposed = false;
    let timer: number | undefined;
    let request: AbortController | undefined;

    function clearTimer() {
      if (timer !== undefined) window.clearTimeout(timer);
      timer = undefined;
    }

    function schedule() {
      clearTimer();
      if (!disposed && document.visibilityState === 'visible' && live.status !== 'live') {
        timer = window.setTimeout(refresh, pollIntervalMs);
      }
    }

    async function refresh() {
      clearTimer();
      request?.abort();
      if (disposed || document.visibilityState !== 'visible' || live.status === 'live') return;
      const active = new AbortController();
      request = active;
      try {
        const next = await readQuote(instrumentId, active.signal);
        if (!active.signal.aborted && next) setFallback((previous) => newerQuote(previous, next));
      } catch {
        // Keep the last valid quote and retry on the next cycle.
      } finally {
        if (request === active) request = undefined;
        schedule();
      }
    }

    function onVisibilityChange() {
      clearTimer();
      if (document.visibilityState === 'visible') void refresh();
    }

    document.addEventListener('visibilitychange', onVisibilityChange);
    void refresh();
    return () => {
      disposed = true;
      clearTimer();
      request?.abort();
      document.removeEventListener('visibilitychange', onVisibilityChange);
    };
  }, [enabled, instrumentId, live.status, path, pollIntervalMs]);

  return { data: newerQuote(fallback, live.data), status: live.status };
}
