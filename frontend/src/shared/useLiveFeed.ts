import { useEffect, useState } from 'react';

export type LiveStatus = 'connecting' | 'live' | 'reconnecting' | 'unavailable';

type Feed<T> = { path: string; data: T | null; status: LiveStatus };

export function useLiveFeed<T>(
  path: string | null, merge?: (previous: T | null, next: T) => T | null, minInterval = 0,
): { data: T | null; status: LiveStatus } {
  const [feed, setFeed] = useState<Feed<T> | null>(null);

  useEffect(() => {
    if (!path) {
      setFeed(null);
      return;
    }
    const feedPath = path;
    const url = new URL(feedPath, window.location.href);
    url.protocol = window.location.protocol === 'https:' ? 'wss:' : 'ws:';
    let socket: WebSocket | undefined;
    let timer = 0;
    let frame = 0;
    let pending = 0;
    let lastRender = -Infinity;
    let delay = 1000;
    let stopped = false;
    // Fold messages before batching renders, keeping the result through reconnects on this path.
    let latest: T | null = null;

    function paint() {
      pending = 0;
      frame = requestAnimationFrame(() => {
        frame = 0;
        lastRender = performance.now();
        const data = latest;
        setFeed(current => current?.path === feedPath && current.status === 'live' && current.data === data
          ? current : { path: feedPath, data, status: 'live' });
      });
    }

    function cancelPaint() {
      clearTimeout(pending);
      cancelAnimationFrame(frame);
      frame = pending = 0;
    }

    function connect() {
      try {
        socket = new WebSocket(url);
      } catch {
        // A restricted browser can reject construction before an onclose event.
        // Keep the last observation and let the page's HTTP recovery take over.
        setFeed({ path: feedPath, data: latest, status: 'unavailable' });
        return;
      }
      socket.onmessage = ({ data }) => {
        if (stopped || typeof data !== 'string') return;
        try {
          const next = JSON.parse(data) as T;
          latest = merge ? merge(latest, next) : next;
          if (latest == null) return;
        } catch {
          return;
        }
        delay = 1000;
        if (frame || pending) return;
        const wait = minInterval - (performance.now() - lastRender);
        if (wait > 0) pending = window.setTimeout(paint, wait);
        else paint();
      };
      socket.onclose = ({ code }) => {
        if (stopped) return;
        cancelPaint();
        const last = latest;
        const terminal = code === 1000 || code === 1008;
        setFeed((current) => ({
          path: feedPath,
          data: last ?? (current?.path === feedPath ? current.data : null),
          status: terminal ? 'unavailable' : 'reconnecting',
        }));
        if (!terminal) {
          timer = window.setTimeout(connect, delay);
          delay = Math.min(delay * 2, 15000);
        }
      };
    }

    connect();
    return () => {
      stopped = true;
      clearTimeout(timer);
      cancelPaint();
      socket?.close();
    };
  }, [path, merge, minInterval]);

  if (feed && feed.path === path) return feed;
  return { data: null, status: path ? 'connecting' : 'unavailable' };
}
