import { createContext, useContext, useEffect, useRef, useState } from 'react';
import type { PropsWithChildren } from 'react';
import { ChevronDown, Clock3 } from 'lucide-react';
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
    async function refresh() {
      window.clearTimeout(timer);
      active?.abort();
      if (document.hidden) return;
      const request = new AbortController();
      active = request;
      try {
        const result = await readMarketSession(request.signal);
        if (!request.signal.aborted) setSession(result);
      } catch {
        if (!request.signal.aborted) setSession(undefined);
      } finally {
        if (!request.signal.aborted) timer = window.setTimeout(refresh, 60_000);
      }
    }
    void refresh();
    document.addEventListener('visibilitychange', refresh);
    return () => {
      window.clearTimeout(timer);
      active?.abort();
      document.removeEventListener('visibilitychange', refresh);
    };
  }, []);
  return <SessionContext.Provider value={session}>{children}</SessionContext.Provider>;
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

  return <details ref={details} className="terminal-hours" onKeyDown={event => {
    if (event.key === 'Escape') {
      event.currentTarget.open = false;
      event.currentTarget.querySelector('summary')?.focus();
    }
  }}>
    <summary aria-label="查看市场时钟">
      {session && <span className="session-status" data-open={session.isOpen}>
        <i aria-hidden="true" />{session.isOpen ? '美股交易中' : '美股休市'}
      </span>}
      <time className="terminal-clock" dateTime={now.toISOString()}><Clock3 size={14} aria-hidden="true" />
        {nyClock.format(now)} <span>ET</span></time>
      <ChevronDown size={13} aria-hidden="true" />
    </summary>
    <div className="session-popover">
      <h2>市场时钟</h2>
      <dl>
        <div><dt>纽约</dt><dd>{nyClock.format(now)} ET</dd></div>
        <div><dt>本地时间</dt><dd>{now.toLocaleTimeString('zh-CN', { hour: '2-digit', minute: '2-digit', hourCycle: 'h23' })}</dd></div>
        <div><dt>协调世界时</dt><dd>{now.toISOString().slice(11, 16)} UTC</dd></div>
        <div><dt>{session?.isOpen ? '本次收盘' : '下次开盘'}</dt>
          <dd>{session ? <UtcTime value={session.isOpen ? session.closesAt : session.nextOpen} /> : '交易日历暂不可用'}</dd>
        </div>
      </dl>
      <p>按纽约证券交易所常规交易时段计算，含节假日和提前收盘日。</p>
    </div>
  </details>;
}
