import { useCallback, useEffect, useEffectEvent, useRef, useState } from 'react';
import { useNavigation, useRevalidator } from 'react-router';
import { Notice } from './surfaces';

type Result<T> = { initial: T; data: T; failed: boolean };
export type Refresh = { failed: boolean; retrying: boolean; retry: () => Promise<boolean>; paused: boolean };

// Loaders still own navigation and write reconciliation. A failed periodic read
// must not replace the current route, chart, or editor with an error boundary.
export function usePageRefresh<T>(
  initial: T,
  read: (current: T, signal: AbortSignal) => Promise<T>,
  // Zero pauses reads while editing. Null leaves just the explicit retry button.
  interval: number | ((data: T) => number | null),
  loadOnChange?: string,
) {
  const navigation = useNavigation();
  const revalidator = useRevalidator();
  const [result, setResult] = useState<Result<T>>();
  const [retrying, setRetrying] = useState(false);
  const current = result?.initial === initial ? result : undefined;
  const data = current ? current.data : initial;
  const intervalMs = typeof interval === 'function' ? interval(data) : interval;
  const paused = intervalMs === 0 || navigation.state !== 'idle' || revalidator.state !== 'idle';
  const trigger = useRef<() => Promise<boolean>>(undefined);
  const check = useEffectEvent(async (signal: AbortSignal, manual: boolean) => {
    if (manual || current?.failed) setRetrying(true);
    const timeout = AbortSignal.any([signal, AbortSignal.timeout(20_000)]);
    try {
      const next = await read(data, timeout);
      timeout.throwIfAborted();
      if (!document.hidden && (next !== data || current?.failed)) {
        setResult({ initial, data: next, failed: false });
      }
      return !document.hidden;
    } catch {
      if (!signal.aborted && !document.hidden && !current?.failed) setResult({ initial, data, failed: true });
      return false;
    } finally {
      if (!signal.aborted) setRetrying(false);
    }
  });

  useEffect(() => {
    setRetrying(false);
    if (paused) return;
    let timer: number | undefined;
    let active: AbortController | undefined;

    function stop() {
      window.clearTimeout(timer);
      active?.abort();
      active = undefined;
    }
    function schedule() {
      if (!document.hidden && intervalMs) timer = window.setTimeout(resume, intervalMs);
    }
    function resume() { void refresh(false); }
    async function refresh(manual: boolean) {
      stop();
      if (document.hidden) return false;
      const request = new AbortController();
      active = request;
      const ok = await check(request.signal, manual);
      if (active === request) {
        active = undefined;
        schedule();
      }
      return ok;
    }
    trigger.current = () => refresh(true);
    if (intervalMs) {
      document.addEventListener('visibilitychange', resume);
      window.addEventListener('online', resume);
      if (loadOnChange != null) resume();
      else schedule();
    }
    return () => {
      trigger.current = undefined;
      document.removeEventListener('visibilitychange', resume);
      window.removeEventListener('online', resume);
      stop();
    };
  }, [initial, paused, intervalMs, loadOnChange]);

  // A recovery read or a terminal stream event can advance the same baseline
  // without starting a second recurring refresh loop.
  const update = useCallback((merge: (current: T) => T) => {
    setResult(previous => ({
      initial, data: merge(previous && previous.initial === initial ? previous.data : initial), failed: false,
    }));
  }, [initial]);
  return { data, failed: current?.failed ?? false, paused, retrying, retry: () => trigger.current?.() ?? Promise.resolve(false), update };
}

export function RefreshNotice({ subject, refresh }: { subject: string; refresh: Refresh }) {
  if (!refresh.failed) return null;
  return <Notice tone="warning" announce="polite" className="page-refresh-notice">
    <span>{subject}刷新失败，已保留上次数据。</span>
    {!refresh.paused && <button className="text-link" type="button" disabled={refresh.retrying} onClick={refresh.retry}>
      {refresh.retrying ? '正在重试…' : '重新读取'}
    </button>}
  </Notice>;
}
