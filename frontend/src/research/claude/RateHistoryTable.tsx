import { UtcTime } from '../../shared/display';
import type { RateHistory } from './contract';
import './rateHistory.css';

type WindowRow = RateHistory['windows'][number];
const signed = new Intl.NumberFormat('zh-CN', { maximumFractionDigits: 2, signDisplay: 'exceptZero' });

function Group({ name, rows, enough }: { name: string; rows: WindowRow[]; enough: boolean }) {
  const values = rows.flatMap(r => r.move ? [r.move.relativePp] : []).sort((a, b) => a - b);
  const half = Math.floor(values.length / 2);
  const median = values.length % 2 ? values[half] : (values[half] + values[half - 1]) / 2;
  return <div>
    <b>实际利率{name} · {values.length} 期</b>
    {enough && values.length >= 3 ? <>
      <strong>半导体跑赢 {values.filter(x => x > 0).length} 期</strong>
      <span>中位数 {signed.format(median)} 个百分点</span>
      <span>范围 {signed.format(values[0])} 至 {signed.format(values[values.length - 1])} 个百分点</span>
    </> : <span>样本不足，暂不汇总</span>}
  </div>;
}

function Interval({ row, scale }: { row: WindowRow; scale: number }) {
  const { start, signal, changeBp, entry, exit, move, yields } = row;
  const difference = move?.relativePp ?? 0;
  return <details className="rate-interval">
    <summary>
      <span>{signal}</span>
      <span>{changeBp === null ? '缺数据' : signed.format(changeBp) + ' bp'}</span>
      <span className="rate-band" aria-hidden>
        {move && <i data-negative={difference < 0} style={{ width: Math.abs(difference) / scale * 50 + '%' }} />}
      </span>
      <b>{move ? signed.format(difference) : '排除'}</b>
    </summary>
    <div>
      <p>{start} 至 {signal} · 十年期实际利率 {yields.map(v => v === null ? '缺' : v + '%').join(' → ')}</p>
      <p>{entry.day} 至 {exit.day} · 费城半导体 {entry.sox} → {exit.sox}，纳斯达克 100 {entry.ndx} → {exit.ndx}</p>
      {move ? <p>半导体 {signed.format(move.soxPct)}%，基准 {signed.format(move.ndxPct)}%，
        相差 {signed.format(difference)} 个百分点。按收盘价先计算再取整。</p>
        : <p>六个交易日中有利率观测无法配对，未用相邻日期补值。</p>}
    </div>
  </details>;
}

export function RateHistoryTable({ history, archived = false }: { history: RateHistory; archived?: boolean }) {
  const rows = history.windows;
  const up = rows.filter(r => (r.changeBp ?? 0) > 0);
  const down = rows.filter(r => (r.changeBp ?? 0) < 0);
  const flat = rows.filter(r => r.changeBp === 0).length;
  const scale = Math.max(...rows.map(r => Math.abs(r.move?.relativePp ?? 0)), .01);
  const n = up.length + down.length;
  return <section className="rate-history" aria-label="实际利率与半导体历史对照">
    <div>
      <h3>实际利率变化后，半导体能跑赢成长股吗？</h3>
      <small>{archived ? '报告留存' : '历史对照'} · 截至 {history.asOf} · {rows.length} 期中 {n} 期可分组，
        {rows.length - n - flat} 期缺数据{flat > 0 && '，' + flat + ' 期利率持平'}</small>
    </div>
    <div className="rate-groups">
      <Group name="上行" rows={up} enough={n >= 6} />
      <Group name="下行" rows={down} enough={n >= 6} />
    </div>
    <p>比较美国十年期实际利率五个交易日的变化，从下一次收盘起，计算随后五个交易日费城半导体指数与纳斯达克 100 的涨跌幅之差。样本少，无法推断因果或未来跑赢概率。</p>
    <details>
      <summary>逐期核对利率和收盘价 · 共 {rows.length} 期</summary>
      <div className="rate-head"><span>利率截止日</span><span>变化</span><span>相对涨跌差（百分点）</span></div>
      {rows.map(row => <Interval key={row.signal} row={row} scale={scale} />)}
      <small>展开任一期可核对原值。留出最近五个交易日，从前往回每十一个交易日取一组，收益区间互不重叠。
        合计至少六期且同方向至少三期才汇总。来源为美国财政部和 Yahoo Finance 的 SOX、NDX 价格指数。
        最近采集于 <UtcTime value={history.retrievedAt} />，使用当次可见的历史值，可能含修订。</small>
    </details>
  </section>;
}
