import { ArrowUpRight, ChevronDown } from 'lucide-react';
import { useSearchParams } from 'react-router';
import { safeSourceUrl, UtcTime } from '../shared/display';
import { StatePanel } from '../shared/states';
import { TrendLine } from '../shared/TrendLine';
import type { CalendarRelease, MacroData, MacroSeries } from './contract';
import { getMacroSource, macroSeries, macroStatusLabel, releaseTitles } from './macroSources';
import { SeriesPlot } from './SeriesPlot';
import './macro-explorer.css';

const shortName: Record<string, string> = {
  DGS10: '10 年期美债', DGS2: '2 年期美债', T10Y2Y: '10 年与 2 年利差',
  CPIAUCSL: '消费价格指数', UNRATE: '失业率', DTWEXBGS: '广义美元指数',
};
const metricOrder = Object.keys(shortName);
const monthlyRanges = [[12, '1 年'], [36, '3 年'], [120, '10 年'], [0, '全部']] as const;
const dailyRanges = [[1, '1 个月'], [3, '3 个月'], [6, '6 个月'], [12, '1 年'], [0, '全部']] as const;
const isMonthly = (id: string) => id === 'CPIAUCSL' || id === 'UNRATE';
const unit = (series: MacroSeries) => series.unit === 'Percent' ? '%' : series.unit === 'Percentage Points' ? '个百分点' : '点';
const precision = (series: MacroSeries) => series.id === 'CPIAUCSL' ? 3 : series.id === 'DTWEXBGS' ? 4 : 2;

function startOfRange(date: string, months: number) {
  const start = new Date(date);
  const day = start.getUTCDate();
  start.setUTCMonth(start.getUTCMonth() - months + 1, 0);
  start.setUTCDate(Math.min(day, start.getUTCDate()));
  return start.toISOString().slice(0, 10);
}

// Compare the same calendar month of the same vintage, including when a month is missing.
function cpiChange(points: MacroSeries['observations']) {
  const index = new Map(points.map(point => [point.date, point]));
  return points.flatMap(point => {
    const previous = index.get(`${Number(point.date.slice(0, 4)) - 1}${point.date.slice(4)}`);
    if (!previous || previous.vintageDate !== point.vintageDate || previous.value <= 0) return [];
    return [{ ...point, value: (point.value / previous.value - 1) * 100 }];
  });
}

function chartPoints(points: MacroSeries['observations']) {
  return points.map(({ date, value }) => ({ sessionDate: date, close: value }));
}

export function MacroExplorer({ source }: { source: MacroData }) {
  const [query, setQuery] = useSearchParams();
  const options = source.macro.filter(series => series.observations.length > 0)
    .sort((a, b) => metricOrder.indexOf(a.id) - metricOrder.indexOf(b.id));
  const current = options.find(series => series.id === query.get('series')) ?? options[0];
  if (!current) return null;
  const { id, observations } = current;
  const label = macroSeries[id] ?? current.title;
  const monthly = isMonthly(id);
  const ranges = monthly ? monthlyRanges : dailyRanges;
  const months = ranges.find(([value]) => String(value) === query.get('months'))?.[0] ?? (monthly ? 36 : 12);
  const yearly = id === 'CPIAUCSL' && query.get('transform') === 'yoy';
  const points = yearly ? cpiChange(observations) : observations;
  const last = points.at(-1);
  const start = last && months ? startOfRange(last.date, months) : null;
  const bars = chartPoints(points.filter(point => start === null || point.date >= start));
  const meta = getMacroSource(source.statuses, id);
  const provider = meta?.source.startsWith('gdelt_cloud:') ? 'GDELT Cloud' : meta?.source.startsWith('fred:') ? 'FRED / ALFRED' : '研究归档';
  const url = safeSourceUrl(current.url);

  function select(key: 'series' | 'months' | 'transform', value: string) {
    const next = new URLSearchParams(query);
    if (key === 'series') {
      next.delete('transform');
      if (isMonthly(id) !== isMonthly(value)) next.delete('months');
    }
    if (value) next.set(key, value); else next.delete(key);
    setQuery(next, { replace: true, preventScrollReset: true });
  }

  return <div className="macro-explorer">
    <section className="research-panel market-trend macro-history" aria-label="宏观走势">
      <header className="trend-heading">
        <div className="macro-current">
          <h2>{label}</h2><span>{id}</span>
        </div>
        {id === 'CPIAUCSL' && <div className="segmented-control" role="group" aria-label="CPI 口径">
          <button type="button" className="segmented-option" aria-pressed={!yearly} onClick={() => select('transform', '')}>指数</button>
          <button type="button" className="segmented-option" aria-pressed={yearly} onClick={() => select('transform', 'yoy')}>同比</button>
        </div>}
        {meta && meta.status !== 'fresh' &&
          <span className="research-tag" data-state={meta.status}>{macroStatusLabel[meta.status]}</span>}
      </header>
      <div className="trend-ranges" role="group" aria-label="宏观区间">
        {ranges.map(([value, text]) => <button type="button" key={value}
          aria-pressed={value === months} onClick={() => select('months', String(value))}>{text}</button>)}
      </div>
      {bars.length > 1 ? <SeriesPlot key={`${id}-${months}-${yearly}-${last?.vintageDate}`} bars={bars}
        metric={{ kind: 'macro', name: yearly ? 'CPI 同比' : label, unit: yearly ? '%' : unit(current),
          precision: yearly ? 2 : precision(current) }} /> :
        <StatePanel layout="compact" title="当前区间的观测不足以绘制曲线"
          description={yearly ? '同比需要同一版本中上年同月的季调指数。' : '可以尝试更长的时间区间。'} />}
      <div className="trend-caption">
        <span>{monthly ? '月度' : '日度'} · {bars.length} 个观测{last && <> · 版本 <time dateTime={last.vintageDate}>{last.vintageDate}</time></>}</span>
        {url ? <a className="text-link" target="_blank" rel="noreferrer" href={url}>
          {provider === 'FRED / ALFRED' ? 'FRED' : '原始序列'} <ArrowUpRight size={14} aria-hidden="true" /></a> : <span>{provider}</span>}
      </div>
      {yearly && <p className="research-muted">同比按同一历史版本的季调 CPI 与上年同月相比计算。</p>}
    </section>
    <section className="research-panel macro-list" aria-labelledby="macro-indicators">
      <header><h2 id="macro-indicators">美国经济指标</h2><span>最新观测</span></header>
      <label className="macro-mobile-choice">
        <select aria-label="查看经济指标" className="field-control" value={id} onChange={event => select('series', event.target.value)}>
          {options.map(series => <option key={series.id} value={series.id}>{macroSeries[series.id] ?? series.title}</option>)}
        </select>
      </label>
      <div className="macro-buttons" role="group" aria-label="切换经济指标">
        {options.map(series => {
          const point = series.observations.at(-1)!;
          const latest = getMacroSource(source.statuses, series.id);
          const name = shortName[series.id] ?? series.title;
          return <button type="button" key={series.id} onClick={() => select('series', series.id)}
            aria-pressed={series.id === id} aria-label={`查看${name}`}>
            <span><b>{name}</b><small>{series.id}
              {latest && latest.status !== 'fresh' && <em> · {macroStatusLabel[latest.status]}</em>}</small></span>
            <span className="macro-spark" title="最近 24 个观测">
              <TrendLine bars={chartPoints(series.observations.slice(-24))} />
            </span>
            <span className="macro-latest"><b>{point.value.toFixed(precision(series))}<small>{unit(series)}</small></b>
              <time dateTime={point.date}>{point.date}</time>
            </span>
          </button>;
        })}
      </div>
    </section>
  </div>;
}

export function MacroCalendar({ releases }: { releases: CalendarRelease[] }) {
  if (!releases.length) return <StatePanel layout="compact" title="暂无官方发布日程"
    description="日历只收录来源公布的日期，后续安排会随研究更新。" />;
  return <ul className="macro-calendar research-list">{releases.map(item => {
    const url = safeSourceUrl(item.url);
    const label = releaseTitles[item.title] ?? item.title;
    return <li key={item.id} className="research-list-item">
      <time className="macro-day" dateTime={item.date}>{Number(item.date.slice(5, 7))} 月<b>{item.date.slice(8)}</b></time>
      <div>
        {url ? <a target="_blank" rel="noreferrer" title={item.title} className="text-link" href={url}>{label}
          <ArrowUpRight size={13} aria-hidden="true" /></a> : <b>{label}</b>}
        <div className="research-meta">
          {item.scheduledAt ? <UtcTime value={item.scheduledAt} /> : <time dateTime={item.date}>{item.date}</time>}
          {item.source.includes('fred:') && <span>FRED</span>}
        </div>
      </div>
    </li>;
  })}</ul>;
}

export function MacroDetailsButton() {
  return <summary>查看观测明细与采集状态<ChevronDown size={16} aria-hidden="true" /></summary>;
}
