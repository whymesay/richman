import { Link } from 'react-router';
import { UtcTime } from '../../shared/display';
import { historyPath } from '../claude/api';
import type { RadarEvent } from './contract';

const labels = {
  waiting: '相对强势机会 · 待验证',
  strength: '两日预检 · 上涨且跑赢',
  weakness: '两日预检 · 下跌且落后',
  relative: '两日预检 · 跑赢但未上涨',
  unconfirmed: '两日预检 · 条件未满足',
  finished: '已完成五日复核',
};

export function strengthStage(event: RadarEvent) {
  if (!event.strengthPlan) return null;
  if (event.checks.some(c => c.kind === 'chipRates5')) return 'finished';
  return event.checks.find(c => c.kind === 'chipStrength2')?.strength?.state ?? 'waiting';
}

export function strengthLabel(event: RadarEvent) {
  const stage = strengthStage(event);
  return stage && labels[stage];
}

export function StrengthPlan({ event }: { event: RadarEvent }) {
  const plan = event.strengthPlan;
  if (!plan) return null;
  const check = event.checks.find(c => c.kind === 'chipStrength2');
  const final = event.checks.find(c => c.kind === 'chipRates5');
  return <section className="signal-stage" aria-label="半导体相对强势预检">
    <div className="signal-split">
      <h3>{strengthLabel(event)}</h3>
      <Link className="signal-link" to={historyPath(plan.reportId)}>查看 Agent 原始跟踪条件 →</Link>
    </div>
    <p>Agent 关注十年期实际收益率上行。本机在 {plan.due} 收盘后提前核对，只有实际收益率上升、
      费城半导体指数上涨且跑赢纳斯达克 100，才标记相对强势。若利率上升、半导体下跌且落后，则提示风险。</p>
    <p>基准日 {plan.baseline.day} · 实际收益率 {plan.real.toFixed(2)}% · 费城半导体 {plan.baseline.sox.toFixed(2)}
      {' · '}纳斯达克 100 {plan.baseline.ndx.toFixed(2)}</p>
    {check && <p>{check.text}</p>}
    <p>{final ? final.text : '第五日 ' + plan.final + ' 再核对相对表现。指数变化无法单独验证企业盈利或资金流向。'}</p>
    <div className="signal-meta">本机条件登记于 <UtcTime value={plan.registeredAt} /></div>
  </section>;
}
