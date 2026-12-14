import { useEffect, useState } from 'react';
import { useMarketSession } from '../shared/SessionClock';
import { useLiveFeed } from '../shared/useLiveFeed';
import { instrumentLivePath } from '../stocks/api';
import type { LatestQuote } from '../stocks/contract';
import { newerQuote, quoteSources } from '../stocks/latestQuote';
import type { Mark } from './contract';
import { formatNumber } from './ui';

const labels = { connecting: '等待报价', reconnecting: '重连中', unavailable: '推送不可用', live: '等待报价' };

function StreamingPrice({ mark }: { mark: Mark }) {
  const { data, status } = useLiveFeed<LatestQuote>(instrumentLivePath(mark.id), newerQuote, 750);
  const [, tick] = useState(0);
  useEffect(() => {
    const timer = window.setInterval(() => tick(value => value + 1), 15_000);
    return () => window.clearInterval(timer);
  }, []);
  if (!data) return <div className="tile-quote">
    <span className="dash-dot" aria-hidden="true" /><span>{labels[status]}</span>
    <small>{mark.date ? `${mark.date.slice(5).replace('-', '/')} 收盘` : '归档行情'}</small>
  </div>;
  const time = new Date(data.asOf);
  const iso = time.toISOString();
  const now = new Date();
  const age = now.getTime() - time.getTime();
  const delayed = age > 90_000 || age < -30_000;
  const streaming = !delayed && status === 'live';
  const provider = quoteSources[data.source] ?? data.source;
  const stamp = iso.slice(0, 10) === now.toISOString().slice(0, 10) ? iso.slice(11, 19) : iso.slice(5, 16);
  const label = delayed ? '已延迟' : !streaming ? labels[status] : data.source === 'coinbase_rest' ? '定时' : '最新';
  const quote = mark.unit === 'USD' ? `$${formatNumber(data.price)}` : `${formatNumber(data.price)} ${mark.unit}`;
  return <div className="tile-quote" data-state={streaming ? 'live' : 'stale'}
    title={`${provider} · ${iso.slice(0, 19).replace('T', ' ')} UTC`}>
    <span className={`dash-dot ${streaming ? 'is-fresh' : 'is-stale'}`} aria-hidden="true" />
    <span>{label}</span>
    <strong>{quote}</strong>
    <small><span className="sr-only">{provider} · </span><time dateTime={iso}>{stamp} UTC</time></small>
  </div>;
}

export function DashboardQuote({ mark }: { mark: Mark }) {
  const session = useMarketSession();
  const [visible, setVisible] = useState(() => !document.hidden);
  useEffect(() => {
    function check() { setVisible(!document.hidden); }
    document.addEventListener('visibilitychange', check);
    return () => document.removeEventListener('visibilitychange', check);
  }, []);
  if (!visible || (mark.category === 'equity' && !session?.isOpen)) {
    return <div className="tile-quote" data-state="paused">
      <span className="dash-dot" aria-hidden="true" />
      <span>{!visible ? '推送已暂停' : session ? '美股休市' : '等待开市状态'}</span>
      {mark.date && <small>{mark.date.slice(5).replace('-', '/')} 收盘</small>}
    </div>;
  }
  return <StreamingPrice mark={mark} />;
}
