import { useMemo, useState } from 'react';
import { useLocation, useSearchParams } from 'react-router';
import { ChevronLeft, ChevronRight, Download } from 'lucide-react';
import { formatChange, formatPrice } from '../shared/price';
import { delta } from '../research/company/common';
import type { CompositeCall, Fundamentals, HitRate, JudgmentAccuracy, JudgmentOutcome, JudgmentValidation, JudgmentSide, Overview } from './contract';
import { SignalBadge } from './EquitySignal';
import { JudgmentEvidence } from './JudgmentEvidence';
import { bearOutcomes, cohort, fraction, issues, lead, outcomes, pct, regimes, sampleCsv, shortReview } from './judgmentMetrics';
import type { BearFilter, OutcomeFilter, Regime } from './judgmentMetrics';
import { middle } from './sampling';

function Track({ label, rate, side }: { label: string; rate: JudgmentSide; side: string }) {
  return <div className="cj-track" data-vote={side}>
    <span>{label}</span><div aria-hidden><i style={{ width: (rate.ratePct ?? 0) + '%' }} /></div>
    <b>{pct(rate.ratePct)}</b><span>{fraction(rate)}</span>
    <small>个股涨跌中位数 {formatChange(rate.medianReturnPct)} · 较 SPY {delta(rate.medianExcessPp, ' pp')}</small>
    {rate.count > 0 && <small>期间最大{side === 'bullish' ? '跌幅' : '涨幅'}中位数 {pct(rate.medianAdversePct)} · 最极端 {pct(rate.worstAdversePct)}</small>}
  </div>;
}

function rateLabel(rate: HitRate) {
  return rate.count ? pct(rate.ratePct) + '（' + fraction(rate) + '）' : '无样本';
}

function Confirmation({ data }: { data: JudgmentAccuracy }) {
  return <details className="cj-years">
    <summary>经营与估值同向时，价格判断更准吗？</summary>
    <p>在四项资料齐全、价格组有明确方向的日期，按经营估值组是否支持该方向拆开核对。
      未确认包含相反或中性，仍按原价格方向判对错。两组样本不同，差值不能解释为因果关系。</p>
    <table aria-label="经营估值确认前后的价格方向命中">
      <thead><tr><th scope="col">价格组</th><th scope="col">同向</th><th scope="col">未确认</th><th scope="col">差值</th></tr></thead>
      <tbody>{([['偏多', data.bullish, data.unconfirmedBullish], ['偏空', data.bearish, data.unconfirmedBearish]] as const)
        .map(([name, same, other]) => {
          const diff = same.ratePct == null || other.ratePct == null ? null : same.ratePct - other.ratePct;
          return <tr key={name}>
            <th scope="row">{name}</th>
            {[same, other].map((r, i) => <td key={i}>{pct(r.ratePct)}<br /><small>{fraction(r)}</small></td>)}
            <td data-vote={diff == null || diff === 0 ? '' : diff > 0 ? 'bullish' : 'bearish'}>{delta(diff, ' pp')}</td>
          </tr>;
        })}</tbody>
    </table>
    <small>差值按同向命中率减去未确认命中率计算，单位为百分点。样本少时对单次结果敏感。</small>
  </details>;
}

function YearlyReview({ years }: { years: JudgmentAccuracy['annual'] }) {
  if (years.length < 2) return null;
  const ahead = years.filter(y => y.hits > y.rises).length;
  const tie = years.filter(y => y.hits === y.rises).length;
  return <details className="cj-years">
    <summary>逐年核对 · {years.length} 年中 {ahead} 年超过始终看多，{tie} 年持平</summary>
    <p>按检验结束年份归组，只列有方向的年份。首尾年可能不完整。差值为同一批日期多命中或少命中的次数。</p>
    <table aria-label="每年综合判断与始终看多">
      <thead><tr>
        <th scope="col">年份</th><th scope="col">多 / 空</th><th scope="col">命中率</th>
        <th scope="col">命中</th><th scope="col">始终看多</th><th scope="col">差值</th>
      </tr></thead>
      <tbody>{years.map(y => {
        const n = y.bullish + y.bearish;
        const change = y.hits - y.rises;
        return <tr key={y.year}>
          <th scope="row">{y.year}</th><td>{y.bullish} / {y.bearish}</td><td>{pct(y.hits * 100 / n)}</td>
          <td>{y.hits}</td><td>{y.rises}</td>
          <td data-vote={change > 0 ? 'bullish' : change < 0 ? 'bearish' : ''}>{change > 0 ? '+' : ''}{change}</td>
        </tr>;
      })}</tbody>
    </table>
  </details>;
}

export function AccuracySummary({ data, book = false }: { data: JudgmentAccuracy; book?: boolean }) {
  const score = data.accuracy;
  const lift = lead(data);
  const gaps = data.scheduled - data.neutral - score.count;
  return <>
    <dl className="cj-summary">
      <div><dt>方向命中率</dt><dd>{pct(score.ratePct)}</dd><small>命中 {fraction(score)}</small></div>
      <div><dt>比始终看多</dt><dd data-vote={lift == null || lift === 0 ? '' : lift > 0 ? 'bullish' : 'bearish'}>{delta(lift, ' pp')}</dd>
        <small>同日看多 {pct(data.alwaysUp.ratePct)}</small></div>
      <div><dt>相对 SPY 命中</dt><dd>{pct(data.relative.ratePct)}</dd><small>多跑赢 · 空跑输</small></div>
      <div><dt>方向覆盖率</dt><dd>{pct(data.coveragePct)}</dd><small>{score.count} / {data.scheduled} 个窗口</small></div>
    </dl>
    <div className="cj-rates">
      <Track label="看多" rate={data.bullish} side="bullish" />
      <Track label="看空" rate={data.bearish} side="bearish" />
    </div>
    <p className="cj-limits">
      {score.count < 20 && <strong>方向样本不足 20 段。 </strong>}
      {lift != null && lift <= 0 && <strong>这批样本未超过同日始终看多。 </strong>}
      {book ? <>多只股票可能同日涨跌。{score.count} 次判断分布在 {data.signalDays} 个交易日。
        按日比较命中数，{data.daysAhead} 日领先始终看多，{data.daysBehind} 日落后，
        {data.signalDays - data.daysAhead - data.daysBehind} 日持平。</> :
        score.count > 0 && <>命中率的 95% Wilson 区间约 {pct(score.low95Pct)} 至 {pct(score.high95Pct)}。各段可能相关，区间仅供参考。</>}
    </p>
    {data.minOffsetPct != null && <p className="cj-sensitivity">
      <strong>变更采样起点</strong>　{data.offsets} 组中有 {data.offsetsAhead} 组超过同日始终看多，
      命中率 {pct(data.minOffsetPct)} 至 {pct(data.maxOffsetPct)}。
    </p>}
    <YearlyReview years={data.annual} />
    <Confirmation data={data} />
    <details className="cj-breakdown">
      <summary>核对涨跌、技术趋势、中性 {data.neutral} 段与跳过 {gaps} 段</summary>
      <dl>
        <div><dt>实际上涨中判断正确</dt><dd>{rateLabel(data.upRecall)}</dd></div>
        <div><dt>实际下跌中判断正确</dt><dd>{rateLabel(data.downRecall)}</dd></div>
      </dl>
      <p>仅看有方向且股价有涨跌的窗口。{data.balancedPct == null ? '涨跌两类未齐，无法计算平衡准确率。' :
        <>将涨、跌两类正确率等权平均，平衡准确率为 <b>{pct(data.balancedPct)}</b>。始终看多为 50%。</>}</p>
      <p>在四项资料齐全的窗口，单看趋势命中 {rateLabel(data.trend)}。综合判断会保留部分趋势，也会在趋势中性时给出方向。两者分母不同。</p>
      <dl>{([['保留的趋势', data.trendKept], ['过滤掉的原趋势', data.trendFiltered],
        ['趋势中性时新增', data.added], ['同日始终看多', data.alwaysUp]] as const).map(([name, rate]) =>
        <div key={name}><dt>{name}</dt><dd>{rateLabel(rate)}</dd></div>)}</dl>
      <p>方向判断中有 {data.flat} 次平盘，计为未命中。中性和缺数据窗口仅计入覆盖率分母。</p>
      <p>期间最大跌幅或涨幅取次日开盘到各段最低价或最高价的变动幅度，包含最终判断正确的窗口。</p>
      {gaps > 0 && <p>{Object.entries(data.skipped).map(([why, n]) => (issues[why as keyof typeof issues] || why) + ' ' + n + ' 段').join(' · ')}</p>}
      {data.minLeadPp != null && <p>逐日平移首个判断日，每组独立检验。相对该组同日始终看多的命中率差为
        {' '}{delta(data.minLeadPp, ' pp')} 至 {delta(data.maxLeadPp, ' pp')}。各组日期重叠，不合并计分。</p>}
    </details>
  </>;
}

function downloadCsv(name: string, text: string) {
  const url = URL.createObjectURL(new Blob([text], { type: 'text/csv;charset=utf-8' }));
  const a = document.createElement('a');
  a.href = url;
  a.download = name;
  a.click();
  window.setTimeout(() => URL.revokeObjectURL(url), 1000);
}

function MatchedHistory({ rows, toggle, active }: { rows: JudgmentOutcome[]; toggle: () => void; active: boolean }) {
  if (!rows.length) return <p>此时段没有与本次四项方向完全相同的历史窗口。</p>;
  const gains = rows.filter(s => s.returnPct > 0).length;
  const losses = rows.filter(s => s.returnPct < 0).length;
  const filings = new Set(rows.map(s => s.call.financialDate)).size;
  return <div className="cj-match">
    <div className="cj-line">
      <strong>四项与本次逐一相同 · {rows.length} 段</strong>
      <span>{rows[0].correct == null ? '中性不计命中' : '命中 ' + rows.filter(s => s.correct).length + ' / ' + rows.length}</span>
      <button className="text-link cj-push" type="button" aria-pressed={active} onClick={toggle}>
        {active ? '恢复全部判断' : '只看匹配窗口'}</button>
    </div>
    <p>上涨 {gains} · 下跌 {losses} · 平盘 {rows.length - gains - losses}　
      涨跌中位数 {formatChange(middle(rows.map(s => s.returnPct)))} · 较 SPY 中位数 {delta(middle(rows.map(s => s.returnPct - s.spyReturnPct)), ' pp')}</p>
    <small>同一股票，仅匹配四项方向，涉及 {filings} 个财报时点。不同窗口可能引用同一份报表。{rows.length < 20 && '样本不足 20 段。'}</small>
  </div>;
}

const bearFilters = Object.keys(bearOutcomes) as BearFilter[];

function ShortHistory({ review, span, filter, pick }: {
  review: JudgmentValidation; span: Regime; filter: OutcomeFilter; pick: (key: OutcomeFilter) => void;
}) {
  const flags = useMemo(() => cohort(review, span, 'bearish').flatMap(row => {
    const detail = shortReview(row);
    return detail ? [detail.flags] : [];
  }), [review, span]);
  if (!flags.length) return null;
  const misses = flags.filter(f => f.bearMiss).length;
  return <details className="cj-shorts">
    <summary>看空复盘 · {flags.length} 段中 {misses} 段未下跌</summary>
    <p>选择一种情形，下方逐段核验和导出会同步筛选。情形可以重叠，持有期内的逆向上涨也可能出现在最终下跌的窗口。</p>
    <div role="group" aria-label="看空历史情形">
      {bearFilters.map(k => {
        const n = flags.filter(f => f[k]).length;
        return <button key={k} type="button" onClick={() => pick(k === filter ? 'bearish' : k)}
          disabled={!n && k !== filter} aria-pressed={filter === k}>
          <span>{bearOutcomes[k]}</span><b>{n} 段</b></button>;
      })}
    </div>
    <small>买卖各 10 基点，借券年费 3% 按自然日折算。个股验证没有逐日股息，费用未含代付股息。
      这里拆分历史情形，不参与当日评分。</small>
  </details>;
}

function ShortWindow({ row }: { row: JudgmentOutcome }) {
  const details = shortReview(row);
  if (!details) return null;
  const tags = bearFilters.filter(k => details.flags[k]).map(k => bearOutcomes[k]);
  return <div className="cj-gap">
    <b>看空复核</b>　次日开盘相对判断收盘 {formatChange(100 * (row.entryOpen / row.call.close - 1))}。
    {details.costPct != null && '买卖与借券成本约 ' + details.costPct.toFixed(2) + '%，未计股息。'}
    {tags.length > 0 && <div>{tags.map(t => <span key={t}>{t}</span>)}</div>}
  </div>;
}

export function JudgmentReview({ current, review, filings, overview, onInspect }: {
  current: CompositeCall; review: JudgmentValidation; filings: Record<string, Fundamentals>; overview: Overview;
  onInspect: (day: string, source: HTMLButtonElement) => void;
}) {
  const [params, setParams] = useSearchParams();
  const location = useLocation();
  const span = (Object.keys(regimes) as Regime[]).find(s => s === params.get('cohort')) ?? 'full';
  const options = (Object.keys(outcomes) as OutcomeFilter[]).filter(s => s !== 'matched' || current.direction);
  const filter = options.find(s => s === params.get('outcome')) ?? 'decisions';
  const [index, selectIndex] = useState(0);
  function choose(key: 'cohort' | 'outcome', value: string) {
    const next = new URLSearchParams(params);
    next.set('study', 'judgment');
    if (value === 'full' || value === 'decisions') next.delete(key);
    else next.set(key, value);
    setParams(next, { state: location.state, replace: true, preventScrollReset: true });
    selectIndex(0);
  }
  const data = review[span];
  const matched = useMemo(() => cohort(review, span, 'matched', current), [review, span, current]);
  const rows = useMemo(() => filter === 'matched' ? matched : cohort(review, span, filter), [review, span, filter, matched]);
  const row = rows[index] ?? rows[0];
  const inspect = row && overview.bars.some(bar => bar.sessionDate === row.call.sessionDate &&
    Math.abs(bar.close - row.call.close) < 0.00001);
  const label = overview.instrument.symbol + '-' + (overview.marketMeta.source === 'demo' ? 'demo-' : '') +
    review.horizon + 'd-' + span + '-' + filter + '.csv';
  return <>
    <div className="cj-line cj-spans">
      <div className="segmented-control" role="group" aria-label="验证时段">
        {(Object.keys(regimes) as Regime[]).map(s => <button type="button" key={s} className="segmented-option"
          aria-pressed={s === span} onClick={() => choose('cohort', s)}>{regimes[s]}</button>)}
      </div>
      <small>{data.firstDate ? data.firstDate + ' 至 ' + data.lastDate : '这段时间没有可验证窗口'}
        {span !== 'full' && review.crossing > 0 && ' · 剔除跨界 ' + review.crossing + ' 段'}</small>
    </div>
    <AccuracySummary data={data} />
    <ShortHistory review={review} span={span} filter={filter} pick={value => choose('outcome', value)} />
    {current.direction && <MatchedHistory rows={matched} active={filter === 'matched'}
      toggle={() => choose('outcome', filter === 'matched' ? 'decisions' : 'matched')} />}
    <div className="cj-line cj-pick">
      <strong>逐段核验</strong>
      <select className="field-control" aria-label="判断结果" value={filter}
        onChange={e => choose('outcome', e.target.value)}>
        {options.map(k => <option key={k} value={k}>{outcomes[k]}</option>)}
      </select>
      <button type="button" className="text-link" disabled={!rows.length}
        onClick={() => downloadCsv(label, sampleCsv(rows, filings, Object.hasOwn(bearOutcomes, filter)))}>
        <Download size={14} aria-hidden /> 导出 {rows.length} 段 CSV</button>
    </div>
    {row ? <div className="cj-outcome" aria-label="历史判断依据" role="group">
      <div className="cj-line">
        <div className="cj-cycle">
          <button type="button" aria-label="较早一段" disabled={index >= rows.length - 1} onClick={() => selectIndex(index + 1)}>
            <ChevronLeft size={16} aria-hidden /></button>
          <select className="field-control" aria-label="判断日期" value={index} onChange={e => selectIndex(Number(e.target.value))}>
            {rows.map((r, i) => <option key={r.call.sessionDate} value={i}>{r.call.sessionDate}</option>)}
          </select>
          <button type="button" aria-label="较晚一段" disabled={index <= 0} onClick={() => selectIndex(index - 1)}>
            <ChevronRight size={16} aria-hidden /></button>
        </div>
        <SignalBadge direction={row.call.direction} />
        <strong>{row.correct == null ? '不计命中' : row.correct ? '命中' : '未命中'}</strong>
        {inspect && <button type="button" className="text-link" onClick={e => onInspect(row.call.sessionDate, e.currentTarget)}>定位日 K ↗</button>}
      </div>
      <p>{row.entryDate} 开盘 {formatPrice(row.entryOpen)} → {row.endDate} 收盘 {formatPrice(row.endClose)}　
        个股 <b>{formatChange(row.returnPct)}</b> · SPY {formatChange(row.spyReturnPct)} · 较 SPY {delta(row.returnPct - row.spyReturnPct, ' pp')}</p>
      <p>区间最低 / 最高相对入场价 {formatChange(row.lowPct)} / {formatChange(row.highPct)}。看空组也按股价涨跌显示。</p>
      <ShortWindow row={row} />
      <details key={row.call.sessionDate}>
        <summary>查看当日四项依据与原始申报</summary>
        <JudgmentEvidence call={row.call} report={filings[row.call.financialDate!]} />
      </details>
    </div> : <p>此筛选下暂无样本。可切换时段或查看中性窗口。</p>}
  </>;
}
