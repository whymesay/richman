import { createContext, useContext, useEffect, useRef, useState } from 'react';
import type { PropsWithChildren } from 'react';
import { ChevronDown, Clock3 } from 'lucide-react';
import { extendedLabels } from '../stocks/latestQuote';
import { readMarketSession } from '../research/api';
import type { MarketSession } from '../research/contract';
import { UtcTime } from './display';

const nyClock = new Intl.DateTimeFormat('zh-CN', { timeZone: 'America/New_York', hour: '2-digit', minute: '2-digit', hourCycle: 'h23' });

const SessionContext = createContext<MarketSession | undefined>(undefined);

export const useMarketSession = () => useContext(SessionContext);

export function SessionProvider({ children }: PropsWithChildren) {
  const [session, setSession] = useState<MarketSession>();
  useEffect(() => {
    let active: AbortController | undefined;
    let timer: number | undefined;
    let expiry: number | undefined;
    let confirmedUntil = 0;
    async function refresh() {
      window.clearTimeout(timer);
      active?.abort();
      if (document.hidden) return;
      const request = new AbortController();
      active = request;
      let delay = 10_000;
      try {
        const result = await readMarketSession(AbortSignal.any([request.signal, AbortSignal.timeout(8000)]));
        if (request.signal.aborted) return;
        setSession(result);
        const untilBoundary = Date.parse(result.nextChangeAt) - Date.parse(result.asOf);
        delay = untilBoundary > 0 ? Math.min(60_000, untilBoundary + 100) : 60_000;
        const lifetime = Math.min(180_000, untilBoundary > 0 ? untilBoundary : 60_000);
        confirmedUntil = Date.now() + lifetime;
        // Don't keep using an expired session while a boundary request is still pending.
        window.clearTimeout(expiry);
        expiry = window.setTimeout(() => setSession(undefined), lifetime + 300);
      } catch {
        // One lost heartbeat must not interrupt a healthy stream. Never carry it past a known close.
        if (!request.signal.aborted && Date.now() >= confirmedUntil) setSession(undefined);
        else if (confirmedUntil > Date.now()) delay = Math.min(delay, confirmedUntil - Date.now() + 100);
      } finally {
        if (!request.signal.aborted) timer = window.setTimeout(refresh, delay);
      }
    }
    void refresh();
    document.addEventListener('visibilitychange', refresh);
    window.addEventListener('online', refresh);
    return () => {
      window.clearTimeout(timer);
      window.clearTimeout(expiry);
      active?.abort();
      document.removeEventListener('visibilitychange', refresh);
      window.removeEventListener('online', refresh);
    };
  }, []);
  return <SessionContext.Provider value={session}>{children}</SessionContext.Provider>;
}

function timeRemaining(boundary: string, now: Date) {
  const remaining = Date.parse(boundary) - now.getTime();
  if (!Number.isFinite(remaining) || remaining <= 0) return '正在核对';
  if (remaining < 60_000) return '不到 1 分钟';
  const minutes = Math.ceil(remaining / 60_000);
  const days = Math.floor(minutes / 1440);
  const hours = Math.floor(minutes % 1440 / 60);
  return [days && days + ' 天', hours && hours + ' 小时', minutes % 60 && minutes % 60 + ' 分钟'].filter(Boolean).join(' ');
}

export function SessionClock() {
  const session = useMarketSession();
  const [now, setNow] = useState(() => new Date());
  const details = useRef<HTMLDetailsElement>(null);
  useEffect(() => {
    function tick() { if (!document.hidden) setNow(new Date()); }
    function outside(event: Event) {
      if (details.current && !details.current.contains(event.target as Node)) details.current.open = false;
    }
    const id = window.setInterval(tick, 10_000);
    document.addEventListener('visibilitychange', tick);
    document.addEventListener('pointerdown', outside);
    document.addEventListener('focusin', outside);
    return () => {
      window.clearInterval(id);
      document.removeEventListener('visibilitychange', tick);
      document.removeEventListener('pointerdown', outside);
      document.removeEventListener('focusin', outside);
    };
  }, []);

  const phase = !session ? '正在核对交易时段' : session.isOpen ? '美股交易中'
    : session.extended ? `美股${extendedLabels[session.extended]}` : '美股休市';
  const next = session?.isOpen ? '距常规收盘' : session?.extended === 'premarket' ? '距常规开盘'
    : session?.extended === 'afterhours' ? '距盘后结束' : '距下次盘前';
  return <details ref={details} className="terminal-hours" onToggle={event => {
    if (event.currentTarget.open) setNow(new Date());
  }} onKeyDown={event => {
    if (event.key === 'Escape') {
      event.currentTarget.open = false;
      event.currentTarget.querySelector('summary')?.focus();
    }
  }}>
    <summary aria-label="查看市场时钟" title={phase} data-session={session?.isOpen ? 'open' : session?.extended}>
      {session && <span className="session-status" data-open={session.isOpen}>
        <i aria-hidden="true" />{phase}
      </span>}
      <time className="terminal-clock" dateTime={now.toISOString()}><Clock3 size={14} aria-hidden="true" />
        {nyClock.format(now)} <span>ET</span></time>
      <ChevronDown size={13} aria-hidden="true" />
    </summary>
    <div className="session-popover">
      <h2>市场时钟 <span>{phase}</span></h2>
      {session?.nextChangeAt && <div className="session-remaining">
        <span>{next}</span><strong>{timeRemaining(session.nextChangeAt, now)}</strong>
      </div>}
      <dl>
        <div><dt>纽约</dt><dd>{nyClock.format(now)} ET</dd></div>
        <div><dt>本地时间</dt><dd>{now.toLocaleTimeString('zh-CN', { hour: '2-digit', minute: '2-digit', hourCycle: 'h23' })}</dd></div>
        <div><dt>协调世界时</dt><dd>{now.toISOString().slice(11, 16)} UTC</dd></div>
        {session?.nextChangeAt && !session.isOpen && !session.extended &&
          <div><dt>下次盘前</dt><dd><UtcTime value={session.nextChangeAt} /></dd></div>}
        {session?.nextChangeAt && session.extended === 'afterhours' &&
          <div><dt>盘后结束</dt><dd><UtcTime value={session.nextChangeAt} /></dd></div>}
        {session?.lastClose && <div><dt>最近收盘</dt><dd><UtcTime value={session.lastClose} /></dd></div>}
        <div><dt>{session?.isOpen ? '本次收盘' : '下次开盘'}</dt>
          <dd>{session ? <UtcTime value={session.isOpen ? session.closesAt : session.nextOpen} /> : '交易日历暂不可用'}</dd>
        </div>
      </dl>
      <p>按纽约证券交易所交易日历计算，含节假日和提前收盘日。{session?.dataMode === 'demo' && '当前为本地样例，报价不随开市更新。'}</p>
    </div>
  </details>;
}
