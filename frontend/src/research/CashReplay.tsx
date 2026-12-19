import { useState } from 'react';
import type { RiskGroup } from './contract';
import { cashReplay } from './riskReplay';
import { DataTable, formatNumber, labelSymbol, signed } from './ui';

const measures = [
  ['volatility', '年化波动率'], ['drawdown', '最大回撤'], ['tail', '最弱 5% 日均涨跌'],
  ['worst', '最弱单日'], ['cumulative', '窗口累计涨跌'],
] as const;

export function CashReplay({ group }: { group: RiskGroup }) {
  const [selected, select] = useState('');
  const [shift, setShift] = useState(0);
  if (group.issue || !group.path || !group.members.length || !group.members.every(item => item.dailyReturnsPct)) return null;
  const members = [...group.members].sort((a, b) => (b.weightPct ?? 0) - (a.weightPct ?? 0));
  const id = selected || members[0].instrumentId;
  const data = cashReplay(group, id, shift);
  if (!data) return <p className="research-note">无法复核逐日组合收益，已暂停现金情景回看。</p>;
  const { before, after } = data;
  const measure = (field: typeof measures[number][0], value: number) =>
    field === 'volatility' ? formatNumber(value) + '%' : signed(value);
  const scale = Math.max(-before.drawdown, -after.drawdown, 0.01);
  const points = (values: number[]) => values.map((v, i) =>
    (i * 620 / (values.length - 1)) + ',' + (7 - 97 * v / scale)).join(' ');
  const originalDay = group.path[before.worstIndex].sessionDate;
  const replayDay = group.path[after.worstIndex].sessionDate;
  return <details className="research-details risk-replay">
    <summary>转为现金的历史回看 · 仅本机</summary>
    <p className="research-note">原组合按市值权重折算的有效持仓数为 {formatNumber(data.effectiveCount)}，
      即组内权重平方和的倒数。该数字只衡量权重集中度，未考虑走势相关性。</p>
    <div className="research-actions">
      <label className="research-field">模拟标的
        <select value={id} onChange={event => { select(event.currentTarget.value); setShift(0); }}>
          {members.map(member => <option key={member.instrumentId} value={member.instrumentId}>
            {labelSymbol(member.instrumentId)} · 权重 {formatNumber(member.weightPct)}%
          </option>)}
        </select>
      </label>
      <label className="research-field">该持仓转为现金的比例 · {shift}%
        <input type="range" min="0" max="100" step="1" value={shift} aria-label="该持仓转为现金的比例"
          aria-valuetext={shift + '%'} onChange={event => setShift(event.currentTarget.valueAsNumber)} />
      </label>
    </div>
    <p role="status" className="research-note">
      模拟后 {labelSymbol(id)} 权重 {formatNumber(data.retainedPct)}% · 现金权重 {formatNumber(data.cashPct)}%
      {group.marketValue != null && <> · 按期末市值折算 {formatNumber(group.marketValue * data.cashPct / 100)} {group.currency}</>}
    </p>
    <p className="research-muted">该标的与其余持仓日收益相关系数 {data.correlation === null ? '—' : formatNumber(data.correlation)}。
      单一标的或一方无波动时留空。转出对冲持仓可能放大波动。</p>
    <figure>
      <figcaption>组内回撤 · 原组合虚线，模拟组合实线</figcaption>
      <svg viewBox="0 0 620 110" preserveAspectRatio="none" role="img" aria-label="相同纵轴上的原组合和模拟组合回撤">
        <line x1="0" x2="620" y1="7" y2="7" stroke="var(--border)" />
        <polyline points={points(after.drawdowns)} stroke="var(--accent)" strokeWidth="2" vectorEffect="non-scaling-stroke" fill="none" />
        <polyline points={points(before.drawdowns)} stroke="var(--secondary)" strokeWidth="1.6" strokeDasharray="5 4" vectorEffect="non-scaling-stroke" fill="none" />
      </svg>
    </figure>
    <DataTable caption="转为现金前后的风险对比" labels={['指标', '原组合', '模拟组合', '变化']} numericColumns={[1, 2, 3]} stickyFirst>
      {measures.map(([field, name]) => <tr key={field}>
        <th scope="row">{name}</th>
        <td className="table-number">{measure(field, before[field])}</td>
        <td className="table-number">{measure(field, after[field])}</td>
        <td className="table-number">{signed(after[field] - before[field], 'pp')}</td>
      </tr>)}
    </DataTable>
    <p className="research-note">原最弱日 {originalDay}，模拟当日涨跌 {signed(data.beforeWorstReplayed)}。
      {after.volatility === 0 ? '模拟日收益相同。' : '模拟最弱日为 ' + replayDay + '。'}</p>
    <p className="research-muted">仅调整所选持仓，转出部分按零收益现金处理。每日恢复至模拟权重，重新排序最弱交易日。
      不计利息、交易成本、税费和杠杆。仅用于历史比较，不写入持仓或交易记录。</p>
  </details>;
}
