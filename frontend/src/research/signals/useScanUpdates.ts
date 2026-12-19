import { useEffect, useState } from 'react';
import { useNavigation, useRevalidator } from 'react-router';
import { readScanVersion } from './api';
import type { Dashboard } from './contract';

// Align with the worker's clock. The local cursor changes even when two
// receipts have the same timestamp. Never start collection from a browser.
export function useScanUpdates(data: Dashboard, busy: boolean) {
  const { state, revalidate } = useRevalidator();
  const navigation = useNavigation();
  const [offline, setOffline] = useState(false);
  const enabled = data.enabled && !data.demo && !data.policy.paused;
  useEffect(() => {
    if (!enabled || busy || state !== 'idle' || navigation.state !== 'idle') return;
    const start = performance.now();
    const due = data.nextScan ? Date.parse(data.nextScan) - Date.parse(data.now) : 0;
    let timer: number;
    let request: AbortController | undefined;
    let disposed = false;

    function schedule(delay?: number) {
      window.clearTimeout(timer);
      if (disposed || document.hidden) return;
      const until = due + 1100 - (performance.now() - start);
      const normal = !data.scanVersion ? 45_000 : data.running ? 2000 :
        until > 0 ? Math.min(15_000, Math.max(500, until)) : 5000;
      timer = window.setTimeout(check, delay ?? normal);
    }

    async function check() {
      if (document.hidden || disposed || request) return;
      if (!data.scanVersion) {
        void revalidate();
        return;
      }
      const controller = new AbortController();
      request = controller;
      const timeout = window.setTimeout(() => controller.abort(), 5000);
      try {
        const result = await readScanVersion(controller.signal);
        if (disposed || document.hidden) return;
        setOffline(false);
        // Also refresh time-sensitive views if the worker falls behind.
        if (result.scanVersion !== data.scanVersion || performance.now() - start >= 75_000) {
          void revalidate();
        } else schedule();
      } catch {
        if (!disposed && !document.hidden) {
          setOffline(true);
          schedule(8000);
        }
      } finally {
        window.clearTimeout(timeout);
        request = undefined;
      }
    }

    function visibility() {
      if (document.hidden) window.clearTimeout(timer);
      else if (!request) schedule(0);
    }
    document.addEventListener('visibilitychange', visibility);
    schedule();
    return () => {
      disposed = true;
      window.clearTimeout(timer);
      document.removeEventListener('visibilitychange', visibility);
      request?.abort();
    };
  }, [enabled, data, busy, state, navigation.state, revalidate]);
  return enabled && offline;
}
