import { Link } from 'react-router';
import { UtcTime } from '../../shared/display';
import { radarLink } from './api';
import type { RadarEvent } from './contract';

const mw = new Intl.NumberFormat('zh-CN');
const signed = new Intl.NumberFormat('zh-CN', { signDisplay: 'exceptZero', maximumFractionDigits: 2 });

export function PowerSupply({ event }: { event: RadarEvent }) {
  const { lead, supplyContext: demand } = event;
  const facts = lead.packet?.facts;
  if (lead.packet?.focus !== 'nuclearSupply' || facts?.length !== 7) return null;
  const [total, year, share, perry, targetYear, targetMonth, salem] = facts.map(f => f.value);
  return <section className="signal-capital" aria-label="核电增容与负荷对照">
    <h3>在役机组改造 · 规划至 {year} 年</h3>
    <p>美国已申报计划约 {mw.format(total)} MW，PJM 占比约 {share}%。下列项目均已计入合计。</p>
    <table>
      <thead><tr><th scope="col">PJM 项目</th><th scope="col">计划增容</th><th scope="col">计划时间</th></tr></thead>
      <tbody>
        <tr><th scope="row">Perry</th><td>{perry} MW</td><td>{targetYear} 年 {targetMonth} 月</td></tr>
        <tr><th scope="row">Salem 二号机组</th><td>{salem} MW</td><td>未核实</td></tr>
      </tbody>
    </table>
    <p>尚未列入调查的购电协议不另行累加。规划容量不能证明新增订单或当前可用供给。</p>
    {demand && <>
      <h4>公告附近的历史负荷</h4>
      <small>截至 <UtcTime value={demand.through} /> 的 6 小时</small>
      <p>PJM 实测 {mw.format(demand.energyMwh)} MWh，较历史同期中位数 {mw.format(demand.medianMwh)} MWh
        偏离 {signed.format(demand.deviationPct)}%。气温相对 65°F 的绝对偏离较前日同期变化中位数为 {signed.format(demand.weatherDelta)} ℃。</p>
      <p>短期电量与远期装机容量口径不同。天气、工业排班也会影响负荷，无法据此推断 AI 利用率。</p>
      <Link className="signal-link" to={radarLink(demand.eventId)}>核对原始用电预警与气温 →</Link>
    </>}
  </section>;
}
