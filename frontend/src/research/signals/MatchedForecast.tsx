import { UtcTime } from '../../shared/display';
import type { PartialForecast } from './contract';

const amount = new Intl.NumberFormat('zh-CN', { maximumFractionDigits: 2 });
const signed = (n: number) => (n > 0 ? '+' : '') + amount.format(n);

export function MatchedForecast({ data }: { data: PartialForecast }) {
  const { highMax, lowMax, required, neutralMWh } = data.bounds;
  const excluded = [highMax < required && '偏高', lowMax < required && '偏低'].filter(Boolean);
  const missing = new Set(data.missing.map(t => Date.parse(t)));
  const hours = Array.from({ length: 6 }, (_, i) => new Date(Date.parse(data.through) - (5 - i) * 3600000));
  return <section className="forecast-pairs" aria-label="预警当时可配对的小时">
    <div className="signal-split">
      <b>预警当时 · {data.matched} / 6 小时可配对</b>
      <strong>{signed(data.deviationPct)}%</strong>
    </div>
    <ol aria-label="各小时截止时间，UTC">{hours.map(hour => {
      const absent = missing.has(hour.getTime());
      return <li key={hour.toISOString()} data-missing={absent}>
        <time dateTime={hour.toISOString()}>{hour.toISOString().slice(11, 16)}</time>
        <span>{absent ? '缺预测' : '已配对'}</span>
      </li>;
    })}</ol>
    <p>配对时段实测 {amount.format(data.demandMWh)} MWh，日前预测 {amount.format(data.forecastMWh)} MWh，
      相差 {signed(data.demandMWh - data.forecastMWh)} MWh。</p>
    <div className="forecast-bounds" role="group" aria-label="缺失预测对预警的影响">
      <b>{excluded.length === 2 ? '原配对不修订，补齐缺口也无法触发持续预警'
        : excluded.length === 1 ? '原配对不修订，可排除持续' + excluded[0] + '预警'
        : '仍需等待完整预测'}</b>
      <p>持续预警要求至少 {required} 小时同向偏离 2% 或更多。把缺口分别全算作偏高或偏低，
        最多有 {highMax} 小时偏高、{lowMax} 小时偏低。</p>
      {neutralMWh > 0 && <p>缺失的 {missing.size} 小时预测合计若为 {amount.format(neutralMWh)} MWh，
        六小时总偏差恰好为零。这是持平条件，尚无完整预测。</p>}
      <small>仅检验同向小时数。相对历史同期的实测变化另行跟踪。</small>
    </div>
    <small>小时截止时间为 UTC · 采集于 <UtcTime value={data.fetchedAt} /></small>
  </section>;
}
