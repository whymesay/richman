import { X } from 'lucide-react';
import { useSearchParams } from 'react-router';
import { instrumentNames } from '../shared/AssetIcon';
import { useQuoteDisplay, QuoteDisplayNotice } from '../shared/QuoteDisplay';
import { StatePanel } from '../shared/states';
import { compareCloses, comparisonIds, comparisonLimit, comparisonProblem } from '../research/comparison';
import { DailyComparison } from '../research/DailyComparison';
import { SessionView } from '../research/SessionComparison';
import { MarketRefresh } from '../research/MarketRefresh';
import { BoardDailyLookup } from './BoardDailyLookup';
import type { BoardRefresh } from './BoardDailyLookup';
import { chartParam } from './contract';

const ranges = [5, 20];

export function BoardComparison({ refresh }: { refresh: BoardRefresh }) {
  const [query, setQuery] = useSearchParams();
  const display = useQuoteDisplay();
  const board = refresh.data;
  const live = board.dataMode === 'live';
  const all = new Map(board.rows.map(row => [row.instrumentId, row]));
  const ids = comparisonIds(query.get('compare'));
  const rows = ids.flatMap(id => all.get(id) ?? []);
  const range = query.get('range') === '5' ? 5 : 20;
  const chart = live && chartParam(query);
  const showSession = chart && display;
  function options(current?: string) {
    return board.rows.filter(row => row.instrumentId === current || !ids.includes(row.instrumentId))
      .map(row => <option key={row.instrumentId} value={row.instrumentId}>
        {row.symbol} · {instrumentNames[row.symbol] ?? row.name}
      </option>);
  }

  function change(key: string, value: string) {
    const next = new URLSearchParams(query);
    if (value) next.set(key, value);
    else next.delete(key);
    setQuery(next, { replace: true, preventScrollReset: true });
  }
  function select(index: number, id?: string) {
    const next = [...ids];
    if (id) next[index] = id;
    else next.splice(index, 1);
    change('compare', next.join(','));
  }
  if (rows.length !== ids.length || ids.length < 2 || ids.length > comparisonLimit) {
    return <StatePanel layout="panel" title="所选标的不适用于此市场" description="请选择本市场的 2–4 个不同标的。"
      actions={board.rows.length >= 2 && <button className="secondary-button" type="button"
        onClick={() => change('compare', board.rows.slice(0, 2).map(row => row.instrumentId).join(','))}>重新选择</button>} />;
  }
  const problem = !showSession && comparisonProblem(rows);
  const comparison = !showSession && !problem && compareCloses(rows, range);
  const key = ids.join(',');
  return <div className="md-comparison">
    <div className="md-compare-options" role="group" aria-label="选择对比标的">
      {rows.map((row, i) => <div key={i}>
        <select className="field-control" aria-label={'对比标的 ' + (i + 1)} value={row.instrumentId}
          onChange={event => select(i, event.target.value)}>
          {options(row.instrumentId)}
        </select>
        {rows.length > 2 && <button type="button" className="icon-control" title={'移除 ' + row.symbol}
          aria-label={'移除 ' + row.symbol} onClick={() => select(i)}><X size={15} aria-hidden /></button>}
      </div>)}
      {rows.length < Math.min(comparisonLimit, board.rows.length) &&
        <select aria-label="添加对比标的" className="field-control" value=""
          onChange={event => select(ids.length, event.target.value)}>
          <option disabled value="">＋ 添加标的</option>
          {options()}
        </select>}
    </div>
    {live && !display && <QuoteDisplayNotice />}
    {live && <div className="md-compare-tools">
      {display && <div className="segmented-control" role="group" aria-label="对比周期">
        <button type="button" className="segmented-option" aria-pressed={!chart} onClick={() => change('chart', '')}>日线对比</button>
        <button type="button" className="segmented-option" aria-pressed={!!chart}
          onClick={() => change('chart', chart || 'intraday')}>分时对比</button>
      </div>}
      {!showSession && <>
        <BoardDailyLookup key={key} rows={rows} refresh={refresh} />
        <MarketRefresh action="重新读取日线" subject="所选日线" refresh={refresh} iconOnly />
      </>}
    </div>}
    {chart && showSession ? <SessionView key={key} rows={rows} chart={chart} /> : comparison
      ? <DailyComparison comparison={comparison} period={range} periods={ranges} switchPeriod={n => change('range', String(n))} />
      : <StatePanel layout="panel" title={problem || '没有足够的共同收盘日期'}
        description="至少需要两个共同收盘日期。请补齐日线或调整对比标的。" />}
  </div>;
}
