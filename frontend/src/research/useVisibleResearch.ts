import { useEffect, useEffectEvent, useState } from 'react';
import { useNavigation } from 'react-router';
import type { ResearchReadOptions } from './api';

const pollIntervalMs = 5_000;

export function useVisibleResearch<T>(
  initial: T,
  readNext: (current: T, options: ResearchReadOptions) => Promise<T>,
  paused = false,
): T {
  const { state: navigationState } = useNavigation();
  const [update, setUpdate] = useState<{ initial: T; data: T }>();
  const data = update && update.initial === initial ? update.data : initial;
  const check = useEffectEvent(async (signal: AbortSignal) => {
    const next = await readNext(data, { signal, cache: 'no-store' });
    if (!signal.aborted && document.visibilityState === 'visible' && next !== data) {
      setUpdate({ initial, data: next });
    }
  });

  useEffect(() => {
    if (paused || navigationState !== 'idle') return;
    let timer: number | undefined;
    let controller: AbortController | undefined;

    function schedule() {
      if (document.visibilityState === 'visible') timer = window.setTimeout(poll, pollIntervalMs);
    }

    async function poll() {
      if (document.visibilityState !== 'visible') return;
      const active = new AbortController();
      controller = active;
      try {
        await check(active.signal);
      } catch {
        // 结束同轮尚未完成的请求，保留页面数据等待下次刷新。
        active.abort();
      } finally {
        if (controller === active) {
          controller = undefined;
          schedule();
        }
      }
    }

    function stop() {
      window.clearTimeout(timer);
      controller?.abort();
      controller = undefined;
    }

    function onVisibilityChange() {
      stop();
      if (document.visibilityState === 'visible') void poll();
    }

    document.addEventListener('visibilitychange', onVisibilityChange);
    schedule();
    return () => {
      document.removeEventListener('visibilitychange', onVisibilityChange);
      stop();
    };
  }, [initial, navigationState, paused]);

  return data;
}
