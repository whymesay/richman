import { useMemo, useState } from 'react';
import { FixtureBadge } from '../shared/display';
import { formatChange, formatPrice } from '../shared/price';
import { TableFrame } from '../shared/surfaces';
import { directionLabels, SignalBadge } from './EquitySignal';
import type { DirectionReview, DirectionSample, EquityDirection, Overview } from './contract';
import { middle, reviewStarts } from './sampling';
import type { SignalGroup } from './sampling';

type Inspect = (date: string, source: HTMLButtonElement) => void;
function excess(sample: DirectionSample) {
  return sample.benchmarkReturnPct == null ? '—' :
    formatChange(sample.returnPct - sample.benchmarkReturnPct).replace('%', ' pp');
}

function Distribution({ samples, onInspect }: { samples: DirectionSample[]; onInspect: Inspect }) {
  const max = Math.max(...samples.map(sample => Math.abs(sample.returnPct)), .001);
  const [date, setDate] = useState<string>();
  const selected = samples.find(row => row.signalDate === date) ?? samples.at(-1)!;
  return <div className="eq-distribution">
    <div className="eq-bars" role="group" aria-label="样本涨跌，按信号日期从早到晚">
      {samples.map(({ signalDate, returnPct }) => <button key={signalDate} type="button"
        aria-pressed={signalDate === selected.signalDate} aria-label={signalDate + ' 信号，后续 ' + formatChange(returnPct)}
        onPointerEnter={() => setDate(signalDate)} onFocus={() => setDate(signalDate)} onClick={() => setDate(signalDate)}>
        <i data-tone={returnPct < 0 ? 'negative' : returnPct > 0 ? 'positive' : undefined}
          style={{ height: Math.max(.8, Math.abs(returnPct) / max * 46) + '%' }} />
      </button>)}
    </div>
    <div className="eq-line eq-sample">
      <SignalBadge direction={selected.direction} />
      <button type="button" className="text-link" onClick={event => onInspect(selected.signalDate, event.currentTarget)}>
        {selected.signalDate} 日 K ↗
      </button>
      <span>{selected.entryDate} 开盘 {formatPrice(selected.entryOpen)} → {selected.endDate} 收盘 {formatPrice(selected.endClose)}</span>
      <strong>{formatChange(selected.returnPct)}</strong>
      {selected.benchmarkReturnPct != null && <span>较 SPY {excess(selected)}</span>}
      <span>区间最低 {formatChange(selected.lowPct)} · 最高 {formatChange(selected.highPct)}</span>
    </div>
  </div>;
}

const groups = { ...directionLabels, all: '全部' };

function StartCheck({ overview, review, group, onInspect }: {
  overview: Overview; review: DirectionReview; group: SignalGroup; onInspect: Inspect;
}) {
  const check = useMemo(() => reviewStarts(overview, review, group), [overview, review, group]);
  const [index, select] = useState(0);
  const [expanded, toggle] = useState(false);
  if (!check) return null;
  const { starts, low, high, mixed, count } = check;
  const active = starts[index] ?? starts[0];
  const name = groups[group];
  return <details className="eq-starts" onToggle={event => toggle(event.currentTarget.open)}>
    <summary>换个取样起点 · {name}组中位数 {formatChange(low)} 至 {formatChange(high)}
      {mixed && <strong className="eq-caution"> 正负都有</strong>}</summary>
    {expanded && <>
      <p>从第 50 个收盘日开始，每次把起点推迟 1 个交易日，仍每 {review.horizon} 日检查一次。
        {count < starts.length && <>共 {starts.length} 个起点，其中 {count} 个有{name}样本。</>}
        每格显示样本段数和涨跌中位数。不同起点会覆盖相同交易日，样本量不能相加。</p>
      <div className="eq-median-grid" role="group" aria-label="按取样起点查看股价涨跌中位数">
        {starts.map(({ offset, date, selected, median }) =>
          <button type="button" key={date} data-move={Math.sign(median ?? 0)} aria-pressed={date === active.date}
            aria-label={date + ' 开始检查，' + name + '样本 ' + selected.length + ' 段，中位数 ' + formatChange(median)}
            onClick={() => select(offset)}>
            <span>{offset ? '+' + offset + '日' : '原起点'} · {selected.length}段</span><b>{formatChange(median)}</b>
          </button>)}
      </div>
      <div className="eq-line" aria-live="polite">
        <b>{active.date} 开始检查</b>
        <span>{name}样本 {active.selected.length} 段 · 中位数 {formatChange(active.median)}</span>
        {group !== 'all' && <span>同起点不筛方向 {formatChange(active.baseline)}</span>}
      </div>
      {!!active.selected.length && <div className="eq-window-list" role="group" aria-label="所选起点的信号日和区间涨跌">
        {active.selected.map(({ date, entry, end, move }) => <button key={date} type="button" className="text-link"
          onClick={event => onInspect(date, event.currentTarget)}
          title={entry.sessionDate + ' 开盘 ' + formatPrice(entry.open) + ' → ' + end.sessionDate + ' 收盘 ' + formatPrice(end.close)}>
          {date} ↗ <span>{formatChange(move)}</span>
        </button>)}
      </div>}
      <p>每段按信号次日开盘至期末收盘计算。选取信号日可核对当日趋势。改变起点只用于检查结果对取样的敏感度。</p>
    </>}
  </details>;
}

export function useReviewSelection(overview: Overview, direction?: EquityDirection) {
  const [selection, set] = useState<{ snapshot: string; horizon: number; group: SignalGroup }>();
  const { snapshotId: snapshot } = overview;
  const current = selection?.snapshot === snapshot ? selection : undefined;
  const reviews = overview.outlook?.reviews ?? [];
  const group = current?.group ?? direction ?? 'all';
  const review = reviews.find(item => item.horizon === (current?.horizon ?? 5)) ?? reviews[0];
  const samples = review?.samples.filter(row => group === 'all' || row.direction === group) ?? [];
  const caption = direction && review ? review.horizon + ' 日 · ' + groups[group] + '样本 ' + samples.length + ' 段' : '等待完整日线';
  return { review, reviews, samples, group, caption, select: (horizon: number, group: SignalGroup) => set({ snapshot, horizon, group }) };
}

export function HistoricalReview({ overview, selection, onInspect }: {
  overview: Overview; selection: ReturnType<typeof useReviewSelection>; onInspect: Inspect;
}) {
  const { review, reviews, samples, group, select } = selection;
  const demo = overview.marketMeta.source === 'demo';
  if (!review) return <p>暂无完整的后续日线，无法进行历史检验。</p>;
  const returns = samples.map(row => row.returnPct);
  const relative = samples.flatMap(row => row.benchmarkReturnPct == null ? [] : [row.returnPct - row.benchmarkReturnPct]);
  const up = samples.filter(row => row.returnPct > 0).length;
  const down = samples.filter(row => row.returnPct < 0).length;
  return <div className="eq-review">
    <div className="eq-line">
      <h3>信号出现后，股价怎么走？</h3>
      {demo && <FixtureBadge />}
      <div className="segmented-control" role="group" aria-label="检验期限">
        {reviews.map(item => <button key={item.horizon} className="segmented-option" type="button"
          aria-pressed={review === item} onClick={() => select(item.horizon, group)}>{item.horizon} 个交易日</button>)}
      </div>
      <div className="segmented-control" role="group" aria-label="历史方向">
        {(Object.keys(groups) as SignalGroup[]).map(key => <button key={key} className="segmented-option" type="button"
          aria-pressed={group === key} onClick={() => select(review.horizon, key)}>{groups[key]}</button>)}
      </div>
    </div>
    <dl className="eq-metrics eq-history-metrics">
      <div><dt>{groups[group]}样本</dt><dd>{samples.length} 段</dd>
        <small>上涨 {up} · 下跌 {down} · 持平 {samples.length - up - down}</small></div>
      <div><dt>{group === 'all' ? '全部样本' : groups[group] + '后'}股价涨跌中位数</dt><dd>{formatChange(middle(returns))}</dd>
        <small>{samples.length ? '区间 ' + formatChange(Math.min(...returns)) +
          ' 至 ' + formatChange(Math.max(...returns)) : '无完整样本'}</small></div>
      <div><dt>较 SPY 涨跌差中位数</dt><dd>{formatChange(middle(relative)).replace('%', ' pp')}</dd>
        <small>{relative.length ? '跑赢 ' + relative.filter(n => n > 0).length + ' / ' + relative.length + ' 段可比样本' : '缺少可比样本'}</small></div>
      <div><dt>不筛方向的中位数</dt><dd>{formatChange(review.medianPct)}</dd>
        <small>共 {review.samples.length} 段 · 上涨 {review.upCount} · 下跌 {review.downCount}</small></div>
    </dl>
    {!!samples.length && <Distribution key={review.horizon + group} samples={samples} onInspect={onInspect} />}
    <p>{samples.length < 10 && <strong className="eq-caution">同组不足 10 段，样本有限。 </strong>}
      {demo ? '这是合成行情演示。' : '按当前快照的拆股调整日线回放。'}
      从第 50 个连续收盘日起，每隔 {review.horizon} 个交易日判定一次。次日开盘到第 {review.horizon} 日收盘，持有区间不重叠，缺有效开盘价则跳过。
      高低点相对次日开盘计算。逐段减去同期 SPY 涨跌幅得到差值（pp），缺基准的样本仅计入个股统计。
      仅统计股价涨跌，不含分红、费用和做空损益，不能推算未来胜率。</p>
    {!!samples.length && <details key={'samples-' + review.horizon + group}>
      <summary>原起点 · 查看 {samples.length} 段样本的日期与价格</summary>
      <TableFrame label="历史检验明细">
        <table className="ui-table">
          <caption className="sr-only">历史检验明细</caption>
          <thead><tr><th scope="col">信号日</th><th scope="col">方向</th><th scope="col">次日开盘</th>
            <th scope="col">期末收盘</th><th scope="col" className="table-number">股价涨跌</th>
            <th scope="col" className="table-number">同期 SPY</th><th scope="col" className="table-number">较 SPY</th>
            <th scope="col" className="table-number">区间最低 / 最高</th></tr></thead>
          <tbody>{samples.slice().reverse().map(item => <tr key={item.signalDate}>
            <th scope="row"><button type="button" className="text-link"
              onClick={event => onInspect(item.signalDate, event.currentTarget)}>{item.signalDate} ↗</button></th>
            <td>{directionLabels[item.direction]}</td><td>{item.entryDate} · {formatPrice(item.entryOpen)}</td>
            <td>{item.endDate} · {formatPrice(item.endClose)}</td>
            <td className="table-number">{formatChange(item.returnPct)}</td>
            <td className="table-number">{formatChange(item.benchmarkReturnPct)}</td>
            <td className="table-number">{excess(item)}</td>
            <td className="table-number">{formatChange(item.lowPct)} / {formatChange(item.highPct)}</td>
          </tr>)}</tbody>
        </table>
      </TableFrame>
    </details>}
    <StartCheck key={'starts-' + review.horizon + group} overview={overview} review={review} group={group} onInspect={onInspect} />
  </div>;
}
