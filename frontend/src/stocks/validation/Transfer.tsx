import { lazy, Suspense } from 'react';
import { Link } from 'react-router';
import type { Study, TrialMetrics, StudyGroup } from './model';
import { delta, number, pct, rate, coverageLabels } from './model';
import type { ShortSummary } from './risk';
import raw from './data/transfer.json?raw';
import etf from './data/ijh.json';

const Cases = lazy(() => import('./TransferCases'));
type Test = {
  full: StudyGroup; portfolio: Study['portfolio']; intervals: Study['intervals'];
  years: { year: number; eligible: number; original: TrialMetrics; candidate: TrialMetrics; ahead: boolean }[];
};
type Replication = {
  through: string; modelSha: string; sampleSha: string; pool: number; former: number; fixed: Test; ranked: Test;
  windows: Record<string, number>; shorts: Record<'original' | 'fixed' | 'ranked', ShortSummary>;
  gates: Record<'coverage' | 'years' | 'precision' | 'improvement', boolean>; passed: boolean;
};
export const replication: Replication = JSON.parse(raw);

function difference(interval: Study['intervals'][string]) {
  return delta(interval.low, '') + ' 至 ' + delta(interval.high, '') + ' 个百分点';
}

export function ReplicationLink() {
  const { ranked } = replication;
  return <div className="oos-replication">
    <div>
      <b>看空次数相同，还能提高命中率吗？</b>
      <p>另用 {ranked.full.issuers} 家中盘股复核。每天保留原规则的多空次数，只改变股票排序。
        看空命中率差为 {delta(ranked.intervals.bearVsOld.point)}，95% 区间为 {difference(ranked.intervals.bearVsOld)}。</p>
    </div>
    <Link to="?tab=external">查看中盘股复核 →</Link>
  </div>;
}

function Strategy({ title, stats, profit, cross }: {
  title: string; stats: TrialMetrics; profit: number; cross: ShortSummary;
}) {
  return <tr>
    <th scope="row">{title}</th>
    <td>{number(stats.bearHits)} / {number(stats.bear)}</td><td>{stats.bearDays}</td>
    <td><b>{pct(stats.bearPrecisionPct, 2)}</b></td><td>{pct(stats.bearRecallPct, 2)}</td>
    <td>{rate(cross.profitable, cross.cases)}</td><td>{delta(cross.netMeanPct, '%')}</td>
    <td>{delta(profit, '%')}</td>
  </tr>;
}

function Pass({ ok }: { ok: boolean }) {
  return <span className={ok ? 'oos-pass' : undefined}>{ok ? '通过' : '未过'}</span>;
}

export function Transfer({ study }: { study: Study }) {
  const { fixed, ranked, pool, former, gates, windows, shorts } = replication;
  const stats = ranked.full;
  const diff = ranked.intervals.bearVsOld;
  const annual = ranked.years.filter(y => y.ahead).length;
  const precision = ranked.intervals.bearVsHalf;
  if (study.modelSha !== replication.modelSha || study.through !== replication.through || etf.sampleSha !== replication.sampleSha) {
    return <p role="alert">模型版本或数据日期不一致，已暂停显示中盘股复核。</p>;
  }
  return <>
    <section className="oos-card">
      <div className="oos-title"><h2>换一批公司，固定看空次数</h2>
        <span>{stats.issuers} 家 · {stats.days} 个判断日 · {number(stats.eligible)} 个 20 日窗口</span></div>
      <p>这批股票来自标普 400 历史成分。排除了首轮大盘股和早期 16 家公司的代码及公司编号。
        使用原有权重与阈值，时间仍为 2022–2026 年。这是看过首轮结果后的追加复核，两批结果分别报告。</p>
      <div className="oos-kpis">
        <div>原规则看空命中<strong>{pct(stats.original.bearPrecisionPct, 2)}</strong>
          <small>{number(stats.original.bearHits)} / {number(stats.original.bear)} 次</small></div>
        <div>同次数排序命中<strong>{pct(stats.candidate.bearPrecisionPct, 2)}</strong>
          <small>{number(stats.candidate.bearHits)} / {number(stats.candidate.bear)} 次</small></div>
        <div>看空命中率差<strong>{delta(diff.point)}</strong>
          <small>95% 区间 {delta(diff.low, '')} 至 {delta(diff.high, '')}</small></div>
        <div>严格改善的年份<strong>{annual} / {ranked.years.length}</strong>
          <small>按判断日归属年份</small></div>
      </div>
      <div className="oos-takeaway"><b>{replication.passed ? '达到本次排序检验门槛' : '未能证明排序稳定改善看空判断'}。</b>
        每天先用原规则确定多空数量，再按下跌分从高到低分配相同数量的空头，从低到高分配多头。
        排序会强制选股，仅用于检验区分能力。固定阈值一行保留实验模型真实发出的方向。</div>
      <div className="oos-scroll"><table>
        <caption className="sr-only">中盘股原规则、冻结模型与同次数排序</caption>
        <thead><tr><th>方法</th><th>看空命中 / 次数</th><th>看空天数</th><th>看空命中率</th><th>下跌识别率</th>
          <th>做空盈利率</th><th>单笔空头净回报</th><th>多空组合累计</th></tr></thead>
        <tbody>
          <Strategy title="原规则" stats={stats.original} profit={ranked.portfolio.original.netPct} cross={shorts.original} />
          <Strategy title="固定阈值" stats={fixed.full.candidate} profit={fixed.portfolio.candidate.netPct} cross={shorts.fixed} />
          <Strategy title="同次数排序" stats={stats.candidate} profit={ranked.portfolio.candidate.netPct} cross={shorts.ranked} />
        </tbody>
      </table></div>
      <p>股价下跌共 {number(stats.down)} 次，占合格窗口的 {pct(stats.baseDownPct, 2)}。单笔回报为每次假设做空后的净回报均值。
        组合按期复利，每次开平合计 {pct(study.costs.roundTripPct, 2)}，年化借券费 {pct(study.costs.borrowYearPct)}，股息按方向收付。
        同期全池等权 {delta(ranked.portfolio.universe.netPct, '%')}，SPY 同窗 {delta(ranked.portfolio.spy.netPct, '%')}，
        SPY 连续持有 {delta(ranked.portfolio.buyHoldPct, '%')}。</p>
      <p>补充对照用跟踪标普中盘 400 的 <a href="https://www.ishares.com/us/products/239763/ishares-core-s-p-mid-cap-etf" target="_blank" rel="noreferrer">IJH</a>，
        同窗累计 {delta(etf.sameWindows.netPct, '%')}，连续持有 {delta(etf.passivePct, '%')}。
        固定阈值组合相对 IJH 同窗的每期净回报差为 {delta(etf.fixed.point)}，95% 区间为 {difference(etf.fixed)}。这项比较不参与通过判定。</p>
    </section>
    <section className="oos-card">
      <div className="oos-title"><h2>逐年看空命中</h2><span>{Object.values(gates).filter(Boolean).length} / 4 项通过 · 需全部通过</span></div>
      <div className="oos-split">
        <div className="oos-scroll"><table>
          <thead><tr><th>年份</th><th>原规则</th><th>固定阈值</th><th>同次数排序</th><th>排序相对原规则</th></tr></thead>
          <tbody>{ranked.years.map(({ year, original, candidate }, i) => <tr key={year}>
            <th scope="row">{year}</th><td>{pct(original.bearPrecisionPct, 2)}</td>
            <td>{pct(fixed.years[i].candidate.bearPrecisionPct, 2)}</td><td>{pct(candidate.bearPrecisionPct, 2)}</td>
            <td>{delta(candidate.bearPrecisionPct == null || original.bearPrecisionPct == null ? null :
              candidate.bearPrecisionPct - original.bearPrecisionPct)}</td>
          </tr>)}</tbody>
        </table></div>
        <ul className="oos-gates">
          <li><Pass ok={gates.coverage} />看空至少 200 次且分布于至少 30 个判断日</li>
          <li><Pass ok={gates.years} />至少 4 年严格超过原规则</li>
          <li><Pass ok={gates.precision} />看空命中率的区间下界高于 50%</li>
          <li><Pass ok={gates.improvement} />看空命中率差的区间下界高于零</li>
        </ul>
      </div>
      <p>同次数排序的看空命中率减去 50%，95% 区间为 {difference(precision)}。相对原规则的命中率差区间为 {difference(diff)}。
        两者都按连续 {study.resampling.block} 个判断日整组重采样 {number(study.resampling.draws)} 次。破折号表示当年没有看空判断。</p>
      <div className="oos-scroll"><table>
        <caption className="sr-only">方向命中率和净回报与同股同日始终看多比较</caption>
        <thead><tr><th>方法</th><th>方向覆盖</th><th>多空合计</th><th>同股同日全多</th><th>命中差</th>
          <th>同股全多累计</th><th>多空累计</th></tr></thead>
        <tbody>{([['固定阈值', fixed], ['同次数排序', ranked]] as const).map(([title, view]) => {
          const a = view.full.candidate;
          return <tr key={title}><th scope="row">{title}</th><td>{pct(a.coveragePct, 2)}</td><td>{pct(a.accuracyPct, 2)}</td>
            <td>{pct(a.matchedLongPct, 2)}</td><td>{delta(a.leadPp)}</td><td>{delta(view.portfolio.candidateLong.netPct, '%')}</td>
            <td>{delta(view.portfolio.candidate.netPct, '%')}</td></tr>;
        })}</tbody>
      </table></div>
    </section>
    <Suspense fallback={<p role="status">读取中盘股逐笔判断…</p>}><Cases years={ranked.years.map(y => y.year)} /></Suspense>
    <details className="oos-card oos-method">
      <summary>中盘股样本来源与缺口</summary>
      <p>使用<a href="https://github.com/arielNacamulli/pitindex/tree/be2a210bcdfb3c90dfee34b2eeb1baf24f9ce978" target="_blank" rel="noreferrer">历史成分变动</a>，
        候选 {pool} 家，合格样本中有 {former} 家已被移出。排除与大盘股重叠的公司也排除了部分后来升入大盘股指数的公司。
        成分变更日期可能不完整，退市行情缺失和财报可比性要求都会影响覆盖，结果不能代表所有中盘股。</p>
      <div className="oos-counts">{Object.entries(windows).sort((a, b) => b[1] - a[1]).map(([key, n]) =>
        <span key={key}>{coverageLabels[key] ?? key} <b>{number(n)}</b></span>)}</div>
      <p>在评估是否有到期价格前完成排序，缺价不补位。模型摘要 {replication.modelSha.slice(0, 16)} · 检验文件摘要 {replication.sampleSha.slice(0, 16)}</p>
    </details>
  </>;
}
