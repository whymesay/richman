import type { ReactNode } from 'react';
import { Link } from 'react-router';
import { Activity, Download } from 'lucide-react';
import { downloadCsv } from '../../../research/downloadCsv';
import { number, pct, rate } from '../model';
import { route } from './model';
import type { Interval } from './model';
import raw from '../data/volatility/exposure.json?raw';

const groups = { small: '小盘主检验', iwm: 'IWM 补充复核' };
const events = {
  spike: ['盘中逆向涨 ≥ 10%', 'spike'], loss: ['做空净亏 ≥ 10%', 'tail'],
  gain: ['做空净赚 ≥ 10%', 'largeGain'], miss: ['到期股价未跌', 'missed'],
};
type Sample = keyof typeof groups;
type Key = keyof typeof events;
type Metric = Interval & { n: number; dates: number };
type Reading = { days: number; n: number; missing: number; events: Record<Key, Metric> };
const data: Record<Sample, Reading> = JSON.parse(raw);
const samples = Object.keys(groups) as Sample[];
const keys = Object.keys(events) as Key[];

function download() {
  downloadCsv('residual-volatility-63', ['样本', '原规则看空', '波动缺失', '事件', '出现次数', '可比日期', 'AUC%', '下界%', '上界%'],
    samples.flatMap(k => keys.map(label => {
      const v = data[k].events[label];
      return [groups[k], data[k].n, data[k].missing, events[label][0], v.n, v.dates, v.point, v.low, v.high];
    })));
}

function Marker({ value: v }: { value: Metric }) {
  if (v.low == null || v.high == null || v.point == null) return <>资料不足</>;
  return <>
    <div className="br-interval" aria-hidden>
      <i style={{ left: v.low + '%', width: (v.high - v.low) + '%' }} />
      <b style={{ left: v.point + '%' }} />
    </div>
    <small>{pct(v.low, 2)} 至 {pct(v.high, 2)}</small>
  </>;
}

function RiskSample({ sample }: { sample: Sample }) {
  const s = data[sample];
  const target = sample === 'small' ? '&panel=cases&which=original' : '&panel=replication&view=cases&side=original';
  const next = sample === 'small' ? '&panel=forward&side=original' : '&panel=replication&view=waiting&model=original&side=bearish';
  return <section className="oos-card">
    <div className="oos-title">
      <h2>{groups[sample]} · {number(s.n)} 次原规则看空</h2>
      <Link to={route + next}>查看这批股票的前瞻读数 →</Link>
    </div>
    <div className="oos-scroll"><table aria-label={groups[sample] + '波动风险'}>
      <thead><tr><th>持有期间的结果</th><th>出现次数</th><th>占比</th><th>可比日期</th><th>排序 AUC</th><th>99.375% 区间</th></tr></thead>
      <tbody>{keys.map(label => {
        const v = s.events[label];
        return <tr key={label}>
          <th scope="row"><Link to={route + target + '&scope=complete&result=' + events[label][1]}>{events[label][0]} ↗</Link></th>
          <td>{v.n}</td><td>{rate(v.n, s.n - s.missing)}</td><td>{v.dates} / {s.days}</td>
          <td><b>{pct(v.point, 2)}</b></td><td><Marker value={v} /></td>
        </tr>;
      })}</tbody>
    </table></div>
    <p>仅统计完整日期，特有波动缺失 {s.missing} 笔。点左列核对当时判断和真实行情，多个情形可重叠。
      {sample === 'iwm' && '补充复核整组排除 2025-11-20 的判断。'}</p>
  </section>;
}

export default function VolatilityReview({ navigation }: { navigation: ReactNode }) {
  return <>
    <div className="oos-summary">
      <div>
        <div className="oos-kicker"><Activity size={16} aria-hidden /> 事后探索 · 20 日持有期</div>
        <h2>波动越高，空头大赚与大亏都更常见</h2>
        <p>两批原规则看空都出现这个现象。波动对股价是否下跌没有可靠区分力，正式判断只显示风险读数。</p>
      </div>
      <div className="oos-stamp"><b>63</b> 个交易日<small>截至判断日 · 个股相对 SPY 的日波动</small></div>
    </div>
    {navigation}
    <section className="oos-card">
      <div className="oos-title"><h2>如何读这项风险指标</h2>
        <button type="button" className="text-link br-icon" onClick={download}><Download size={14} aria-hidden /> 导出两批结果</button>
      </div>
      <p>取连续 64 个交易日的收盘价，计算 63 个日对数收益。用 SPY 的涨跌解释个股涨跌，剩余部分的标准差就是特有波动，按日显示，未年化。</p>
      <div className="oos-takeaway">同一天从原规则看空中，选一只发生该事件的股票和一只没发生的。AUC 衡量前者波动更高的配对比例。
        横条中心为 50%，圆点为估计值。AUC 不能当作单股亏损概率。</div>
      <details className="br-more"><summary>查看统计口径和局限</summary>
        <p>每个判断日合并 A、B 两组，波动相同各计一半。只在有正反案例的日期计算 AUC，再按日期等权。
          按所有完整日期每 3 期循环区块重采样 10,000 次，8 项作多重比较校正。两批市场时期重叠，未合并计算。
          先看过方向模型结果再提出本问题，仍需用未来独立样本验证。未按波动筛除任何交易。</p>
        <p>价格相对次日入场开盘比较。单笔净盈亏计入股息、双边各 10 基点和借券年费 3%。实际成交、借券可得性和借券费可能不同。</p>
      </details>
    </section>
    {samples.map(s => <RiskSample key={s} sample={s} />)}
  </>;
}
