import { useState } from 'react';
import type { KeyboardEvent, PointerEvent } from 'react';
import { Notice } from '../shared/surfaces';
import type { Backtest, EquityPoint } from './contract';
import { DataTable, labelSymbol, ratio, signed } from './ui';
import './comparison.css';
import './strategy.css';

const groups = [
  ['full', '全期'], ['inSample', '样本内'], ['outOfSample', '样本外'],
] as const;
type Group = (typeof groups)[number][0];
const lines = ['strategy', 'benchmark'] as const;
const nav = (value: number) => value.toFixed(4);

function EquityCurve({ points, symbol }: { points: EquityPoint[]; symbol: string }) {
  const last = points.length - 1;
  const [cursor, setCursor] = useState(last);
  const point = points[cursor];
  const values = points.flatMap(({ strategy, benchmark }) => [strategy, benchmark]);
  const low = Math.min(1, ...values);
  const high = Math.max(1, ...values);
  const step = Math.max((high - low) / 4, .0001);
  const x = (index: number) => 100 * index / last;
  const y = (value: number) => 100 - (value - low) / step * 25;
  const labels = { strategy: '策略', benchmark: `${symbol} 买入持有` };
  const dates = [0, Math.round(last / 2), last];
  const guide = `${point.sessionDate}，策略净值 ${nav(point.strategy)}，基准净值 ${nav(point.benchmark)}，策略回撤 ${ratio(point.drawdownRatio)}`;

  function inspect(event: PointerEvent<HTMLDivElement>) {
    const { left, width } = event.currentTarget.getBoundingClientRect();
    setCursor(Math.min(last, Math.max(0, Math.round((event.clientX - left) / width * last))));
  }

  function stepCursor(event: KeyboardEvent<HTMLDivElement>) {
    switch (event.key) {
      case 'ArrowLeft': case 'ArrowDown': setCursor(Math.max(0, cursor - 1)); break;
      case 'ArrowRight': case 'ArrowUp': setCursor(Math.min(last, cursor + 1)); break;
      case 'Home': setCursor(0); break;
      case 'End': case 'Escape': setCursor(last); break;
      default: return;
    }
    event.preventDefault();
  }

  return <>
    <div className="comparison-readout strategy-readout">
      <time dateTime={point.sessionDate}>{point.sessionDate}</time>
      {lines.map((line, index) => <span key={line} data-line={index}>
        <i className="comparison-key" aria-hidden="true" />{labels[line]} <b>{nav(point[line])}</b>
      </span>)}
      <span>策略回撤 <b>{ratio(point.drawdownRatio)}</b></span>
    </div>
    <div className="comparison-plot strategy-plot" tabIndex={0} role="slider" aria-label="查看逐日策略与基准净值"
      aria-valuemin={0} aria-valuemax={last} aria-valuenow={cursor} aria-valuetext={guide}
      onKeyDown={stepCursor} onBlur={() => setCursor(last)} onPointerDown={inspect} onPointerMove={inspect}
      onPointerLeave={(event) => { if (event.pointerType === 'mouse') setCursor(last); }}>
      {[0, 1, 2, 3, 4].map((i) => <div className="comparison-grid" aria-hidden="true" key={i}
        style={{ top: `${100 - i * 25}%` }}><span>{(low + i * step).toFixed(step < .001 ? 4 : 3)}</span></div>)}
      {dates.map((i) => <time key={i} className="comparison-tick" aria-hidden="true" data-start={i === 0} data-end={i === last}
        dateTime={points[i].sessionDate} style={{ left: `${x(i)}%` }}>{points[i].sessionDate.slice(5)}</time>)}
      <svg viewBox="0 0 100 100" preserveAspectRatio="none" aria-hidden="true">
        {lines.map((line, i) => <polyline key={line} data-line={i} vectorEffect="non-scaling-stroke"
          strokeDasharray={line === 'benchmark' ? '5 5' : undefined}
          points={points.map((row, index) => `${x(index)},${y(row[line])}`).join(' ')} />)}
      </svg>
      <div className="comparison-guide" aria-hidden="true" style={{ left: `${x(cursor)}%` }}>
        {lines.map((line, index) => <span key={line} data-line={index} style={{ top: `${y(point[line])}%` }} />)}
      </div>
    </div>
    <p className="comparison-hint">实线为策略，虚线为同期买入持有。轻触图表或按左右键查看逐日净值。</p>
  </>;
}

export function StrategyResult({ replay }: { replay: Backtest }) {
  const [period, setPeriod] = useState<Group>('full');
  const { strategy } = replay;
  const current = strategy[period];
  const symbol = labelSymbol(replay.instrumentId);
  const samples = new Map(replay.samples.map((sample) => [sample.signalDate, sample]));
  const out = strategy.outOfSample;
  return <section className="comparison strategy-result" aria-label="策略回测结果">
    <div className="research-row-title">
      <h3>策略净值与基准</h3>
      <div className="segmented-control" role="group" aria-label="净值区间">
        {groups.map(([key, name]) => <button type="button" className="segmented-option" key={key}
          onClick={() => setPeriod(key)} aria-pressed={period === key}>{name}</button>)}
      </div>
    </div>
    <p className="research-meta">{current.startDate && current.endDate ? `${current.startDate} 至 ${current.endDate} · ` : ''}
      {strategy.pointInTimeOnly ? '仅时点归档' : '时点归档与回溯'} · 成交 {current.tradeCount} 笔 · 跳过重叠信号 {current.overlapCount} 个</p>
    {current.equityCurve.length ? <>
      <dl className="research-metrics">
        <div><dt>策略净收益</dt><dd>{ratio(current.netReturnRatio)}</dd></div>
        <div><dt>策略最大回撤</dt><dd>{ratio(current.maxDrawdownRatio)}</dd></div>
        <div><dt>买入持有净收益</dt><dd>{ratio(current.benchmarkReturnRatio)}</dd></div>
        <div><dt>净超额</dt><dd>{signed(current.excessReturnRatio === null ? null : current.excessReturnRatio * 100, 'pp')}</dd></div>
      </dl>
      <EquityCurve key={period} points={current.equityCurve} symbol={symbol} />
      {current.depletedOn && <Notice tone="warning">策略净值于 {current.depletedOn} 归零，此后停止开仓。</Notice>}
      <details className="research-details comparison-samples">
        <summary>逐日净值与入场信号</summary>
        <DataTable caption="逐日净值与入场信号" labels={['日期', '策略净值', '基准净值', '策略回撤', '入场信号']} stickyFirst numericColumns={[1, 2, 3]}>
          {current.equityCurve.map((point) => {
            const entry = point.entrySignalDate && samples.get(point.entrySignalDate);
            return <tr key={point.sessionDate}><th scope="row">{point.sessionDate}</th>
              <td className="table-number">{nav(point.strategy)}</td><td className="table-number">{nav(point.benchmark)}</td>
              <td className="table-number">{ratio(point.drawdownRatio)}</td>
              <td>{entry ? `${entry.signalDate} · ${entry.direction === 'bullish' ? '看涨' : '看跌'} · ${entry.retrospective ? '回溯' : '时点归档'}` : '—'}</td>
            </tr>;
          })}
        </DataTable>
      </details>
    </> : <Notice>{strategy.pointInTimeOnly ? '该区间缺少可在入场前确认的时点归档信号。可切换信号范围，查看含回溯样本的估算。'
      : '该区间没有完整的交易窗口。请检查日期，或缩短连续同向天数和观察期限。'}</Notice>}
    <h3>按时间验证</h3>
    {strategy.splitDate && <p className="research-muted">样本内截至 {strategy.splitDate}。分段回测剔除 {strategy.crossingCount} 个跨界信号，每段独立从净值 1 开始。</p>}
    <DataTable caption="策略分段表现" stickyFirst numericColumns={[1, 2, 3, 4, 5, 6, 7]}
      labels={['区间', '成交', '其中回溯', '策略净收益', '最大回撤', '基准净收益', '基准最大回撤', '净超额']}>
      {groups.map(([key, name]) => {
        const row = strategy[key];
        return <tr key={key}><th scope="row">{name}</th>
          <td className="table-number">{row.tradeCount}</td><td className="table-number">{row.retrospectiveCount}</td>
          <td className="table-number">{ratio(row.netReturnRatio)}</td><td className="table-number">{ratio(row.maxDrawdownRatio)}</td>
          <td className="table-number">{ratio(row.benchmarkReturnRatio)}</td><td className="table-number">{ratio(row.benchmarkMaxDrawdownRatio)}</td>
          <td className="table-number">{signed(row.excessReturnRatio === null ? null : row.excessReturnRatio * 100, 'pp')}</td></tr>;
      })}
    </DataTable>
    {out.retrospectiveCount > 0 && <Notice tone="warning">样本外 {out.tradeCount} 笔交易中有 {out.retrospectiveCount} 笔依赖事后重建，无法确认当时可知。选择「仅时点归档」可排除这些交易。</Notice>}
    {!out.tradeCount && period !== 'outOfSample' && <Notice>样本外暂无完整交易，无法验证该规则。</Notice>}
    <details className="research-details"><summary>净值、回撤与时间切分的计算方式</summary>
      <p className="research-muted">每笔以入场前净值为名义本金，按方向持有固定数量。持仓期间忽略其他入场信号，可在同一收盘先平仓再开仓。空仓现金不计息。</p>
      <p className="research-muted">策略与基准都按每边成交金额扣费。基准从区间首日收盘买入 {symbol}，末日收盘卖出。超额为策略净收益减去基准净收益。</p>
      <p className="research-muted">按可用日线收盘价估值，初始净值为 1。最大回撤取相对历史净值峰值的最大跌幅，显示为负数。净值最低按 0 计，归零后停止交易。</p>
      <p className="research-muted">全期连续执行。两段验证使用相同参数，信号回看、入场和离场都必须落在对应区间。手动反复调整参数会削弱样本外验证的独立性。</p>
    </details>
  </section>;
}
