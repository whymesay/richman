import { useState } from 'react';
import type { KeyboardEvent, PointerEvent } from 'react';
import { Link, useLoaderData, useSearchParams } from 'react-router';
import { BrandIcon } from '../shared/brand-icon';
import { FixtureBadge, UtcTime } from '../shared/display';
import { PageHeading } from '../shared/page-heading';
import { StatePanel } from '../shared/states';
import { Notice } from '../shared/surfaces';
import { stockPath } from '../stocks/contract';
import type { loadScreener } from './api';
import type { Comparison } from './comparison';
import { compareCloses, comparisonIds, comparisonLimit, comparisonProblem, periods } from './comparison';
import { correlationPath, reportPath } from './researchActions';
import { DataTable, EvidenceLinks, Panel, formatNumber, signed, sourceLabel } from './ui';
import './comparison.css';

function chartScale(series: Comparison['series']) {
  const values = series.flatMap((line) => line.changes);
  const low = Math.min(...values);
  const high = Math.max(...values);
  const interval = (high - low || 2) / 5;
  const magnitude = 10 ** Math.floor(Math.log10(interval));
  const step = ([1, 2, 2.5, 5].find((factor) => factor * magnitude >= interval) ?? 10) * magnitude;
  const first = high === low ? -2 : Math.floor(low / step);
  const last = high === low ? 2 : Math.ceil(high / step);
  const y = (value: number) => (last - value / step) / (last - first) * 100;
  const ticks = Array.from({ length: last - first + 1 }, (_, i) => Number(((first + i) * step).toPrecision(4)));
  return { y, ticks };
}

function ReturnPlot({ dates, series }: Comparison) {
  const last = dates.length - 1;
  const [cursor, setCursor] = useState(last);
  const [highlight, setHighlight] = useState<number>();
  const { ticks, y } = chartScale(series);
  const x = (index: number) => 100 * index / last;
  const dateTicks = Array.from({ length: Math.min(6, dates.length) }, (_, i) => Math.round(i * last / Math.min(5, last)));
  const valueText = [dates[cursor], ...series.map(({ row, changes }) => `${row.symbol} ${signed(changes[cursor])}`)].join('，');

  function inspect(event: PointerEvent<HTMLDivElement>) {
    const { left, width } = event.currentTarget.getBoundingClientRect();
    setCursor(Math.min(last, Math.max(0, Math.round((event.clientX - left) / width * last))));
  }

  function step(event: KeyboardEvent<HTMLDivElement>) {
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
    <div className="comparison-readout">
      <div className="comparison-date">
        <span>{cursor === last ? '区间末日' : '查看日期'}</span>
        <time dateTime={dates[cursor]}>{dates[cursor]}</time>
      </div>
      {series.map(({ row, changes, prices }, i) => <button className="comparison-legend" type="button" key={row.instrumentId}
        data-line={i} aria-pressed={highlight === i} aria-label={`突出显示 ${row.symbol}`}
        onClick={() => setHighlight(highlight === i ? undefined : i)}>
        <strong><span className="comparison-key" aria-hidden="true" />{row.symbol}</strong>
        <b>{signed(changes[cursor])}</b>
        <span>{formatNumber(prices[cursor])} {row.currency}</span>
      </button>)}
    </div>
    <div className="comparison-plot" tabIndex={0} role="slider" aria-label="查看共同日期的涨跌幅"
      aria-valuemin={0} aria-valuemax={last} aria-valuenow={cursor} aria-valuetext={valueText}
      onKeyDown={step} onBlur={() => setCursor(last)}
      onPointerDown={inspect} onPointerMove={inspect}
      onPointerLeave={(event) => { if (event.pointerType === 'mouse') setCursor(last); }}>
      {ticks.map((tick) => <div key={tick} aria-hidden="true" className="comparison-grid" data-zero={tick === 0}
        style={{ top: `${y(tick)}%` }}><span>{tick > 0 ? '+' : ''}{tick}%</span></div>)}
      {dateTicks.map((index) => <time key={index} className="comparison-tick" aria-hidden="true"
        data-end={index === last} data-start={index === 0} dateTime={dates[index]}
        style={{ left: `${x(index)}%` }}>{dates[index].slice(5)}</time>)}
      <svg viewBox="0 0 100 100" preserveAspectRatio="none" aria-hidden="true">
        {series.map(({ row, changes }, i) => <polyline key={row.instrumentId} data-line={i}
          opacity={highlight === undefined || highlight === i ? 1 : .16} vectorEffect="non-scaling-stroke"
          points={changes.map((value, index) => `${x(index)},${y(value)}`).join(' ')} />)}
      </svg>
      <div className="comparison-guide" aria-hidden="true" style={{ left: `${x(cursor)}%` }}>
        {series.map(({ row, changes }, i) => <span key={row.instrumentId} data-line={i}
          hidden={highlight !== undefined && highlight !== i} style={{ top: `${y(changes[cursor])}%` }} />)}
      </div>
    </div>
  </>;
}

function ComparisonTable({ comparison: { series, dates }, reportId }: { comparison: Comparison; reportId: string }) {
  return <Panel title="区间表现" action={<span className="research-muted">{dates[0]} 至 {dates.at(-1)}</span>}>
    <DataTable caption="区间表现" labels={['标的', '期初收盘', '期末收盘', '区间涨跌', '最大回撤', '归档日线与来源', '收盘证据']}
      numericColumns={[1, 2, 3, 4]} stickyFirst>
      {series.map(({ row, prices, changes, drawdown }, i) => {
        const end = changes.at(-1)!;
        return <tr key={row.instrumentId} data-line={i}>
          <th scope="row"><span className="comparison-key" aria-hidden="true" />
            <Link className="text-link" to={stockPath(row.instrumentId)}>{row.symbol}</Link>
            <small className="comparison-currency">{row.currency}</small>
          </th>
          <td className="table-number">{formatNumber(prices[0])}</td>
          <td className="table-number">{formatNumber(prices.at(-1))}</td>
          <td className="table-number"><span className="research-delta"
            data-direction={end > 0 ? 'up' : end < 0 ? 'down' : undefined}>{signed(end)}</span></td>
          <td className="table-number">{signed(drawdown)}</td>
          <td><time dateTime={row.sessionDate!}>{row.sessionDate}</time>
            <small className="comparison-source">{row.source === 'demo' ? <FixtureBadge /> : row.source && (sourceLabel[row.source] ?? row.source)}
              <span data-state={row.status}>{sourceLabel[row.status]}</span></small></td>
          <td>{row.evidenceId ? <EvidenceLinks ids={[row.evidenceId]} reportId={reportId} /> : '—'}</td>
        </tr>;
      })}
    </DataTable>
    <details className="research-details comparison-samples"><summary>逐日收盘价与累计涨跌幅</summary>
      <DataTable caption="共同日期的收盘价与累计涨跌幅" stickyFirst
        labels={['共同日期', ...series.map(({ row }) => `${row.symbol} · ${row.currency}`)]}
        numericColumns={series.map((_, i) => i + 1)}>
        {dates.map((date, index) => <tr key={date}>
          <th scope="row"><time dateTime={date}>{date}</time></th>
          {series.map(({ row, prices, changes }) => <td className="table-number" key={row.instrumentId}>
            {formatNumber(prices[index])} <span className="research-muted">({signed(changes[index])})</span>
          </td>)}
        </tr>)}
      </DataTable>
    </details>
    <details className="research-details"><summary>计算口径与证据</summary>
      <p className="research-muted">每个标的最多读取 100 条连续完整日线，按共同日期取最近的区间。美股按交易日，加密货币按 UTC 日期，收盘时刻可能不同。1 期为相邻两个共同日期之间的区间。</p>
      <p className="research-muted">涨跌幅以期初收盘为基准，按各自计价币种计算，未做汇率换算。最大回撤取共同日期收盘价相对区间内此前最高收盘价的最大跌幅，以负值表示。证据对应各标的归档日线截止日，该日期可能晚于区间末日。</p>
    </details>
  </Panel>;
}

export function ComparisonPage() {
  const { rows, reportId, reportCreatedAt } = useLoaderData<typeof loadScreener>();
  const [query, setQuery] = useSearchParams();
  const ids = comparisonIds(query);
  const catalog = new Map(rows.map((row) => [row.instrumentId, row]));
  const selected = ids.flatMap((id) => catalog.get(id) ?? []);
  const period = periods.find((value) => String(value) === query.get('range')) ?? 20;
  const invalid = !reportId || ids.length !== selected.length || ids.length < 2 || ids.length > comparisonLimit;
  const problem = invalid ? '请选择同一份报告中的 2–4 个标的' : comparisonProblem(selected);
  const comparison = problem ? null : compareCloses(selected, period);
  const stale = selected.filter((row) => row.status === 'stale');

  function switchPeriod(value: number) {
    const next = new URLSearchParams(query);
    next.set('range', String(value));
    setQuery(next, { preventScrollReset: true, replace: true });
  }

  return <>
    <PageHeading title="走势对比" description="按共同日期对齐，比较各标的相对期初收盘的涨跌幅。">
      <Link className="research-ghost-link" to={`/screener?${query}`}>调整标的</Link>
      {reportId && <Link className="research-ghost-link" to={reportPath(reportId)}>查看原报告</Link>}
      {comparison && selected.length === 2 && <Link className="research-primary" to={correlationPath(ids[0], ids[1])}>
        <BrandIcon name="workspace" />研究相关性
      </Link>}
    </PageHeading>
    {!comparison || !reportId ?
      <StatePanel title={problem ?? '没有足够的共同日期'} description="点击「调整标的」重新选择。所选标的至少需要两个共同的收盘日期。" /> :
      <div className="research-stack comparison">
        <Panel title="累计涨跌幅" action={<div className="segmented-control" role="group" aria-label="对比区间">
          {periods.map((value) => <button className="segmented-option" key={value} type="button"
            aria-pressed={value === period} onClick={() => switchPeriod(value)}>{value} 期</button>)}
        </div>}>
          <div className="research-meta comparison-meta">
            <span>{comparison.dates[0]} 至 {comparison.dates.at(-1)} · {comparison.dates.length - 1} 期</span>
            {selected[0].source === 'demo' && <FixtureBadge />}
            <span>报告 <UtcTime value={reportCreatedAt} /></span>
          </div>
          {comparison.available < period && <Notice tone="warning" announce="polite">
            共同日线不足 {period} 期，已显示全部 {comparison.available} 期。
          </Notice>}
          {stale.length > 0 && <Notice tone="warning">{stale.map((row) => row.symbol).join('、')} 的归档行情已过期。</Notice>}
          <ReturnPlot key={`${reportId}-${ids.join(',')}-${period}`} {...comparison} />
          <p className="comparison-hint">点选图例突出单条走势。轻触图表、移动指针或按左右键查看逐日数据。</p>
        </Panel>
        <ComparisonTable comparison={comparison} reportId={reportId} />
      </div>}
  </>;
}
