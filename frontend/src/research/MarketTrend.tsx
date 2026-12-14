import { useEffect, useId, useState } from 'react';
import { ArrowUpRight, ChartCandlestick, ChartSpline, ChevronDown, Columns2, Maximize2, Minimize2 } from 'lucide-react';
import { Link } from 'react-router';
import { AssetIcon, instrumentNames } from '../shared/AssetIcon';
import { StatePanel } from '../shared/states';
import { stockPath } from '../stocks/contract';
import { readChart, readScreener } from './api';
import { comparisonPath } from './comparison';
import type { ArchivedChart, ScreenerRow } from './contract';
import { SeriesPlot } from './SeriesPlot';
import type { View } from './SeriesPlot';
import { sourceLabel } from './ui';
import './market-trend.css';

// The card series and chart must always come from the displayed report.
export function useReportTrends(reportId: string | null) {
  const [rows, setRows] = useState<ScreenerRow[]>();
  const [attempt, setAttempt] = useState(0);
  const [failed, setFailed] = useState(false);
  useEffect(() => {
    if (!reportId) return;
    const request = new AbortController();
    readScreener(reportId, { signal: request.signal }).then(result => {
      if (request.signal.aborted) return;
      setRows(result.reportId === reportId ? result.rows.filter(row => row.closeHistory.length > 1) : []);
    }).catch(() => {
      if (!request.signal.aborted) setFailed(true);
    });
    return () => request.abort();
  }, [reportId, attempt]);
  return { rows, failed, retry: () => { setFailed(false); setAttempt(attempt + 1); } };
}

function useArchivedBars(reportId: string, row?: ScreenerRow) {
  const [chart, setChart] = useState<ArchivedChart>();
  const [failed, setFailed] = useState(false);
  const [attempt, setAttempt] = useState(0);
  useEffect(() => {
    if (!row) return;
    const request = new AbortController();
    setFailed(false);
    readChart(reportId, row.instrumentId, request.signal).then(result => {
      if (request.signal.aborted) return;
      const tail = result.bars.slice(-row.closeHistory.length);
      if (result.reportId !== reportId || result.instrumentId !== row.instrumentId || row.source !== result.source ||
          row.closeHistory.length !== tail.length || tail.some((bar, i) =>
            bar.sessionDate !== row.closeHistory[i].sessionDate || bar.close !== row.closeHistory[i].close ||
            !(bar.low <= bar.open && bar.open <= bar.high && bar.low <= bar.close && bar.close <= bar.high))) {
        setFailed(true);
        return;
      }
      setChart(result);
    }).catch(() => {
      if (!request.signal.aborted) setFailed(true);
    });
    return () => request.abort();
  }, [reportId, row, attempt]);
  const bars = chart && chart.reportId === reportId && chart.instrumentId === row?.instrumentId ? chart.bars : undefined;
  return { bars, failed, retry: () => setAttempt(value => value + 1) };
}

export function MarketTrend({ reportId, rows, failed, retry }: ReturnType<typeof useReportTrends> & { reportId: string }) {
  const [instrument, setInstrument] = useState('XNAS:QQQ');
  const [requestedDays, setPeriod] = useState(120);
  const [view, setView] = useState<View>('line');
  const [expanded, setExpanded] = useState(false);
  const row = rows?.find(item => item.instrumentId === instrument) ?? rows?.[0];
  const archive = useArchivedBars(reportId, row);
  const headingId = useId();
  if (rows && !rows.length) return null;
  const series = archive.bars ?? row?.closeHistory ?? [];
  const period = (archive.bars || archive.failed) && requestedDays >= series.length ? 251 : requestedDays;
  const bars = series.slice(-period - 1);
  const compareWith = rows?.filter(item => row && item.instrumentId !== row.instrumentId &&
    item.currency === row.currency && (row.source === 'demo') === (item.source === 'demo'));
  const benchmark = compareWith?.find(item => item.instrumentId === row?.benchmarkId) ??
    compareWith?.find(item => item.assetClass === row?.assetClass) ?? compareWith?.[0];
  const available = [5, 20, 60, 120, 251];
  const full = Boolean(archive.bars);
  const expandText = expanded ? '还原图表' : '展开图表';

  return <section className="research-panel market-trend" data-expanded={expanded} aria-labelledby={headingId}
    onKeyDown={event => { if (event.key === 'Escape' && !event.defaultPrevented) setExpanded(false); }}>
    <h2 className="sr-only" id={headingId}>行情走势</h2>
    {failed ? <StatePanel layout="compact" kind="error" title="暂时无法读取归档日线"
      actions={<button type="button" className="button-quiet" onClick={retry}>重新加载走势</button>} /> :
      row ? <>
        <div className="trend-heading">
          <label className="ui-select-trigger trend-choice">
            <AssetIcon symbol={row.symbol} size={32} />
            <strong>{row.symbol}</strong><ChevronDown size={16} aria-hidden="true" />
            <select aria-label="走势标的" value={row.instrumentId} onChange={event => setInstrument(event.target.value)}>
              {rows?.map(item => <option key={item.instrumentId} value={item.instrumentId}>
                {item.symbol} · {instrumentNames[item.symbol] ?? item.name}
              </option>)}
            </select>
          </label>
          <span className="trend-name">{instrumentNames[row.symbol] ?? row.name}</span>
          <div className="trend-controls">
            <div role="group" aria-label="图表类型" className="trend-types">
              <button type="button" className="icon-control" aria-label="折线图" title="折线图" aria-pressed={view === 'line' || !full}
                onClick={() => setView('line')}><ChartSpline size={17} aria-hidden="true" /></button>
              <button type="button" className="icon-control" aria-label="K 线图" title={full ? 'K 线图' : '需要完整日线'}
                aria-pressed={view === 'candles' && full} disabled={!full}
                onClick={() => setView('candles')}><ChartCandlestick size={17} aria-hidden="true" /></button>
            </div>
            {benchmark && <Link className="icon-control trend-compare" title={`与 ${benchmark.symbol} 对比`}
              aria-label={`对比 ${row.symbol} 与 ${benchmark.symbol}`} to={comparisonPath(reportId, [row.instrumentId, benchmark.instrumentId])}>
              <Columns2 size={17} aria-hidden="true" />
            </Link>}
            <button type="button" className="icon-control" title={expandText} aria-label={expandText}
              aria-pressed={expanded} onClick={() => setExpanded(!expanded)}>
              {expanded ? <Minimize2 size={16} aria-hidden="true" /> : <Maximize2 size={16} aria-hidden="true" />}
            </button>
          </div>
        </div>
        <div className="trend-ranges" role="group" aria-label="走势区间">
          {available.map(days => <button key={days} type="button" aria-pressed={period === days}
            disabled={days !== 251 && days >= series.length && (full || archive.failed)}
            onClick={() => setPeriod(days)}>{days === 251 ? '全部' : `${days}日`}</button>)}
        </div>
        <SeriesPlot key={`${row.instrumentId}:${period}:${bars.length}`}
          metric={{ kind: 'price', symbol: row.symbol, currency: row.currency }} bars={bars} view={full ? view : 'line'} />
        <div className="trend-caption">
          <span>{row.source && <>{sourceLabel[row.source] ?? row.source} · </>}
            {row.status !== 'fresh' && <span className="trend-stale">{sourceLabel[row.status]} · </span>}
            {series.length <= period && period !== 251 && '仅有 '}{bars.length - 1}
            {row.assetClass === 'crypto' ? ' 个完整 UTC 日' : ' 个交易日'}
            {archive.failed && <button type="button" className="text-link" onClick={archive.retry}>重试完整日线</button>}
          </span>
          <Link className="text-link" to={stockPath(row.instrumentId)}>查看日 K<ArrowUpRight size={14} aria-hidden="true" /></Link>
        </div>
      </> : <p className="research-muted" role="status">正在加载归档日线…</p>}
  </section>;
}
