import { useEffect, useEffectEvent, useState } from 'react';
import { AlarmClock } from 'lucide-react';
import { Link, useLocation, useRevalidator } from 'react-router';
import { usePageRefresh } from '../../shared/pageRefresh';
import { readPreference, remember } from '../../shared/preferences';
import { readLatestAlertId } from './api';

const key = 'richman:alerts:last-seen-hit';
const seen = 'richman:alerts:history-seen';

// Keep names, price levels and amounts off the global toolbar. Only the opaque
// identifier of the newest hit is stored and shared between tabs.
export function AlertActivity() {
  const { pathname, search, hash } = useLocation();
  const { revalidate } = useRevalidator();
  const [lastSeen, setLastSeen] = useState(() => readPreference(key));
  const latest = usePageRefresh<string | null>(null, (_, signal) => readLatestAlertId(signal), 60_000, 'latest');
  const sync = useEffectEvent((id: string | null) => {
    setLastSeen(id);
    // Another tab may have read the next hit before this tab's minute poll.
    if (id && id !== latest.data) latest.retry();
  });
  useEffect(() => {
    function changed(event: StorageEvent) {
      if (event.key === key || event.key === null) sync(readPreference(key));
    }
    function viewed(event: Event) { sync((event as CustomEvent<string>).detail); }
    window.addEventListener('storage', changed);
    window.addEventListener(seen, viewed);
    return () => {
      window.removeEventListener('storage', changed);
      window.removeEventListener(seen, viewed);
    };
  }, []);
  if (!latest.data || latest.data === lastSeen) return null;
  const query = new URLSearchParams(pathname === '/alerts' ? search : '');
  query.delete('cursor');
  const path = '/alerts' + (query.size ? '?' + query : '');
  return <Link className="terminal-action alert-activity" to={path + '#alerts-history'}
    aria-label="有新的条件提醒，查看触发历史" title="有新的条件提醒，查看触发历史"
    onClick={() => {
      if (pathname !== '/alerts' || new URLSearchParams(search).has('cursor')) return;
      void revalidate();
      if (hash === '#alerts-history') document.getElementById('alerts-history')?.scrollIntoView();
    }}>
    <AlarmClock size={19} aria-hidden="true" />
  </Link>;
}

export function useSeenAlert(id?: string) {
  useEffect(() => {
    if (!id || readPreference(key) === id) return;
    const item = document.getElementById('latest-alert-hit');
    if (!item) return;
    let check: AbortController | undefined;
    const observer = new IntersectionObserver(async ([entry]) => {
      check?.abort();
      if (!entry.isIntersecting || document.hidden || readPreference(key) === id) return;
      // A restored tab can show a stale first page. An opaque id has no ordering,
      // so verify it before replacing another tab's read receipt.
      const previous = readPreference(key);
      const request = new AbortController();
      check = request;
      try {
        const head = await readLatestAlertId(AbortSignal.any([request.signal, AbortSignal.timeout(10_000)]));
        if (request.signal.aborted || document.hidden || head !== id || readPreference(key) !== previous) return;
      } catch { return; }
      remember(key, id);
      window.dispatchEvent(new CustomEvent(seen, { detail: id }));
      observer.disconnect();
    }, { rootMargin: '-62px 0px -72px' });
    function observe() {
      check?.abort();
      observer.disconnect();
      if (!document.hidden) observer.observe(item!);
    }
    observe();
    document.addEventListener('visibilitychange', observe);
    window.addEventListener('online', observe);
    return () => {
      check?.abort();
      observer.disconnect();
      document.removeEventListener('visibilitychange', observe);
      window.removeEventListener('online', observe);
    };
  }, [id]);
}
