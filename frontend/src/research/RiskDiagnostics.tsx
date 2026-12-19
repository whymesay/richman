import { useState } from 'react';
import type { RiskGroup } from './contract';
import { DataTable, formatNumber, labelSymbol, signed } from './ui';

export function Drawdown({ group }: { group: RiskGroup }) {
  const points = group.path ?? [];
  const [cursor, select] = useState<number | null>(null);
  if (points.length < 2) return null;
  const trough = points.findIndex(point => point.sessionDate === group.troughDate);
  const index = cursor ?? (trough < 0 ? points.length - 1 : trough);
  const active = points[index] ?? points[points.length - 1];
  const baseline = Math.max(0.01, -(group.maxDrawdownPct ?? 0));
  const x = (i: number) => i * 620 / (points.length - 1);
  const y = (i: number) => 8 - points[i].drawdownPct / baseline * 95;
  const line = points.map((_, i) => x(i) + ',' + y(i)).join(' ');
  const weak = points.filter(row => row.weakDay);
  return <div className="risk-path">
    <div className="research-meta">
      <strong>组内回撤</strong>
      {group.peakDate ? <span>{group.peakDate} 高点 → {group.troughDate} 低点 ·
        {group.recoveryDate ? ` ${group.recoveryDate} 收复` : ' 截至期末尚未收复'}</span> : <span>窗口内没有回撤</span>}
    </div>
    <div className="risk-chart">
      <svg viewBox="0 0 620 110" preserveAspectRatio="none" aria-hidden="true">
        <line x1="0" x2="620" y1="8" y2="8" stroke="var(--border)" />
        <polygon points={'0,8 ' + line + ' 620,8'} fill="var(--accent-soft)" />
        <polyline points={line} stroke="var(--accent)" fill="none" strokeWidth="2" vectorEffect="non-scaling-stroke" />
        {points.map((point, i) => point.weakDay &&
          <circle key={point.sessionDate} cx={x(i)} cy={y(i)} r="3" fill="var(--ink)" />)}
        <line x1={x(index)} x2={x(index)} y1="0" y2="110" stroke="var(--secondary)" strokeDasharray="4 3" />
        <circle cx={x(index)} cy={y(index)} r="4" fill="var(--accent)" />
      </svg>
      <input type="range" min={0} max={points.length - 1} value={index} aria-label="逐日查看回撤"
        aria-valuetext={active.sessionDate + ' 回撤 ' + signed(active.drawdownPct)}
        onChange={event => select(event.currentTarget.valueAsNumber)} />
    </div>
    <div className="research-meta">
      <strong>{active.sessionDate}</strong><span>当日 {signed(active.changePct)}</span>
      <span>回撤 {signed(active.drawdownPct)}</span>
      {active.weakDay && <span className="research-tag">弱势日</span>}
    </div>
    <details className="research-details">
      <summary>最弱的 {weak.length} 期 · 平均涨跌 {signed(group.weakDayMeanPct)}</summary>
      <p className="research-note">按组合日涨跌幅从低到高取最弱的 5% 期数，向上取整，同值优先较早日期。图中圆点标记入选日期。样本有限，仅回顾历史。</p>
      <DataTable caption="弱势日回看" labels={['交易日', '当日涨跌', '较高点回撤']} numericColumns={[1, 2]}>
        {weak.map(row => <tr key={row.sessionDate}>
          <th scope="row">{row.sessionDate}</th>
          <td className="table-number">{signed(row.changePct)}</td>
          <td className="table-number">{signed(row.drawdownPct)}</td>
        </tr>)}
      </DataTable>
    </details>
  </div>;
}

export function Shock({ group }: { group: RiskGroup }) {
  const [overrides, setOverrides] = useState<Record<string, string>>({});
  const [base, setBase] = useState('-5');
  if (!group.marketValue || group.members.some(row => row.weightPct === null)) return null;
  const rows = group.members.map(({ instrumentId, weightPct }) => {
    const entered = overrides[instrumentId] ?? '';
    const value = Number(entered || base);
    const valid = (entered || base) !== '' && Number.isFinite(value) && value >= -100 && value <= 100;
    return { instrumentId, entered, valid, impact: valid ? weightPct! * value / 100 : null };
  });
  const valid = rows.every(row => row.valid) && base !== '' && Number(base) >= -100 && Number(base) <= 100;
  const total = valid ? rows.reduce((sum, row) => sum + row.impact!, 0) : null;
  const amount = total !== null ? total * group.marketValue / 100 : null;
  return <details className="risk-shock research-details">
    <summary>自定义压力测试 · 仅本机</summary>
    <p className="research-note">对同组已估值的持仓施加一次价格变化。留空沿用组内假设。范围为 −100% 至 +100%，不含融资、汇率和交易成本。不会保存或下单。</p>
    <div className="research-actions">
      <label className="research-field">全组涨跌 %
        <input type="number" value={base} min="-100" max="100" step="any"
          onChange={event => setBase(event.currentTarget.value)} />
      </label>
      <button className="secondary-button" type="button" onClick={() => { setBase('-5'); setOverrides({}); }}>重置假设</button>
    </div>
    <DataTable caption="自定义价格变化" labels={['标的', '单独涨跌 %', '组内影响']} numericColumns={[1, 2]} stickyFirst>
      {rows.map(row => <tr key={row.instrumentId}>
        <th scope="row">{labelSymbol(row.instrumentId)}</th>
        <td className="table-number">
          <input type="number" value={row.entered} aria-label={labelSymbol(row.instrumentId) + ' 单独涨跌 %'}
            aria-invalid={!row.valid} placeholder={base} min="-100" max="100" step="any"
            onChange={event => setOverrides({ ...overrides, [row.instrumentId]: event.currentTarget.value })} />
        </td>
        <td className="table-number">{signed(row.impact, 'pp')}</td>
      </tr>)}
    </DataTable>
    <p role="status" className="research-note">{valid ? <>
      组内模拟涨跌 <strong>{signed(total)}</strong> · 估算损益 <strong>{formatNumber(amount)} {group.currency}</strong>
    </> : '请填写全组涨跌，并将全部假设限制在 −100% 至 +100%。'}</p>
  </details>;
}
