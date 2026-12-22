import { useCallback, useEffect, useSyncExternalStore } from 'react';
import type { IntradaySeries, LatestQuote } from './contract';
import { marketDate } from './latestQuote';
import { currentSession, earlierSession, phaseIndex, readSession } from './sessionSeries';

export type ChartTrade = Pick<LatestQuote, 'price' | 'source' | 'asOf' | 'session' | 'kind' | 'regularClose'>;
type SeriesState = { series?: IntradaySeries | null; failed: boolean; pending: boolean };

const initial: SeriesState = { failed: false, pending: true };
const active = new Map<string, ReturnType<typeof createSeries>>();

// A visible sparkline and the main chart share one request, one clock and one verified series.
function createSeries(id: string) {
  let state = initial;
  let request: AbortController | undefined;
  let timer: number | undefined;
  const listeners = new Set<() => void>();

  function publish(next: SeriesState) {
    state = next;
    for (const listener of listeners) listener();
  }

  function stop() {
    window.clearTimeout(timer);
    request?.abort();
  }

  async function refresh() {
    stop();
    if (document.hidden || !listeners.size) return;
    const controller = request = new AbortController();
    try {
      const next = await readSession(id, AbortSignal.any([controller.signal, AbortSignal.timeout(15_000)]));
      if (controller.signal.aborted) return;
      const last = currentSession(state.series);
      if (last && earlierSession(next, last)) publish({ series: last, failed: true, pending: false });
      else publish({ series: next, failed: false, pending: false });
    } catch {
      if (!controller.signal.aborted) publish({ series: currentSession(state.series), failed: true, pending: false });
    } finally {
      if (!controller.signal.aborted) timer = window.setTimeout(refresh, 60_000);
    }
  }

  function subscribe(listener: () => void) {
    listeners.add(listener);
    if (listeners.size === 1) {
      document.addEventListener('visibilitychange', refresh);
      window.addEventListener('online', refresh);
      queueMicrotask(refresh);
    }
    return () => {
      listeners.delete(listener);
      if (listeners.size) return;
      active.delete(id);
      document.removeEventListener('visibilitychange', refresh);
      window.removeEventListener('online', refresh);
      stop();
    };
  }

  function append(completed: ChartTrade) {
    // A completed extended minute can arrive ahead of the chart. A timestamp
    // on a minute boundary alone does not make a streaming trade a bar.
    const current = state.series;
    const phase = completed.session;
    if (!phase || (completed.kind && completed.kind !== 'minute') ||
        !current || current.source !== completed.source || current.intervalMinutes !== 1 ||
        !Number.isFinite(completed.price) || completed.price <= 0) return;
    const last = current.points.at(-1)!;
    const time = Date.parse(completed.asOf);
    if (!Number.isFinite(time) || time % 60_000 !== 0 || time > Date.now() || time <= Date.parse(last.asOf) ||
        marketDate(time - 1) !== current.sessionDate || phaseIndex(phase) < phaseIndex(last.phase)) return;
    const point = { phase, asOf: completed.asOf, price: completed.price };
    publish({ ...state, series: { ...current, points: [...current.points, point] } });
  }

  function retry() {
    if (state.pending) return;
    publish({ ...state, pending: true });
    void refresh();
  }
  return { subscribe, retry, append, snapshot: () => state };
}

export function useSessionSeries(id?: string, completed?: ChartTrade) {
  const subscribe = useCallback((listener: () => void) => {
    if (!id) return () => {};
    const source = active.get(id) ?? createSeries(id);
    active.set(id, source);
    return source.subscribe(listener);
  }, [id]);
  const state = useSyncExternalStore(subscribe, () => (id && active.get(id)?.snapshot()) || initial);
  useEffect(() => {
    if (id && completed) active.get(id)?.append(completed);
  }, [id, state.series, completed]);
  return { ...state, retry: () => id && active.get(id)?.retry() };
}
