import { useState } from 'react';
import { Link } from 'react-router';
import { UtcTime } from '../../shared/display';
import { historyPath } from '../claude/api';
import { radarPath } from './api';
import type { RadarEvent } from './contract';

const format = new Intl.NumberFormat('zh-CN', { signDisplay: 'exceptZero', maximumFractionDigits: 2 });
const amount = (n: number) => format.format(n / 100);
function position(n: number) {
  return n > 0 ? '净买入' : n < 0 ? '净卖出' : '净额为零';
}

function Scenario({ prior, retained }: { prior: number; retained: number }) {
  const [raw, setRaw] = useState(String(prior / 100));
  const value = /^-?\d{1,7}(?:[.]\d{1,2})?$/.test(raw) ? Math.round(Number(raw) * 100) : null;
  return <details className="treasury-scenario">
    <summary>试算单月转正与滚动窗口的差别</summary>
    <p>下期移出最早一个月，保留两个月合计 {amount(retained)} 亿美元。
      新一期交易净额须大于 {amount(-retained)} 亿美元，滚动三个月合计才为正。</p>
    <label>假设次月净买入（亿美元）
      <input value={raw} type="text" inputMode="decimal" maxLength={11} onChange={e => setRaw(e.target.value)} />
    </label>
    <div className="signal-meta">
      <button type="button" className="signal-link" onClick={() => setRaw(String(prior / 100))}>维持原值</button>
      <button type="button" className="signal-link" onClick={() => setRaw('0')}>单月归零</button>
      <button type="button" className="signal-link" onClick={() => setRaw(String(-retained / 100))}>三月合计归零</button>
    </div>
    <output>{value == null ? '请输入最多两位小数的金额，负值表示净卖出。' : <>
      单月 {position(value)} {amount(value)} 亿，滚动三个月 {position(value + retained)} {amount(value + retained)} 亿。
      {value > prior && value <= 0 && '单月回升，仍未转为净买入。'}
    </>}</output>
    <p>仅在本机试算，未计入实际复核或模型输入。</p>
  </details>;
}

export function TreasuryDemand({ event }: { event: RadarEvent }) {
  const plan = event.treasuryPlan;
  if (!plan) return null;
  const [oldest, middle, last] = plan.monthly;
  const next = event.checks.find(c => c.kind === 'treasuryMonth');
  const later = event.checks.find(c => c.kind === 'treasuryQuarter');
  return <section className="signal-stage" aria-label="国债需求机会复核">
    <div className="signal-split"><strong>国债需求 · 分两步验证</strong>
      <Link className="signal-link" to={historyPath(plan.reportId)}>原始假设 →</Link></div>
    <p>{plan.first.slice(0, 7)} 境外中长期国债净买入 {amount(last)} 亿美元，
      滚动三个月合计 {amount(oldest + middle + last)} 亿美元。</p>
    <ol>
      <li>{next ? next.title : plan.nextMonth.slice(0, 7) + ' 单月能否转为净买入？净卖出收窄仍未满足。'}</li>
      <li>{later ? later.title : <>截至 {plan.quarterEnd}，境外季度净买入为正，且 ETF 国债净取得季调年率
        不低于上季的 {plan.etfAnnualRate} 十亿美元。</>}</li>
    </ol>
    <p>这是本机对需求的检验。两类投资者可能重叠，不能据此确认再融资成本下降。</p>
    <Scenario prior={last} retained={middle + last} />
    <div className="signal-split"><span>登记于 <UtcTime value={plan.registeredAt} /></span>
      <Link className="signal-link" to={radarPath + '?view=review&track=' + event.id}>核查进度 →</Link></div>
  </section>;
}
