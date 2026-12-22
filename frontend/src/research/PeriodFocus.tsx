import { formatPrice } from '../shared/price';
import { useId, useState } from 'react';
import { Activity, CalendarDays, ChartColumn, ChevronDown, Moon } from 'lucide-react';
import { Link } from 'react-router';
import { useMarketSession } from '../shared/SessionClock';
import { UtcTime } from '../shared/display';
import { stockPath } from '../stocks/contract';
import { quoteSources } from '../stocks/latestQuote';
import { useSessionSeries } from '../stocks/useSessionSeries';
import { isDailyMarket, useDashboardQuotes } from './DashboardQuote';
import type { MarketMark } from './boards/useWatchMarket';
import type { Period, Report } from './contract';
import { radarPath } from './marketLinks';
import { reportPath } from './researchActions';
import { CalendarList, periodLabel, signed } from './ui';

const periods = {
  premarket: { title: '盘前准备', icon: CalendarDays },
  intraday: { title: '盘中跟踪', icon: Activity },
  close: { title: '收盘复盘', icon: Moon },
  weekly: { title: '周度回顾', icon: ChartColumn },
};

type Recap = { day: string; phase: 'premarket' | 'regular' };

function RecapRow({ mark, day, phase }: Recap & { mark: MarketMark }) {
  const { series, failed, pending, retry } = useSessionSeries(mark.id);
  const sample = series?.sessionDate === day && series.points.filter(point => point.phase === phase).at(-1);
  const move = sample && series?.previousClose ? (sample.price / series.previousClose - 1) * 100 : null;
  return <li>
    <Link className="text-link" to={stockPath(mark.id, phase)}>{mark.name}</Link>
    {sample ? <>
      <span>{formatPrice(sample.price)} {mark.unit}</span>
      <span className="research-delta" data-direction={move ? move > 0 ? 'up' : 'down' : undefined}>{signed(move)}</span>
      <time dateTime={sample.asOf} title={quoteSources[series.source] ?? series.source}>
        {sample.asOf.slice(11, 16)} UTC{failed && ' · 保留'}
      </time>
    </> : <span className="recap-status">{pending ? '读取中…' : failed ? '读取失败' : '该时段暂无记录'}</span>}
    {failed && <button className="text-link" type="button" aria-label={'重试 ' + mark.name + ' 分时'}
      disabled={pending} onClick={retry}>重试</button>}
  </li>;
}

function SessionRecap({ day, phase, marks }: Recap & { marks: MarketMark[] }) {
  const [page, setPage] = useState(0);
  const size = 8;
  const pages = Math.ceil(marks.length / size);
  const index = Math.min(page, pages - 1);
  const title = phase === 'premarket' ? '盘前回看' : '常规时段回看';
  return <>
    <h3>{title} · {day}</h3>
    <p>{phase === 'regular' && '本次交易已结束。'}下表取各标的最后一个可用的分钟收盘价，涨跌与同源前收比较。</p>
    <ul className="period-prices period-recap" aria-label={title}>
      {marks.slice(index * size, index * size + size).map(mark =>
        <RecapRow key={mark.id} mark={mark} day={day} phase={phase} />)}
    </ul>
    {pages > 1 && <div className="research-meta">
      <button type="button" className="text-link" disabled={index === 0} onClick={() => setPage(index - 1)}>上一页</button>
      <span aria-live="polite">{index + 1} / {pages}</span>
      <button type="button" className="text-link" disabled={index === pages - 1} onClick={() => setPage(index + 1)}>下一页</button>
    </div>}
  </>;
}

export function PeriodFocus({ report, period, marks, switching }: {
  report?: Report; period: Period; marks: MarketMark[]; switching?: Period;
}) {
  const [expanded, setExpanded] = useState(false);
  const id = useId();
  const quotes = useDashboardQuotes();
  const session = useMarketSession();
  const { calendar = [], events = [], signals = [] } = report ?? {};
  const { title, icon: Icon } = periods[period];
  const premarket = period === 'premarket';
  const intraday = period === 'intraday';
  const extended = premarket && session?.extended === 'premarket' ? 'premarket'
    : period === 'close' && session?.extended === 'afterhours' ? 'afterhours' : undefined;
  const tracked = marks.filter(mark => isDailyMarket(mark) && mark.category === 'equity' && quotes.has(mark.id));
  const live = (intraday || !!extended) && tracked.length > 0;
  const afterHours = live && extended === 'afterhours';
  const closed = live && intraday && session && !session.isOpen;
  const replayDay = tracked.length && session && session.extended !== 'premarket' && (premarket || closed)
    ? (session.isOpen ? session.opensAt : session.lastClose)?.slice(0, 10) : undefined;
  if (!report && !live && !replayDay) return null;
  const equities = live ? tracked : (report?.marks ?? []).filter(mark => isDailyMarket(mark) && mark.category === 'equity');
  const rows = equities.flatMap(mark => {
    if (!live) return [{ mark, move: mark.move, price: mark.value, date: mark.date }];
    const quote = quotes.get(mark.id);
    if (closed || quote?.state !== 'live' || quote.session !== extended) return [];
    return [{ mark, move: afterHours ? quote.afterHours?.pct ?? null : quote.move, price: quote.price, date: quote.time }];
  });
  const ranked = rows.filter(row => row.move != null).sort((a, b) => b.move! - a.move!);
  const up = ranked.filter(row => row.move! > 0).length;
  const down = ranked.filter(row => row.move! < 0).length;
  const flat = ranked.length - up - down;
  const basis = afterHours ? '盘后较当日收盘' : premarket ? '盘前较前收'
    : live ? '美股日涨跌' : period === 'weekly' ? '美股周累计' : '美股收盘涨跌';
  const biggest = [...ranked].sort((a, b) => Math.abs(b.move!) - Math.abs(a.move!))[0];
  const releases = [...calendar].sort((a, b) => a.date.localeCompare(b.date));
  const missing = afterHours ? (rows.length ? '等待同源收盘数据' : '等待盘后报价')
    : live ? (rows.length ? '日涨跌暂缺' : '等待有效美股报价') : '暂无可比涨跌';
  const coverage = `可比 ${ranked.length}/${equities.length}`;
  const summaryId = id + '-summary';
  const description = premarket && (!live || !ranked.length) ? <>
    <span id={summaryId}>{replayDay && '分时回看'}{replayDay && report && ' · '}
      {report ? `${releases.length} 项日程 · ${events.length} 条情报` : !replayDay && '等待有效盘前报价'}</span>
    {releases.length > 0 && <span className="period-secondary">{releases[0].date.slice(5)}　{releases[0].title}</span>}
  </> : <>
    {closed ? <span id={summaryId}>美股休市 · {replayDay ? '分时回看' : '等待开盘'}</span> :
      ranked.length ? <>
        <span id={summaryId}>{basis}　<span data-direction="up">{up} 涨</span>{flat > 0 && `　${flat} 平`}　<span data-direction="down">{down} 跌</span>
          {live && ranked.length < equities.length && <span className="period-coverage">{coverage}</span>}
        </span>
        {biggest && <span className="period-secondary">最大波动　{biggest.mark.name} {signed(biggest.move)}</span>}
      </> : <span id={summaryId}>{missing} · {afterHours && rows.length ? `${rows.length} 项报价` : `${signals.length} 条信号`}</span>}
  </>;

  return <section className="period-focus" data-period={period} aria-label={title} aria-busy={!!switching}>
    <button type="button" className="period-trigger" aria-expanded={expanded} aria-controls={id} disabled={!!switching}
      aria-label={`${expanded ? '收起' : '展开'}${title}`} aria-describedby={switching ? undefined : summaryId}
      onClick={() => setExpanded(!expanded)}>
      <strong><Icon size={16} aria-hidden="true" />{title}</strong>
      {switching ? <span role="status">正在读取{periodLabel[switching]}报告…</span> : description}
      <ChevronDown size={16} aria-hidden="true" />
    </button>
    <div id={id} className="period-content" hidden={!expanded}>
      {expanded && <>
        <div>
          {replayDay ? <SessionRecap day={replayDay} phase={premarket ? 'premarket' : 'regular'} marks={tracked} />
            : (!premarket || live) && <>
            <h3>{basis} · {afterHours ? '仅比较同一来源' : premarket ? '仅统计盘前报价' : live ? '仅统计常规时段报价' : '按报告归档日线'}
              {live && !closed && ` · ${coverage}`}</h3>
            {rows.length ? <ul className="period-prices">
              {[...ranked, ...rows.filter(row => row.move === null)].map(({ mark, price, move, date }) =>
                <li key={mark.id}>
                  <Link className="text-link" to={stockPath(mark.id, live ? extended ?? 'regular' : undefined)}>{mark.name}</Link>
                  <span>{formatPrice(price)} {mark.unit}</span>
                  <span className="research-delta" data-direction={move ? move > 0 ? 'up' : 'down' : undefined}>{signed(move)}</span>
                  {date && <time dateTime={date}>{live ? date.slice(11, 19) + ' UTC' : date}</time>}
                </li>)}
            </ul> : <p>{closed ? (session.extended === 'premarket' ? '尚未开盘，可切换到盘前查看日程。'
              : '本次交易已结束。可切换到盘后查看收盘记录。') : missing}</p>}
          </>}
          {premarket && report && <>
            <h3>报告收录的发布日程</h3>
            <CalendarList releases={releases.slice(0, 4)} />
          </>}
        </div>
        {report ? <div>
          <h3>{premarket ? '报告收录的情报' : period === 'weekly' ? '本周研究信号' : '本期研究信号'}</h3>
          <ul className="period-stories">
            {premarket ? events.slice(0, 4).map(event => <li key={event.id}>
              <a className="text-link" href={`#event-${event.id}`}>{event.title}</a>
              <div className="research-meta">发布于 <UtcTime value={event.publishedAt} /></div>
            </li>) : signals.slice(0, 4).map(signal => <li key={signal.id}>
              <Link className="text-link" to={radarPath(report.id, signal.id)}>{signal.title}</Link>
            </li>)}
          </ul>
          {(premarket ? !events.length : !signals.length) && <p>本期暂无记录。</p>}
          <Link className="text-link" to={reportPath(report.id)}>查看{periodLabel[period]}原报告 · <UtcTime value={report.createdAt} /> ↗</Link>
        </div> : <div>
          <h3>自选行情</h3>
          <p>本时段尚无研究报告。可点击标的查看分钟走势。</p>
          <Link className="text-link" to="/watchlist">管理自选</Link>
        </div>}
      </>}
    </div>
  </section>;
}
