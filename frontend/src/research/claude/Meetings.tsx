import { useState } from 'react';
import { Link } from 'react-router';
import { downloadCsv } from '../downloadCsv';
import { path } from './api';
import { safeSourceUrl, UtcTime } from '../../shared/display';
import { DataTable, Panel } from '../ui';
import type { MeetingWindow } from './contract';

const windows = [
  ['sameDay', '声明当日'], ['afterFive', '后续第 5 次观测'], ['followingFive', '仅看随后五次'],
] as const;
const bp = (value: number) => (value > 0 ? '+' : '') + value + ' bp';

export function Meetings({ events, fetchedAt, disabled, readDecision }: {
  events: MeetingWindow[] | null;
  fetchedAt: string | null;
  disabled: boolean;
  readDecision: (stamp: string) => void;
}) {
  const [window, setWindow] = useState<typeof windows[number][0]>('sameDay');
  if (!events?.length) return null;
  const moves = events.map(event => event[window]);
  const count = moves.filter(Boolean).length;
  const paired = moves.filter(move => move?.realTenYearBp != null).length;
  const base = (event: MeetingWindow) => window === 'followingFive' ? event.statementDate : event.baseDate;
  function exportRows(rows: MeetingWindow[]) {
    downloadCsv('fomc-' + window, ['声明日', '政策调整 bp', '起点', '截止日', '2 年期 bp', '10 年期 bp', '利差 bp',
      '10 年期实际 bp', '10 年期通胀补偿代理 bp', '声明原文'], rows.map((row, i) => {
      const move = moves[i];
      return [row.statementDate, row.decision?.changeBp ?? null, base(row), move?.through ?? null, move?.twoYearBp ?? null,
        move?.tenYearBp ?? null, move?.spreadBp ?? null, move?.realTenYearBp ?? null, move?.compensationBp ?? null,
        safeSourceUrl(row.statementUrl) ?? null];
    }), [0, 2, 3]);
  }
  return <Panel title="声明窗口内美债变化" action={<span className="research-tag">已配对 {count} / {events.length} 次</span>}>
    <div className="research-actions claude-topics" role="group" aria-label="声明窗口">
      {windows.map(([key, name]) => <button key={key} type="button" aria-pressed={window === key}
        className="secondary-button" onClick={() => setWindow(key)}>{name}</button>)}
      <button className="button-quiet" type="button" onClick={() => exportRows(events)}>导出窗口 CSV</button>
    </div>
    <p className="research-note">{window === 'followingFive' ? '从声明日到随后第 5 次完整观测，剔除声明当日的变动。' :
      '从声明日前一次完整观测算起，包含声明当日的变动。'}利差取 10 年减 2 年，正值表示利差扩大。
      点击日期可查阅声明原文。最近三次可按份提取委员会决定，每份最多一次数据请求，已归档则直接复用。</p>
    <DataTable caption="议息声明窗口的美债收益率及期限利差变化"
      labels={['声明日', '调整与目标区间', '基准日 → 截止日', '2 年期', '10 年期', '利差变化', '10 年实际', '通胀补偿代理']} numericColumns={[3, 4, 5, 6, 7]} stickyFirst>
      {events.map((event, index) => {
        const url = safeSourceUrl(event.statementUrl);
        const move = moves[index];
        const decision = event.decision;
        return <tr key={event.statementDate}>
          <th scope="row">{url ? <a className="text-link" href={url} rel="noreferrer" target="_blank">{event.statementDate} ↗</a> :
            event.statementDate}</th>
          <td>{decision ? <>
            <strong>{decision.changeBp === 0 ? '维持不变' : bp(decision.changeBp)}</strong>
            <div>{(decision.lowerBp / 100).toFixed(2)}% – {(decision.upperBp / 100).toFixed(2)}%</div>
          </> : event.decisionRefreshable ?
            <button type="button" className="button-quiet" disabled={disabled}
              aria-label={'提取 ' + event.statementDate + ' 决议，最多一次数据请求'}
              onClick={() => readDecision(event.statementDate)}>提取决议</button> :
            event.decisionRetryAt ? <>暂未核实 · <UtcTime value={event.decisionRetryAt} /> 后重试</> : '未提取'}</td>
          <td>{base(event)} → {move?.through ?? '观测不足'}</td>
          <td className="table-number">{move ? bp(move.twoYearBp) : '—'}</td>
          <td className="table-number">{move ? bp(move.tenYearBp) : '—'}</td>
          <td className="table-number">{move ? bp(move.spreadBp) : '—'}</td>
          <td className="table-number">{move?.realTenYearBp != null ? bp(move.realTenYearBp) : '—'}</td>
          <td className="table-number">{move?.compensationBp != null ? bp(move.compensationBp) : '—'}</td>
        </tr>;
      })}
    </DataTable>
    <p className="research-note">同日起止的实际利率可配对 {paired} 次。10 年名义变化等于实际利率变化加上通胀补偿代理变化，后者还含风险与流动性溢价。
      <Link className="text-link" to={path + '?focus=realRates'}>核对 TIPS 观测</Link></p>
    {fetchedAt && <p className="research-meta">美债采集于 <UtcTime value={fetchedAt} /></p>}
    <p className="research-muted">按日期对照，未区分声明发布前后的盘中变化。窗口包含其他市场事件，不能归因为单次决策。
      本页模型只接收最近三次可配对会议的决议与名义利率数据。剔除当日的窗口和 TIPS 拆分仅在本机展示，切换窗口不会提交请求。
      <Link className="text-link" to={path + '?focus=policyPath'}>单独研判声明前后的实际利率与通胀补偿</Link></p>
  </Panel>;
}
