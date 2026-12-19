import { useEffect, useState } from 'react';
import { Link, useSearchParams } from 'react-router';
import { FixtureBadge, UtcTime } from '../shared/display';
import { readRiskCalendar } from './api';
import type { EarningsCalendar, RiskGroup, RiskReview } from './contract';
import { earningsExposure, earningsWindow } from './earningsWindow';
import { calendarStatusLabels, providerLabels } from './earningsLabels';
import { DataTable, formatNumber, labelSymbol } from './ui';

const percentage = (value: number | null) => value == null ? '—' : formatNumber(value) + '%';

function ExposureGroup({ group, calendar, asOf, days }: {
  group: RiskGroup; calendar: EarningsCalendar; asOf: string; days: number;
}) {
  const result = earningsExposure(group, calendar, asOf, days);
  const title = '美股 · ' + group.currency;
  if (!result) return <p className="research-note">{title} · 持仓与日历的样例标记不同，未合并计算。</p>;
  const { holdings, peak, weight, confirmed, weightsValid } = result;
  return <section>
    <h3>{title} {group.demo && <FixtureBadge />}</h3>
    <p>日期已确认且未见实际值 {confirmed} / {holdings.length} 只 · 合计权重 {percentage(weight)}
      {peak && <> · 最集中日 {peak.day}（{percentage(peak.weight)}）</>}</p>
    {!weightsValid && <p className="research-note">组内缺少同日完整权重，只列日程。</p>}
    {group.members.some(m => m.stale) && <p className="research-note">部分权重沿用过期收盘价。</p>}
    <DataTable caption={title + '财报日程与持仓权重'} labels={['标的', '组内权重', '美东日期', '归档状态']} numericColumns={[1]}>
      {holdings.map(h => <tr key={h.id}>
        <th scope="row">{labelSymbol(h.id)}</th>
        <td className="table-number">{percentage(weightsValid ? h.weight : null)}</td>
        <td>{h.dates.join('、') || '—'}</td>
        <td>{h.status}</td>
      </tr>)}
    </DataTable>
  </section>;
}

function CalendarPanel({ review, groups }: { review: RiskReview; groups: RiskGroup[] }) {
  const [query, setQuery] = useSearchParams();
  const [calendar, setCalendar] = useState<EarningsCalendar | null>();
  const [attempt, retry] = useState(0);
  const value = Number(query.get('earningsDays'));
  const days = [7, 14, 30].includes(value) ? value : 14;
  const { start, end } = earningsWindow(review.asOf, 30);
  const range = earningsWindow(review.asOf, days);
  useEffect(() => {
    const controller = new AbortController();
    readRiskCalendar(start, end, controller.signal).then(data => {
      if (!controller.signal.aborted) setCalendar(data);
    }).catch(() => {
      if (!controller.signal.aborted) setCalendar(null);
    });
    return () => controller.abort();
  }, [start, end, attempt]);
  if (calendar === undefined) return <p role="status">正在读取本机财报日历…</p>;
  if (!calendar) return <p role="alert">暂时无法读取本机日历。 <button className="secondary-button" type="button"
    onClick={() => { setCalendar(undefined); retry(n => n + 1); }}>重试读取</button></p>;
  return <>
    <div className="research-actions risk-controls">
      <label className="research-field">财报窗口
        <select value={days} onChange={event => {
          const next = new URLSearchParams(query);
          next.set('earningsDays', event.currentTarget.value);
          setQuery(next, { preventScrollReset: true });
        }}>
          {[7, 14, 30].map(n => <option key={n} value={n}>含今天 {n} 天</option>)}
        </select>
      </label>
      <Link className="text-link" to={'/earnings?' + new URLSearchParams(range)}>查看同期财报日历</Link>
      <span className="research-muted">美东 {start} 至 {range.end}</span>
    </div>
    <p className="research-note">{calendarStatusLabels[calendar.status]}
      {calendar.checkedAt && <> · 主来源检查于 <UtcTime value={calendar.checkedAt} /></>}
      {calendar.sources?.filter(s => s.status !== 'not_configured' && s.status !== 'ok').map(s =>
        <span key={s.source}> · {providerLabels[s.source]} {calendarStatusLabels[s.status]}</span>)}
    </p>
    {groups.map(group => <ExposureGroup key={group.currency + group.demo} group={group} calendar={calendar}
      asOf={review.asOf} days={days} />)}
    <p className="research-note">按已估值的直接持仓计算，不穿透 ETF。多来源同日只计一次，30 天内有多个确认日的标的单列。
      今天可能已经披露但归档还未更新。缺少记录不能排除财报风险。</p>
  </>;
}

export function EarningsExposure({ review }: { review: RiskReview }) {
  const [open, setOpen] = useState(false);
  const groups = review.groups.filter(group => group.assetClass === 'equity');
  if (!groups.length) return null;
  return <details className="research-panel research-details risk-trades"
    onToggle={event => setOpen(event.currentTarget.open)}>
    <summary>持仓财报日程 · 仅查本机归档</summary>
    {open && <CalendarPanel key={review.revision + review.asOf} review={review} groups={groups} />}
  </details>;
}
