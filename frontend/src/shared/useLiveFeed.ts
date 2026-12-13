import { useEffect, useState } from 'react';

export type LiveStatus = 'connecting' | 'live' | 'reconnecting' | 'unavailable';

type Feed<T> = { path: string; data: T | null; status: LiveStatus };

export function useLiveFeed<T>(
  path: string | null, merge?: (previous: T | null, next: T) => T | null,
): { data: T | null; status: LiveStatus } {
  const [feed, setFeed] = useState<Feed<T> | null>(null);

  useEffect(() => {
    if (!path) return;
    const feedPath = path;
    const url = new URL(feedPath, window.location.href);
    url.protocol = window.location.protocol === 'https:' ? 'wss:' : 'ws:';
    let socket: WebSocket;
    let timer = 0;
    let frame = 0;
    let delay = 1000;
    let stopped = false;
    // Fold messages before batching renders, keeping the result through reconnects on this path.
    let latest: T | null = null;

    function connect() {
      socket = new WebSocket(url);
      socket.onmessage = ({ data }) => {
        if (stopped || typeof data !== 'string') return;
        try {
          const next = JSON.parse(data) as T;
          latest = merge ? merge(latest, next) : next;
        } catch {
          return;
        }
        delay = 1000;
        if (!frame) frame = requestAnimationFrame(() => {
          frame = 0;
          setFeed({ path: feedPath, data: latest, status: 'live' });
        });
      };
      socket.onclose = ({ code }) => {
        if (stopped) return;
        cancelAnimationFrame(frame);
        frame = 0;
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
      cancelAnimationFrame(frame);
      socket.close();
    };
  }, [path, merge]);

  if (feed && feed.path === path) return feed;
  return { data: null, status: path ? 'connecting' : 'unavailable' };
}
