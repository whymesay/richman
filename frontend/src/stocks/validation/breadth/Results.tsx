import { Link } from 'react-router';
import { ChartNoAxesCombined, Download, Equal } from 'lucide-react';
import { downloadCsv } from '../../../research/downloadCsv';
import { ReturnChart } from '../EquityCurve';
import { coverageLabels, delta, number, pct, rate, validatedChoice } from '../model';
import { useReviewFilters } from '../useReviewFilters';
import { boundText, costs, portfolios, range, references, resultCount, route } from './model';
import type { Book, Quota, Report, Series } from './model';

const paths = ['candidate', 'original', 'candidateLong', 'spy', 'ijr'] as const;
const palette = ['var(--accent-ink)', 'var(--muted)', 'var(--up)', 'var(--line-blue)', 'var(--warn)'];
const compared = ['original', 'candidateLong', 'universe', 'spy', 'ijr'] as const;
const metrics = { bear: '看空', bull: '看多', all: '多空合计' };
const reasons: Record<string, string> = {
  quotas: '每期每组多空数相同', complete: '所有到期结果完整', support: '看空 ≥ 200 次、≥ 30 日',
  recall: '识别实际下跌的比例未降', allCumulative: '累计回报超越全部对照',
  ...references, ...portfolios,
};
const scenarios = {
  base: '买卖各 10 基点，借券年费 3%', zero: '免交易与借券费，仍计入股息', stress: '买卖各 20 基点，借券年费 6%',
};

function quotasCsv(quotas: Quota[]) {
  downloadCsv('breadth-quotas', ['判断日', '样本组', '合格数', '原看空', '原看多', '原中性', '候选看空', '候选看多', '候选中性'],
    quotas.map(q => [q.day, q.group, q.n, ...q.original, ...q.candidate]));
}

function Coverage({ report: r }: { report: Report }) {
  const { cover: c, bounds: b } = r;
  const counts = resultCount(r);
  return <section className="oos-card">
    <div className="oos-title">
      <h2>同一天、同样多的看空和看多判断</h2>
      <button type="button" className="text-link br-icon" onClick={() => quotasCsv(c.quotas)}>
        <Download size={14} aria-hidden /> 导出 {c.quotas.length} 组数量对照
      </button>
    </div>
    <div className="br-check">
      <Equal size={22} aria-hidden />
      <div><b>{number(b.original.bear.n)} → {number(b.candidate.bear.n)} 次看空</b>
        <span>覆盖 {rate(b.candidate.bear.n, c.eligible)} · {r.allDays} 期 × 2 组{c.matched && '全部一致'}</span></div>
      <div><b>{number(b.original.bull.n)} → {number(b.candidate.bull.n)} 次看多</b>
        <span>其余 {number(c.eligible - b.candidate.all.n)} 条中性</span></div>
      <div><b>{number(c.eligible)} 个合格窗口</b>
        <span>占历史成分窗口 {rate(c.eligible, c.planned)} · 含 {c.former} 家已移出公司</span></div>
    </div>
    <div className="oos-split">
      <div>
        <div className="oos-scroll"><table aria-label="全部窗口命中率">
          <thead><tr><th>方向</th><th>原规则</th><th>等覆盖候选</th><th>已知命中增减</th></tr></thead>
          <tbody>{(Object.keys(metrics) as (keyof typeof metrics)[]).map(key => {
            const old = b.original[key], next = b.candidate[key];
            return <tr key={key}><th scope="row">{metrics[key]}</th>
              {[old, next].map((v, i) => <td key={i}><b>{boundText(v)}</b>
                <small>{number(v.hits)} / {number(v.n)}{v.unknown > 0 && ' · 未知 ' + v.unknown}</small></td>)}
              <td>{delta(next.hits - old.hits, ' 次', 0)}</td></tr>;
          })}</tbody>
        </table></div>
        <p>{r.allDays} 个非重叠的 20 交易日窗口。判断后次日开盘入场，到期收盘结算。严格下跌或上涨才算命中，平盘均算错。</p>
      </div>
      <div className="oos-change">
        <h3>能否稳定改善</h3>
        {counts && <div className="br-scores">
          <span><b>{counts.accuracy} / {counts.years} 年</b>看空与多空同时提高</span>
          <span><b>{counts.returns} / {counts.years} 年</b>净收益同时超过两只 ETF</span>
        </div>}
        <p>两项都要求至少 5 年达标，还需通过样本分组与配对区间检验。{r.passed ? '全部条件满足。' : '本次未通过，正式判断沿用原规则。'}</p>
        <div><Link to={route + '&panel=watch&bias=bearish'}>查看 38 家待验证看空及判断依据 →</Link></div>
        <div><Link to={route + '&panel=failures&rule=trial'}>查看候选看空损益与错因 →</Link></div>
        <div><Link to={route + '&panel=replication'}>另看 IWM 持仓和年度模型复核 →</Link></div>
      </div>
    </div>
    {c.missing > 0 && <div className="br-warning" role="note">
      <b>有 {c.missing} 笔结果未知，完整样本未通过。</b>
      上表按未知全部判错和全部判对给出界限。下方诊断只用两组都齐全的 {r.audit.completeDates} 期，
      缺价所在的 {r.gapDates.length} 期所有同窗组合一起跳过。<Link to={route + '&panel=cases&which=any&result=missing'}>查看缺价记录</Link>
      <details><summary>核对缺失行情日期</summary>
        {r.audit.gaps.map(g => <p key={g.symbol + g.signal}><b>{g.symbol} · {g.signal}</b>　{g.dates.join('、')}</p>)}
      </details>
    </div>}
  </section>;
}

function Direction({ report: r, series: s }: { report: Report; series: Series }) {
  const { original: a, candidate: b, switches } = s.summary;
  const pairs = { kept: '共同看空', removed: '撤下的看空', added: '换入的看空' };
  return <section className="oos-card">
    <div className="oos-title"><h2>换股后是否识别出更多下跌</h2><span>完整日期 · {s.summary.days} 期 · {number(s.summary.eligible)} 个窗口</span></div>
    <div className="oos-split">
      <div>
        <div className="oos-scroll"><table aria-label="方向差的配对区间">
          <thead><tr><th>候选对照</th><th>差值</th><th>95% 配对区间</th></tr></thead>
          <tbody>{(Object.keys(references) as (keyof typeof references)[]).map(k =>
            <tr key={k}><th scope="row">{references[k]}</th><td><b>{delta(s.intervals[k].point)}</b></td>
              <td>{range(s.intervals[k])}</td></tr>)}</tbody>
        </table></div>
        <p>空头次数相同，涉及的不同公司由 {a.bearIssuers} 家变为 {b.bearIssuers} 家。
          真实下跌 {number(s.summary.down)} 次，原规则识别 {pct(a.bearRecallPct, 2)}，候选识别 {pct(b.bearRecallPct, 2)}。
          候选同股全多命中 {pct(b.matchedLongPct, 2)}。中性统一补多后，原规则命中 {pct(a.filledPct, 2)}，候选 {pct(b.filledPct, 2)}。</p>
      </div>
      <div className="oos-change">
        {(Object.keys(pairs) as (keyof typeof pairs)[]).map(k => <div className="oos-mark" key={k}>
          <div><Link to={route + '&panel=cases&which=' + k + (r.gapDates.length ? '&scope=complete' : '')}>{pairs[k]} ↗</Link>
            <span>{switches[k].hits} / {switches[k].calls}</span><b>{rate(switches[k].hits, switches[k].calls)}</b></div>
          <div className="oos-track"><i style={{ width: pct(100 * switches[k].hits / (switches[k].calls || 1)) }} /></div>
        </div>)}
        <small>短线标出 50%。增加的命中数来自换入与撤下的差额。</small>
      </div>
    </div>
    <p>将同一判断日的全部股票一起抽取，连续 3 期为一区块，循环重采样 5,000 次。区间跨过零时，不能确认方向改善。A、B 共享市场日期。</p>
  </section>;
}

function Wealth({ report: r, series: s }: { report: Report; series: Series }) {
  const { query, change } = useReviewFilters('breadth');
  const cost = validatedChoice(query.get('cost'), costs, 'base');
  const points = r.curves[cost], gains = s.costs[cost];
  const dates = [s.start, ...points.map(row => row[0])];
  const omitted = [...new Set(r.cover.quotas.map(q => q.day))].flatMap((d, i) => r.gapDates.includes(d) ? [i+1] : []);
  const labels = paths.map(k => portfolios[k]);
  return <section className="oos-card">
    <div className="oos-title">
      <h2>扣费后组合与双基准</h2>
      <div className="oos-totals" role="group" aria-label="成本假设">
        {(Object.keys(costs) as (keyof typeof costs)[]).map(k =>
          <button type="button" key={k} aria-pressed={cost === k} onClick={() => change('cost', k === 'base' ? '' : k)}>{costs[k]}</button>)}
      </div>
    </div>
    <div className="oos-takeaway">
      <b>{scenarios[cost]}。</b> {r.diagnosticOnly && '阴影区主动组合与同窗基准都持现金，连续持有的 ETF 保持持仓。'}
      {cost !== 'base' && '本图表仅作成本敏感性对照，年度检验和通过条件仍按标准成本。'}
    </div>
    <div className="oos-returns">
      <ReturnChart dates={dates} labels={labels} colors={palette} omitted={omitted}
        series={paths.map((_, i) => [0, ...points.map(row => Number(row[i+1]))])} />
      <table aria-label="累计净回报与最大回撤">
        <thead><tr><th>组合</th><th>累计净回报</th><th>期末最大回撤</th></tr></thead>
        <tbody>{(Object.keys(portfolios) as Book[]).map(k => <tr key={k}>
          <th scope="row">{portfolios[k]}</th><td><b>{delta(gains[k], '%')}</b></td>
          <td>{pct(r.drawdowns[cost][k] ?? null, 2)}</td></tr>)}</tbody>
      </table>
    </div>
    <p>每期等权持有所有有方向的股票，多空合计本金 100%。同股全多将候选选中的所有股票改为做多。
      现金股息多头收、空头付，借券费按自然日。SPY 跟踪大盘，IJR 跟踪小盘。持有对照只买卖一次，股息留现金。
      未计借券可得性、额外冲击、税费或盘中风险。</p>
    {cost === 'base' && r.contributions && <div className="br-contributions">
      <h3>盈亏变化来自哪一侧</h3>
      <div className="oos-scroll"><table aria-label="平均每期损益来源">
        <thead><tr><th>占每期总本金</th><th>原规则</th><th>候选</th><th>贡献变化</th></tr></thead>
        <tbody>{(['bullish', 'bearish', 'mean'] as const).map((k, i) => {
          const { original, candidate } = r.contributions!;
          return <tr key={k}><th scope="row">{['多头', '空头', '平均每期净收益'][i]}</th>
            <td>{delta(original[k], '%', 3)}</td><td>{delta(candidate[k], '%', 3)}</td>
            <td><b>{delta(candidate[k] - original[k], ' pp', 3)}</b></td></tr>;
        })}</tbody>
      </table></div>
      <p>先按每期实际多空仓位分摊损益，再按日期等权平均。两侧可以相加，无法直接加总成复利回报。</p>
    </div>}
    <details className="br-more"><summary>逐期超额与区间稳健性 · 标准成本</summary>
      <div className="oos-scroll"><table aria-label="单期收益差">
        <thead><tr><th>候选减去</th><th>单期均值差</th><th>95% 区间 · 3 期</th><th>区块 1 期</th><th>区块 6 期</th></tr></thead>
        <tbody>{compared.map(k => <tr key={k}><th scope="row">{portfolios[k]}</th>
          <td>{delta(s.intervals[k].point)}</td><td>{range(s.intervals[k])}</td>
          <td>{r.sensitivity && range(r.sensitivity['1'][k])}</td><td>{r.sensitivity && range(r.sensitivity['6'][k])}</td>
        </tr>)}</tbody>
      </table></div>
      <p>主区间使用连续 3 期。稳定跑赢要求全部五组区间下界高于零。均值差与累计复利回报的差值口径不同。</p>
    </details>
  </section>;
}

function Stability({ report: r, series: s }: { report: Report; series: Series }) {
  const samples = r.groups;
  const gates = r.gates;
  if (!samples || !gates) return null;
  return <section className="oos-card">
    <div className="oos-title"><h2 className="br-icon"><ChartNoAxesCombined size={17} aria-hidden /> 分年与分组复核</h2>
      <span>按判断日归年 · 标准成本 · 完整日期</span></div>
    <div className="oos-scroll"><table aria-label="分年与分组复核">
      <thead><tr><th>区间</th><th>期数</th><th>看空命中 · 原 → 新</th><th>多空命中 · 原 → 新</th>
        <th>原规则</th><th>候选</th><th>SPY 同窗</th><th>IJR 同窗</th></tr></thead>
      <tbody>{[...s.years.map(y => ({ ...y, label: String(y.year) })),
        ...Object.entries(samples).map(([k, g]) => ({ ...g.summary, label: k + ' 组', netPct: g.netPct }))].map(y =>
        <tr key={y.label}><th scope="row">{y.label}</th><td>{y.days}</td>
          <td>{y.original.bearHits} → {y.candidate.bearHits} / {y.candidate.bear}</td>
          <td>{rate(y.original.hits, y.original.calls)} → {rate(y.candidate.hits, y.candidate.calls)}</td>
          {(['original', 'candidate', 'spy', 'ijr'] as const).map(k => <td key={k}>{delta(y.netPct[k], '%')}</td>)}
        </tr>)}</tbody>
    </table></div>
    <p>两组按公司编号事前划分，分别在组内排序，不能当成两段独立市场历史。2021 年从 4 月起，2026 年止于 12 月 24 日。回报未年化。</p>
    <details className="br-more"><summary>查看逐项通过条件与样本缺口</summary>
      <div className="br-cols">{(['direction', 'returns'] as const).map(k => <div key={k}>
        <h3>{k === 'direction' ? '方向改善' : '稳定跑赢'}</h3>
        <ul className="oos-gates">{Object.entries(gates[k]).map(([condition, ok]) =>
          <li key={condition}>
            <span className={ok ? 'oos-pass' : undefined}>{ok ? '满足' : '未满足'}</span>
            {condition === 'groups' ? 'A、B 两组都达标' : condition === 'years' ? '至少 5 年达标'
              : reasons[condition] ?? condition}
          </li>)}</ul>
      </div>)}</div>
      <p>所有差值都要求配对区间下界大于零，且不能缺价。方向与收益的全部条件必须同时满足才可通过。</p>
      <div className="br-tags">{Object.entries(r.cover.reasons).sort((a, b) => b[1] - a[1]).map(([key, n]) =>
        <span key={key}>{coverageLabels[key] ?? key} <b>{number(n)}</b></span>)}</div>
      <p>历史成分取自固定版本，无法映射或取不到历史行情的退市股票会带来幸存者偏差。剔除与旧样本重叠的公司也会排除部分后来进入大中盘的股票。不能外推至整个小盘指数。</p>
      <p>研究方案 SHA-256 <code>{r.protocolSha}</code><br />预测表 SHA-256 <code>{r.ledgerSha}</code></p>
    </details>
  </section>;
}

export default function Results({ report }: { report: Report }) {
  return <>
    <Coverage report={report} />
    {report.overall ? <>
      <Direction report={report} series={report.overall} />
      <Wealth report={report} series={report.overall} />
      <Stability report={report} series={report.overall} />
    </> : <p>完整日期不足，未计算组合收益与配对区间。</p>}
  </>;
}
