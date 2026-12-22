import { Link, useLocation, useSearchParams } from 'react-router';
import { RefreshCw } from 'lucide-react';
import { PageHeading } from '../shared/page-heading';
import { usePageRefresh } from '../shared/pageRefresh';
import { QuoteDisplayNotice, useQuoteDisplay } from '../shared/QuoteDisplay';
import { useMarketSession } from '../shared/SessionClock';
import { formatPrice } from '../shared/price';
import { Notice } from '../shared/surfaces';
import { StatePanel } from '../shared/states';
import { UtcTime } from '../shared/display';
import { directoryState, stockPath } from '../stocks/contract';
import type { IntradaySeries, StockChart } from '../stocks/contract';
import { currentSession, earlierSession, phases, readSession, stockPhases } from '../stocks/sessionSeries';
import { useSessionWindow } from '../stocks/SessionInspection';
import { rapidReversals } from '../stocks/sessionWindow';
import { quoteSources } from '../stocks/latestQuote';
import type { loadScreener } from './api';
import type { ScreenerRow } from './contract';
import { useQuoteMode } from './useQuoteMode';
import { DashboardQuotes, useInstrumentPrices } from './DashboardQuote';
import { WatchStamp, withPrice } from './boards/WatchPrice';
import { compareSessions, comparisonWindow } from './comparison';
import type { Comparison } from './comparison';
import { Movement } from './PriceTrend';
import { ReturnPlot } from './ReturnPlot';
import { DataTable, Panel, signed } from './ui';

type Phase = Exclude<StockChart, 'intraday'>;
type Item = { data: IntradaySeries | null; failed: boolean };

function SessionRange({ dates }: { dates: string[] }) {
  const start = dates[0], end = dates.at(-1)!;
  const sameDay = start.slice(0, 10) === end.slice(0, 10);
  return <div className="research-meta comparison-range">
    <span>
      <time dateTime={start}>{start.slice(0, 16).replace('T', ' ')}</time> 至{' '}
      <time dateTime={end}>{end.slice(sameDay ? 11 : 0, 16).replace('T', ' ')} UTC</time>
    </span>
    <span>共 {dates.length} 个共同点</span>
  </div>;
}

async function refreshSessions(rows: ScreenerRow[], current: Item[] | null, signal: AbortSignal) {
  const timeout = AbortSignal.any([signal, AbortSignal.timeout(15_000)]);
  return Promise.all(rows.map(async (row, index) => {
    const previous = current?.[index].data;
    try {
      const data = await readSession(row.instrumentId, timeout);
      const last = currentSession(previous);
      if (!last || !earlierSession(data, last)) return { data, failed: false };
    } catch { /* Each failed source keeps only its own last verified series. */ }
    return { data: currentSession(previous), failed: true };
  }));
}

function SessionRows({ rows, samples, comparison, phase }: {
  rows: ScreenerRow[]; samples: Item[] | null; comparison: Comparison | null; phase: Phase;
}) {
  const state = directoryState(useLocation());
  const book = useInstrumentPrices(rows.map(row => row.instrumentId));
  return <Panel title="最新行情与共同区间">
    <DataTable caption="最新行情与共同区间" stickyFirst numericColumns={[1, 2, 3, 4, 5, 6]}
      labels={['标的', '最新价', '日涨跌', '共同起点', '共同终点', '区间涨跌', '最大回撤', '分时来源与末点']}>
      {rows.map((item, index) => {
        const row = withPrice(item, book);
        const data = samples?.[index].data;
        const last = data?.points.filter(point => point.phase === (row.assetClass === 'crypto' ? 'utc' : phase)).at(-1);
        const line = comparison?.series[index];
        return <tr key={row.instrumentId} data-line={index}>
          <th scope="row"><span className="comparison-key" aria-hidden="true" />
            <Link state={state} className="text-link" to={stockPath(row.instrumentId, phase)}>{row.symbol}</Link>
            <small className="comparison-currency">{row.currency}</small>
          </th>
          <td className="table-number"><strong>{formatPrice(row.quote?.price ?? row.closeHistory.at(-1)?.close)}</strong>
            {row.quote ? <WatchStamp quote={row.quote} afterHours={row.afterHours} /> : row.sessionDate &&
              <small className="comparison-source">{row.sessionDate} 收盘</small>}
          </td>
          <td className="table-number"><Movement value={row.return1Pct} /></td>
          <td className="table-number">{formatPrice(line?.prices[0])}</td>
          <td className="table-number">{formatPrice(line?.prices.at(-1))}</td>
          <td className="table-number"><Movement value={line?.changes.at(-1) ?? null} /></td>
          <td className="table-number">{line ? signed(line.drawdown) : '—'}</td>
          <td>{data ? quoteSources[data.source] ?? data.source : samples ? '暂无分时' : '正在读取…'}
            {data && <small className="comparison-source">{last ? <UtcTime value={last.asOf} /> : '此时段没有记录'}</small>}
          </td>
        </tr>;
      })}
    </DataTable>
    <p className="research-muted">最新价和日涨跌单独更新。图表只比较共同的分钟收盘价，最后一分钟的价格可能与正式日线收盘价不同。区间指标按各自计价币种计算，未换算汇率。最大回撤以此前的最高共同收盘价为基准。</p>
  </Panel>;
}

export function SessionView({ rows, chart }: { rows: ScreenerRow[]; chart: StockChart }) {
  const [query, setQuery] = useSearchParams();
  const clock = useMarketSession();
  const phase = chart === 'intraday' ? clock?.extended ?? 'regular' : chart;
  const stocks = rows.some(row => row.assetClass === 'equity');
  const crypto = rows.some(row => row.assetClass === 'crypto');
  const refresh = usePageRefresh<Item[] | null>(null, (current, signal) => refreshSessions(rows, current, signal),
    60_000, rows.map(row => row.instrumentId).join(','));
  const samples = refresh.data;
  const full = samples && compareSessions(rows, samples.map(item => item.data), phase);
  const failed = rows.filter((_, i) => samples?.[i].failed).map(row => row.symbol);
  const interval = crypto ? 5 : 1;
  const scope = phase + ':' + full?.dates[0];
  const range = useSessionWindow(full?.dates ?? [], interval, scope);
  const comparison = full && comparisonWindow(full, range.start);
  const reversals = comparison ? rows.flatMap(({ symbol, currency }, line) => {
    const data = samples?.[line].data;
    return data ? rapidReversals(data, comparison.dates, symbol, currency).map(item => ({ ...item, line })) : [];
  }) : [];

  function switchPhase(value: Phase) {
    if (value === chart) return;
    const next = new URLSearchParams(query);
    next.set('chart', value);
    setQuery(next, { preventScrollReset: true, replace: true });
  }

  return <div className="research-stack comparison">
    <Panel title="分时累计涨跌幅" action={stocks && <div className="segmented-control" role="group" aria-label="分时对比时段">
      {stockPhases.map(value => <button className="segmented-option" key={value} type="button"
        aria-pressed={phase === value} onClick={() => switchPhase(value)}>{phases[value]}</button>)}
    </div>}>
      <div className="research-meta comparison-meta">
        <span>{stocks ? '美股' + phases[phase] : 'UTC 日'}{stocks && crypto && ' 与加密资产'} · {interval} 分钟</span>
        {range.control}
        <button type="button" className="text-link comparison-refresh" disabled={!samples || refresh.retrying || refresh.paused}
          onClick={refresh.retry}><RefreshCw size={14} aria-hidden="true" />{refresh.retrying ? '正在刷新…' : '刷新分时'}</button>
      </div>
      {failed.length > 0 && <Notice tone="warning" announce="polite">
        {failed.join('、')} 的分时刷新失败。{comparison ? '保留上次可核对的共同区间。' : '可重试或调整标的。'}
      </Notice>}
      {!samples ? <p role="status">正在对齐分时数据…</p> : !comparison ?
        <StatePanel layout="compact" title="没有足够的共同分时点"
          description="至少需要两个时刻，所有标的在该时刻都有已完成的分时收盘价。请切换时段、稍后刷新或调整标的。" /> :
        <>
          <SessionRange dates={comparison.dates} />
          <ReturnPlot key={scope + ':' + range.minutes} {...comparison} interval={interval} reversals={reversals} />
          <p className="comparison-hint">以首个共同收盘点为基准，每分钟更新。点选图例突出走势，点击图表或按回车固定读数，Esc 返回区间末点。</p>
        </>}
    </Panel>
    <DashboardQuotes enabled>
      <SessionRows rows={rows} samples={samples} comparison={comparison} phase={phase} />
    </DashboardQuotes>
  </div>;
}

export function SessionComparison({ rows, chart, initial, archive }: {
  rows: ScreenerRow[]; chart: StockChart; initial: Awaited<ReturnType<typeof loadScreener>>['mode']; archive?: string;
}) {
  const [query] = useSearchParams();
  const filters = new URLSearchParams(query);
  filters.delete('chart');
  const mode = useQuoteMode(initial);
  const display = useQuoteDisplay();
  const valid = rows.length > 0 && !rows.some(row => row.source === 'demo');
  return <>
    <PageHeading title="分时对比" description="按相同 UTC 时刻对齐已收盘的分钟数据。">
      <Link className="research-ghost-link" to={'/screener?' + filters}>调整标的</Link>
      {archive && <Link className="secondary-button" to={archive}>日线对比</Link>}
    </PageHeading>
    {mode.notice}
    {!mode.live ? !mode.notice && <StatePanel title="分时对比需要真实行情" description="可打开原有日线对比，或在系统设置中检查行情来源。" />
      : !display ? <QuoteDisplayNotice />
      : !valid ? <StatePanel title="请选择 2–4 个真实行情标的" description="点击「调整标的」重新选择。" />
      : <SessionView key={rows.map(row => row.instrumentId).join(',')} rows={rows} chart={chart} />}
  </>;
}
