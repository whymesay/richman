import { useEffect, useState } from 'react';

export type LiveStatus = 'connecting' | 'live' | 'reconnecting' | 'unavailable';

type Feed<T> = { path: string; data: T | null; status: LiveStatus };

export function useLiveFeed<T>(path: string | null): { data: T | null; status: LiveStatus } {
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
    let pending: T | null = null;

    function connect() {
      socket = new WebSocket(url);
      socket.onmessage = ({ data }) => {
        if (stopped || typeof data !== 'string') return;
        try {
          pending = JSON.parse(data) as T;
        } catch {
          return;
        }
        delay = 1000;
        if (!frame) frame = requestAnimationFrame(() => {
          frame = 0;
          setFeed({ path: feedPath, data: pending, status: 'live' });
          pending = null;
        });
      };
      socket.onclose = ({ code }) => {
        if (stopped) return;
        cancelAnimationFrame(frame);
        frame = 0;
        const last = pending;
        pending = null;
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
  }, [path]);

  if (feed && feed.path === path) return feed;
  return { data: null, status: path ? 'connecting' : 'unavailable' };
}
