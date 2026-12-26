import { useState } from 'react';
import { fmt } from '../research/company/common';
import { formatPrice } from '../shared/price';
import type { EquityDirection, JudgmentScenario } from './contract';
import { directionLabels, SignalBadge } from './EquitySignal';
import { pct, sides } from './judgmentMetrics';

function step(n: number) {
  return n > 0 ? '+' + n + '%' : n < 0 ? '−' + -n + '%' : '当前';
}

export function JudgmentScenarios({ cases, operations }: {
  cases: JudgmentScenario[]; operations: EquityDirection;
}) {
  const [selected, select] = useState<JudgmentScenario>();
  const base = cases.find(c => !c.priceChangePct && !c.epsChangePct);
  if (!base) return null;
  const active = selected ?? base;
  const columns = [...new Set(cases.map(c => c.epsChangePct))];
  const rows = [...new Set(cases.map(c => c.priceChangePct))];
  return <details className="cj-scenarios">
    <summary>收盘价或每股盈利变动，判断会改变吗？</summary>
    <p>横向改变近 12 个月稀释 EPS，纵向改变本次收盘价。选择一格，查看四项依据。中间一格是实际数据。</p>
    <table aria-label="假设价格和盈利下的综合判断">
      <thead><tr>
        <th scope="col">收盘 / EPS</th>
        {columns.map(n => <th scope="col" key={n}>{step(n)}</th>)}
      </tr></thead>
      <tbody>
        {rows.map(r => <tr key={r}>
          <th scope="row">{step(r)}</th>
          {cases.filter(c => c.priceChangePct === r).map(c => (
            <td key={c.epsChangePct}>
              <button type="button" data-vote={c.direction} aria-pressed={active === c}
                aria-label={'收盘 ' + step(r) + '，EPS ' + step(c.epsChangePct) + '，' + directionLabels[c.direction]}
                onClick={() => select(c)}>
                {directionLabels[c.direction]}
              </button>
            </td>
          ))}
        </tr>)}
      </tbody>
    </table>
    <div aria-live="polite" aria-atomic="true">
      <div className="cj-line">
        <b>{active === base ? '当前数据' : '假设情景'}</b><SignalBadge direction={active.direction} />
        <span>收盘 {formatPrice(active.price)} 美元</span>
        <span>EPS {fmt(active.eps, ' 美元', 4)}</span>
        <span>市盈率 {fmt(active.pe, ' 倍')} · 分位 {pct(active.peRankPct)}</span>
      </div>
      <p>相对强弱{sides[active.strength]} · 技术趋势{sides[active.trend]} · 经营{sides[operations]} · 估值{sides[active.valuation]}</p>
    </div>
    <small>仅重算当前收盘对应的均线、相对强弱与估值。固定 SPY、经营同比及此前市盈率分布。情景不代表目标价，不写入历史或留档。</small>
  </details>;
}
