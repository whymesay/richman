import { useEffect, useRef } from 'react';
import { useRevalidator } from 'react-router';

/** Revalidate the active route while its tab is visible. */
export function useAutoRefresh(intervalMs: number, enabled = true) {
  const revalidator = useRevalidator();
  const revalidate = useRef(revalidator.revalidate);
  const state = useRef(revalidator.state);
  revalidate.current = revalidator.revalidate;
  state.current = revalidator.state;

  useEffect(() => {
    if (!enabled || intervalMs <= 0) return;
    let timer: number | undefined;
    let running = false;
    let disposed = false;

    function clearTimer() {
      if (timer !== undefined) window.clearTimeout(timer);
      timer = undefined;
    }

    function schedule() {
      clearTimer();
      if (!disposed && document.visibilityState === 'visible') {
        timer = window.setTimeout(refresh, intervalMs);
      }
    }

    function refresh() {
      clearTimer();
      if (disposed || document.visibilityState !== 'visible') return;
      if (running || state.current !== 'idle') {
        schedule();
        return;
      }
      running = true;
      Promise.resolve(revalidate.current()).catch(() => undefined).finally(() => {
        running = false;
        schedule();
      });
    }

    function onVisibilityChange() {
      clearTimer();
      if (document.visibilityState === 'visible') refresh();
    }

    function onOnline() {
      if (document.visibilityState === 'visible') refresh();
    }

    document.addEventListener('visibilitychange', onVisibilityChange);
    window.addEventListener('online', onOnline);
    schedule();
    return () => {
      disposed = true;
      clearTimer();
      document.removeEventListener('visibilitychange', onVisibilityChange);
      window.removeEventListener('online', onOnline);
    };
  }, [enabled, intervalMs]);
}
