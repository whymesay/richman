import { Link } from 'react-router';
import type { DownsideExperiment, EquityDirection } from './contract';
import { directionLabels } from './EquitySignal';
import { observedBand } from './validation/risk';
import { number, pct } from './validation/model';

export const factorNames: Record<string, string> = {
  relative5: '近 5 日相对表现', relative15: '此前 15 日相对表现', relative232: '中长期相对表现',
  distance50: '与 50 日均线距离', drawdown252: '距年度高点', residualVol60: '相对波动',
  volRatio: '短期波动变化', volumeRatio: '成交量变化', market20: 'SPY 20 日表现',
  market200: 'SPY 长期趋势', marketVol20: 'SPY 波动', salesGrowth: '收入增长', marginChange: '营业利润率变化',
  cashDirection: '自由现金流方向', peRank: '历史估值分位', earningsYield: '盈利收益率',
};

export function DownsideCheck({ trial, original }: {
  trial: DownsideExperiment; original?: EquityDirection | null;
}) {
  const side = trial.direction;
  const band = observedBand(trial.modelId, trial.score);
  return <section className="cj-challenger" aria-label="20 日实验判断">
    <div className="cj-line">
      <h3>20 日实验判断 · {directionLabels[side]}</h3>
      {original && <span>{original === side ? '与综合判断一致' : '与综合判断有分歧'}</span>}
      <Link to="/stocks/research/validation" className="text-link cj-push">核对样本外表现 →</Link>
    </div>
    <p>下跌分数 <b>{(trial.score * 100).toFixed(2)}</b> 分，达到 {(trial.bearAbove * 100).toFixed(2)} 分才看空，
      不超过 {(trial.bullBelow * 100).toFixed(2)} 分才看多。分数用于比较，不能当作下跌概率。</p>
    <div className="cj-drivers">{trial.drivers.map(d => <span key={d.name}>
      {factorNames[d.name] ?? d.name} <b>{d.effect > 0 ? '↑ 推高分数' : '↓ 降低分数'}</b>
    </span>)}</div>
    {band && <p>在独立于本地研究库的 2022–2026 年样本外，{band.min} 至不足 {band.max} 分的 {number(band.n)} 个窗口中，
      后续下跌 {number(band.down)} 次（{pct(band.downPct)}），分布在 {band.days} 个判断日。这个比例来自多家公司。</p>}
    <p>实验模型未通过稳定性检验，单独留档。上方按模型贡献绝对值列出前三项。训练截至 {trial.trainedThrough}，版本 {trial.modelId.slice(0, 8)}。</p>
  </section>;
}
