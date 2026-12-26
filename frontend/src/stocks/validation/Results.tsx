import { Link, useSearchParams } from 'react-router';
import { Check, Dot } from 'lucide-react';
import { ReplicationLink } from './Transfer';
import { EquityCurve } from './EquityCurve';
import type { Group, Study, StudyGroup, TrialMetrics } from './model';
import { coverageLabels, delta, groupOptions, number, pct, rate, validatedChoice } from './model';
import { risk } from './risk';

const intervals = {
  lead: '方向命中率 − 同股同日全多',
  bearVsHalf: '看空命中率 − 50%',
  bearVsOld: '看空命中率 − 原规则',
  allVsOld: '全窗口命中率 − 原规则',
  returnVsLong: '每期净回报 − 同股同日全多',
  returnVsSpy: '每期净回报 − SPY 同窗',
};
const rules: Record<string, string> = {
  coverage: '方向覆盖率至少 10%', bearSupport: '看空至少 200 次、覆盖 30 天且保留原次数的一半',
  years: '5 年中至少 4 年领先', phases: '20 个起点中至少 15 个领先',
  unseen: '预留公司领先且看空命中超过 50%', passive: '净回报超过连续持有 SPY',
};
function Metric({ label, value, hint }: { label: string; value: string; hint: string }) {
  return <div><span>{label}</span><strong>{value}</strong><small>{hint}</small></div>;
}

function Comparison({ group, scope }: { group: StudyGroup; scope: Group }) {
  const a = group.candidate;
  const b = group.original;
  const nets = risk[scope];
  const loss = nets.candidate.worst;
  const cases = '?tab=bears' + (scope === 'full' ? '' : '&group=' + scope);
  const rows: [string, (s: TrialMetrics) => string, string][] = [
    ['看空命中', s => pct(s.bearPrecisionPct, 2), '看空后股价严格下跌'],
    ['看空样本', s => number(s.bearHits) + ' / ' + number(s.bear), '命中次数 / 看空次数'],
    ['下跌识别率', s => pct(s.bearRecallPct, 2), '实际下跌中提前看空的比例'],
    ['看空后跑输 SPY', s => rate(s.bearRelativeHits, s.bear), '可能仍在上涨'],
    ['看空后股价涨跌中位数', s => delta(s.bearMedianPct, '%'), '原股价涨跌，未反转符号'],
    ['看多命中', s => rate(s.bullHits, s.bull), '看多后股价严格上涨'],
    ['多空合计命中', s => pct(s.accuracyPct), '排除中性，平盘算错'],
    ['同股同日始终看多', s => pct(s.matchedLongPct), '各自有方向的窗口'],
    ['方向覆盖率', s => pct(s.coveragePct), '有方向 / 合格窗口'],
    ['全窗口命中', s => pct(s.filledPct, 2), '双方都把中性补作看多'],
  ];
  return <>
    <div className="oos-kpis">
      <Metric label="实验看空命中" value={pct(a.bearPrecisionPct, 2)} hint={number(a.bearHits) + ' / ' + number(a.bear) + ' 次 · 原规则 ' + pct(b.bearPrecisionPct, 2)} />
      <Metric label="下跌识别率" value={pct(a.bearRecallPct, 2)} hint={'识别 ' + number(a.bearHits) + ' / ' + number(group.down) + ' 次下跌'} />
      <Metric label="多空合计命中" value={pct(a.accuracyPct, 2)} hint={number(a.hits) + ' / ' + number(a.calls) + ' 次 · 覆盖 ' + pct(a.coveragePct)} />
      <Metric label="相对同窗全多" value={delta(a.leadPp)} hint={'同股同日看多命中 ' + pct(a.matchedLongPct, 2)} />
    </div>
    <div className="oos-takeaway">
      看空次数从 <b>{number(b.bear)}</b> 次减至 <b>{number(a.bear)}</b> 次，下跌识别率从 {pct(b.bearRecallPct, 2)} 降至 {pct(a.bearRecallPct, 2)}。
      {scope === 'full' ? '2022 年实验模型没有发出看空判断。' : '本组看空次数少，命中率容易受个别股票影响。'}
    </div>
    <div className="oos-split">
      <div className="oos-scroll"><table className="oos-metrics">
        <caption className="sr-only">实验模型与原规则的命中率和覆盖率</caption>
        <thead><tr><th>指标</th><th>原规则</th><th>实验模型</th><th>口径</th></tr></thead>
        <tbody>{rows.map(([label, render, tip]) => <tr key={label}>
          <th scope="row">{label}</th><td>{render(b)}</td><td><b>{render(a)}</b></td><td>{tip}</td>
        </tr>)}</tbody>
      </table></div>
      <aside className="oos-change">
        <h3>哪些看空判断变了</h3>
        {([['kept', '两者都看空'], ['added', '新增看空'], ['removed', '取消看空']] as const).map(([key, title]) => {
          const row = group.switches[key];
          return <div className="oos-mark" key={key}>
            <div><b>{title}</b><span>后续下跌 {number(row.hits)} / {number(row.calls)}</span><b>{rate(row.hits, row.calls)}</b></div>
            <div className="oos-track"><i style={{ width: (row.calls ? 100 * row.hits / row.calls : 0) + '%' }} /></div>
          </div>;
        })}
        <p>实验看空涉及 {a.bearIssuers} 家公司和 {a.bearDays} 个判断日。按每次看空的日期匹配，同期股票池平均下跌比例为 {pct(a.bearMarketDownPct)}。
          看空后股价最大涨幅为 {delta(a.worstBearRisePct, '%')}。</p>
        <p>实验看空扣费后盈利 <b>{nets.candidate.profitable} / {a.bear}</b> 次，平均每笔 <b>{delta(nets.candidate.netMeanPct, '%')}</b>，
          原规则平均 {delta(nets.original.netMeanPct, '%')}。这里按单笔等权，组合回报另按日期计算。</p>
        {loss && <p><Link to={cases + '&result=loss&q=' + encodeURIComponent(loss.symbol) + '&exact=1&year=' + loss.date.slice(0, 4)}>
          最大单笔亏损 · {loss.symbol} · {loss.date} · {delta(loss.netPct, '%')} ↗</Link></p>}
      </aside>
    </div>
  </>;
}

function Gates({ study }: { study: Study }) {
  const { gates, resampling } = study;
  const passed = Object.values(gates).filter(Boolean).length;
  const n = Object.keys(gates).length;
  return <section className="oos-card">
    <div className="oos-title"><h2>稳定性检验</h2><span>{passed} / {n} 项通过 · 需全部通过</span></div>
    <div className="oos-split">
      <div className="oos-scroll"><table>
        <caption className="sr-only">全样本外配对差的区块重采样区间</caption>
        <thead><tr><th>配对差 · 百分点</th><th>估计值</th><th>95% 区间</th></tr></thead>
        <tbody>{Object.entries(intervals).map(([key, text]) => {
          const row = study.intervals[key];
          return <tr key={key}><th scope="row">{text}</th><td>{delta(row.point, '')}</td>
            <td className={gates[key] ? 'oos-pass' : ''}>{delta(row.low, '')} 至 {delta(row.high, '')}</td></tr>;
        })}</tbody>
      </table></div>
      <ul className="oos-gates">{Object.entries(rules).map(([key, label]) =>
        <li key={key}><span className={gates[key] ? 'oos-pass' : ''}>
          {gates[key] ? <Check size={15} /> : <Dot size={18} />}{gates[key] ? '通过' : '未过'}</span>{label}</li>)}</ul>
    </div>
    <p>六组区间下界都要高于零。将同一天的全部股票一起抽样，连续 {resampling.block} 期为一组，共 {number(resampling.draws)} 次。
      同一天的行情可能一起涨跌，不能将所有股票当作相互独立的观察。</p>
  </section>;
}

function Years({ study }: { study: Study }) {
  const ahead = study.years.filter(y => (y.candidate.leadPp ?? 0) > 0).length;
  return <section className="oos-card">
    <div className="oos-title"><h2>逐年对比</h2><span>按判断日归属 · {ahead} / {study.years.length} 年超过同股同日看多</span></div>
    <div className="oos-scroll"><table>
      <caption className="sr-only">样本外 20 日逐年命中及领先幅度</caption>
      <thead><tr><th>年份</th><th>原规则看空</th><th>实验看空</th><th>看空命中 / 次数</th>
        <th>多空合计</th><th>同窗全多</th><th>命中差</th></tr></thead>
      <tbody>{study.years.map(({ year, original, candidate: a }) =>
        <tr key={year}><th scope="row"><Link to={'?tab=bears&year=' + year + (!a.bear ? '&which=original' : '')}>{year} ↗</Link></th>
          <td>{pct(original.bearPrecisionPct)}</td><td>{pct(a.bearPrecisionPct)}</td><td>{a.bearHits} / {a.bear}</td>
          <td>{pct(a.accuracyPct)}</td><td>{pct(a.matchedLongPct)}</td>
          <td className={(a.leadPp ?? 0) > 0 ? 'oos-pass' : ''}>{delta(a.leadPp)}</td></tr>)}</tbody>
    </table></div>
    <div className="oos-phase-title">
      <span>平移 0 至 19 个交易日</span>
      <b>{study.phases.filter(p => (p.leadPp ?? 0) > 0).length} / 20 个起点领先同窗全多</b>
    </div>
    <div className="oos-phases">{study.phases.map(p => <div key={p.phase} data-positive={(p.leadPp ?? 0) > 0}>
      <span>+{p.phase} 日</span><b>{delta(p.leadPp, '', 1)}</b>
    </div>)}</div>
    <p>每格为方向命中率相对该起点同窗全多的差，单位为百分点。起点之间存在重叠，主结果只取 +0 日。</p>
  </section>;
}

function Method({ study }: { study: Study }) {
  const c = study.coverage;
  const t = study.training;
  const all = c.membershipWindows;
  return <details className="oos-card oos-method">
    <summary>查看取样、训练与数据缺口</summary>
    <p>从 2014 年起按当时的<a href="https://github.com/fja05680/sp500" target="_blank" rel="noreferrer">标普 500 成员</a>取样，
      排除前次研究的 16 家公司与重复股类。股票使用拆股调整的
      <a href="https://finance.yahoo.com/quote/SPY/history/" target="_blank" rel="noreferrer"> Yahoo Finance 日线</a>，
      <a href="https://www.sec.gov/search-filings/edgar-application-programming-interfaces" target="_blank" rel="noreferrer"> SEC 财报</a>在披露日之后才用于判断。
      固定每 20 个交易日一次，收盘判断，从下一交易日开盘算到第 20 日收盘。</p>
    <p>样本外先按历史成分计数，剔除前次公司 {number(all.prior)} 段、重复股类 {number(all.secondClass)} 段、
      未匹配或身份含糊 {number((all.unmapped || 0) + (all.identity || 0))} 段，余下 {number(all.mapped)} 段。
      合格样本含 {c.former} 家后来已移出的公司，部分退市股缺少日线。盈利非正、银行等缺乏可比财报的股票覆盖较弱，仍有幸存者与行业偏差。</p>
    <div className="oos-counts">{Object.entries(c.scheduled).sort((a, b) => b[1] - a[1]).map(([key, n]) =>
      <span key={key}>{coverageLabels[key] || key} <b>{number(n)}</b></span>)}</div>
    <p>候选池 {c.roster} 家，按公司编号散列留出 {c.held} 家。用其余公司截至 {study.trainedThrough} 已到期的
      {number(t.windows)} 段数据拟合，来自 {t.issuers} 家、{t.days} 个交易日。按日期等权，带 L2 正则的逻辑回归使用
      16 个价格、量能、市场和财务特征。跨越训练边界的窗口丢弃。阈值只取自训练集，未按检验期表现调整。</p>
    <p>下跌分数达到 {(study.thresholds.bear * 100).toFixed(2)} 分标看空，不超过 {(study.thresholds.bull * 100).toFixed(2)} 分标看多。
      该分数未经独立概率校准。下表中 2019–2021 年逐年只用此前已到期样本训练，其余期限只用于敏感性分析。</p>
    <div className="oos-scroll"><table>
      <thead><tr><th>附加检验</th><th>多空合计</th><th>看空命中</th><th>看空样本</th><th>同窗全多</th><th>命中差</th></tr></thead>
      <tbody>{[...study.development.map(y => ({ title: y.year + ' 开发回放', ...y })),
        ...(['5', '60'] as const).map(h => ({ title: h + ' 日样本外', ...study.otherHorizons[h] }))].map(({ title, candidate: a }) =>
        <tr key={title}><th scope="row">{title}</th><td>{pct(a.accuracyPct)}</td><td>{pct(a.bearPrecisionPct)}</td>
          <td>{a.bearHits} / {a.bear}</td><td>{pct(a.matchedLongPct)}</td><td>{delta(a.leadPp)}</td></tr>)}</tbody>
    </table></div>
    <p>{study.rule} · 模型摘要 {study.modelSha.slice(0, 16)} · 检验文件摘要 {study.testSha.slice(0, 16)}</p>
  </details>;
}

function ScoreBands() {
  return <details className="oos-card oos-method">
    <summary>查看不同分数区间的真实下跌比例</summary>
    <p>下跌分按每 5 分分组，包含中性判断，区间含下限。相邻分组的下跌比例没有持续递增，
      不能把分数当作下跌概率。此表用于事后核对，未用来选择看空阈值。</p>
    <div className="oos-scroll"><table>
      <thead><tr><th>下跌分</th><th>公司数</th><th>判断日数</th><th>下跌 / 窗口</th><th>下跌比例</th></tr></thead>
      <tbody>{risk.bands.map(b => <tr key={b.min}><th scope="row">{b.min} 至不足 {b.max}</th>
        <td>{b.issuers}</td><td>{b.days}</td><td>{number(b.down)} / {number(b.n)}</td><td>{pct(b.downPct, 2)}</td></tr>)}</tbody>
    </table></div>
  </details>;
}

export function Results({ study }: { study: Study }) {
  const [params] = useSearchParams();
  const group = validatedChoice(params.get('group'), groupOptions, 'full');
  const result = study[group];
  return <>
    <section className="oos-card">
      <div className="oos-title"><h2>20 日方向检验</h2>
        {result && <span>{result.issuers} 家 · {result.days} 个判断日 · {number(result.eligible)} 个合格窗口</span>}
      </div>
      <nav className="oos-switch" aria-label="对照样本范围">
        {Object.entries(groupOptions).map(([key, label]) =>
          <Link key={key} to={key === 'full' ? '/stocks/research/validation' : '?group=' + key}
            aria-current={key === group ? 'page' : undefined}>{label}</Link>)}
      </nav>
      {result ? <Comparison group={result} scope={group} /> : <p>本组没有可比数据。</p>}
      <Link className="oos-open" to={'?tab=bears' + (group === 'full' ? '' : '&group=' + group)}>逐笔复核看空判断 →</Link>
      {group === 'full' && <ReplicationLink />}
    </section>
    {group !== 'full' && <p className="oos-subtitle">样本范围只改变上方对照，以下检验始终使用全部大盘股样本外公司。</p>}
    <Years study={study} />
    <EquityCurve study={study} />
    <Gates study={study} />
    <ScoreBands />
    <Method study={study} />
  </>;
}
