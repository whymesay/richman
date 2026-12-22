import { ArrowUpRight, BookPlus, ChevronDown } from 'lucide-react';
import { useState } from 'react';
import { Link } from 'react-router';
import { AssetIcon } from '../shared/AssetIcon';
import { FixtureBadge, safeSourceUrl } from '../shared/display';
import { stockPath } from '../stocks/contract';
import type { FinancialEvent } from './contract';
import { eventDraftPath } from './researchActions';
import { ArchiveLink, EventDetails, labelSymbol, natureLabel, sourceLabel } from './ui';
import './event-feed.css';

function EventEntry({ item, compact }: { item: FinancialEvent; compact: boolean }) {
  const primary = item.evidence.find(row => row.title === item.title) ?? item.evidence[0];
  const publisher = primary?.kind === 'news' && primary.detail && primary.detail.length <= 60
    ? primary.detail : primary && (sourceLabel[primary.source] ?? primary.source);
  const url = safeSourceUrl(primary?.url) ?? primary?.url?.match(/^\/api\/v1\/demo\/news\/[\w%:.-]+$/)?.[0];
  return <li className="event-entry" id={compact ? undefined : `event-${item.id}`} tabIndex={compact ? undefined : -1}>
    <time dateTime={item.publishedAt} title={item.publishedAt}>{item.publishedAt.slice(11, 16)}</time>
    <div className="event-story">
      <div className="event-info">
        <span className={`research-tag nature-${item.nature}`}>{natureLabel[item.nature]}</span>
        {publisher && <span>{publisher}</span>}
        {item.evidence.length > 1 && <span>{item.evidence.length} 条来源</span>}
        <ArchiveLink evidence={item.evidence} />
        {item.evidence.some(row => row.source === 'demo') && <FixtureBadge />}
        {item.analysisPending && <span className="research-tag">分析待更新</span>}
      </div>
      <h3>{url ? <a href={url} target="_blank" rel="noreferrer">{item.title} <ArrowUpRight size={14} aria-hidden="true" /></a> : item.title}</h3>
      {(item.instruments.length > 0 || item.topics.length > 0) && <div className="event-assets">
        {item.instruments.slice(0, compact ? 3 : 5).map(id => {
          const symbol = labelSymbol(id).replace(/-(USD|USDT)$/, '/$1');
          return <Link key={id} to={stockPath(id)} className="event-stock">
            <AssetIcon symbol={symbol} size={18} />{symbol}
          </Link>;
        })}
        {!compact && item.topics.map(topic => <span key={topic}>{topic}</span>)}
      </div>}
      {compact ? null : <div className="event-tools">
        <EventDetails event={item} />
        <Link className="text-link" to={eventDraftPath(item.id)}>
          <BookPlus size={14} aria-hidden="true" />加入主题
        </Link>
      </div>}
    </div>
    {compact && <EventDetails event={item} />}
  </li>;
}

export function EventFeed({ events, compact = false }: { events: FinancialEvent[]; compact?: boolean }) {
  const [expanded, setExpanded] = useState(false);
  const limit = 4;
  const visible = compact && !expanded ? events.slice(0, limit) : events;
  const days = new Map<string, FinancialEvent[]>();
  for (const entry of visible) {
    const date = entry.publishedAt.slice(0, 10);
    if (!days.has(date)) days.set(date, []);
    days.get(date)!.push(entry);
  }
  return <div className="event-feed" data-compact={compact}>
    {Array.from(days, ([date, rows]) => <div className="event-day" key={date}>
      <div className="event-day-label"><time dateTime={date}>{date}</time> UTC</div>
      <ol>{rows.map(item => <EventEntry key={item.id} item={item} compact={compact} />)}</ol>
    </div>)}
    {compact && events.length > limit && <button type="button" className="event-expand button-quiet" aria-expanded={expanded}
      onClick={() => setExpanded(!expanded)}>
      {expanded ? '收起事件' : `展开其余 ${events.length - limit} 条事件`}<ChevronDown size={14} aria-hidden="true" />
    </button>}
  </div>;
}
