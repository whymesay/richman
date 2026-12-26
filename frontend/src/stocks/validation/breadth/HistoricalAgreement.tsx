import { Link } from 'react-router';
import type { EquityDirection } from '../../contract';
import { delta, number, pct, rate } from '../model';
import { route } from './model';
import { samples } from './pending';
import type { Prospect } from './pending';
import raw from '../data/agreement.json?raw';

type Sample = Prospect['sample'];
type Breakdown = {
  fixed: EquityDirection | 'all'; calls: number; issuers: number; dates: number; years: number;
  winningYears: number; hit: number; profit: number; loss10: number; mean: number | null;
};
const archive: Record<Sample, Breakdown[]> = JSON.parse(raw);
const groups = ['small', 'iwm'] as const;
const captions = { all: '全部原规则看空', bearish: '两者都看空', neutral: '固定候选中性', bullish: '固定候选看多' };

function link(sample: Sample, fixed: Breakdown['fixed']) {
  const path = sample === 'small' ? '&panel=cases&scope=complete&which=' : '&panel=replication&view=cases&scope=complete&side=';
  const choice = { all: 'original', bullish: 'opposite', neutral: 'unconfirmed', bearish: sample === 'small' ? 'kept' : 'both' };
  return route + path + choice[fixed];
}

export default function HistoricalAgreement() {
  return <details className="br-comparison">
    <summary>两套规则都看空时，历史上扣费后能赚钱吗？</summary>
    <p>以下均为原规则看空，按固定候选当时的方向分组。只看完整日期，IWM 样本剔除有缺价的整期。
      全部历史数据都参与分组，与下方清单的筛选无关。</p>
    {groups.map(key => <div key={key}>
      <h3>{samples[key]} · {archive[key][0].dates} 期</h3>
      <div className="oos-scroll">
        <table aria-label={samples[key] + '看空一致性对照'}>
          <thead><tr><th>历史分组</th><th>笔数 / 占比</th><th>实际下跌</th><th>净盈利</th>
            <th>平均净回报</th><th>净亏 ≥ 10%</th><th>均值为正年份</th></tr></thead>
          <tbody>{archive[key].map(r => <tr key={r.fixed}>
            <th scope="row"><Link to={link(key, r.fixed)}>{captions[r.fixed]} ↗</Link></th>
            <td>{number(r.calls)} / {pct(100*r.calls/archive[key][0].calls)}</td>
            <td>{number(r.hit)} · {rate(r.hit, r.calls)}</td>
            <td>{number(r.profit)} · {rate(r.profit, r.calls)}</td>
            <td><b>{delta(r.mean, '%')}</b></td><td>{r.loss10} 笔</td><td>{r.winningYears} / {r.years}</td>
          </tr>)}</tbody>
        </table>
      </div>
    </div>)}
    <p>净回报逐笔等权，买卖各 10 基点，借券按年 3%，空头代付股息。按判断年份统计当年逐笔均值为正的年数。
      两批共同看空的平均净回报均为负。单看共同信号会丢掉约七成原看空记录，因此不能据此声称提高了等覆盖命中率。
      这是事后分组，同日股票受共同市场影响。点分组可看历史逐笔。</p>
  </details>;
}
