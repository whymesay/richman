import type { DemandWatch } from './contract';

const number = new Intl.NumberFormat('zh-CN', { maximumFractionDigits: 1 });
const levels = { flat: '未达门槛', high: '偏高', low: '偏低' };

export function DemandComparison({ windows }: { windows: DemandWatch['windows'] }) {
  return <details className="load-pairs">
    <summary>核对实测电量与同向小时数</summary>
    {windows.map(w => <p key={w.hours}><b>{w.hours} 小时 · {levels[w.direction]}</b>　实测 {number.format(w.actualMWh)} MWh，
      前 {w.weeks} 周同期中位数 {number.format(w.usualMWh)} MWh。变化 {w.changePct}%，门槛 {w.thresholdPct}%。
      同向偏离至少 5% 的小时数为 {w.aligned}，至少需要 {Math.ceil(w.hours * .75)}。</p>)}
    <p>两个窗口都要满足电量变化和小时数门槛。三小时窗口包含在六小时窗口中，两者算作一次复核。</p>
  </details>;
}
