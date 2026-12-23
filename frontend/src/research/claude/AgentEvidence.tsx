import { CashBridge } from './CashBridge';
import { WatchBounds } from './WatchBounds';
import { LoadProfile } from './LoadProfile';
import { RateHistoryTable } from './RateHistoryTable';
import { DataTable } from '../ui';
import { Link } from 'react-router';
import { safeSourceUrl, UtcTime } from '../../shared/display';
import { radarLink } from '../signals/api';
import { confirmation } from './opportunityGap';
import { OpportunityNote } from './OpportunityNote';
import { studyTopic } from './topics';
import { historyPath } from './api';
import { amount, period, triggers } from './factFormat';
import type { AgentTrace, Packet } from './contract';

export const verdicts = { supports: '证据支持', challenges: '存在反证', unresolved: '仍待验证' };
export const tools: Record<string, string> = {
  precedents: '核查历史反例', sensitivity: '敏感性试算', trajectory: '核对历史序列', evidence: '读取公开指标', previous: '复核上次条件', web_fetch: '核对官网数据', WebFetch: '原生 WebFetch',
};
export const sourceState = {
  snapshot: '复用已核验数据', refreshed: '已联网更新', unchanged: '官网数据未变',
  queued: '已申请后续采集，当前无可用证据', unavailable: '数据不可用', limited: '请求未获额度', consulted: '已查阅官网，仅作核查线索',
};

export function AgentEvidence({ trace, packet }: { trace: AgentTrace; packet: Packet }) {
  const prior = trace.steps.find(s => s.tool === 'previous')?.refs[0];
  const current = prior ? trace.evidence.find(row => row.ref === prior)?.fact : null;
  const priorTest = trace.priorExpectation && confirmation(trace.priorConfirmation, trace.priorExpectation, trace.priorRange,
    current && trace.priorDate && current.date > trace.priorDate ? current.value : undefined);
  const secondary = trace.evidence.find(r => r.ref === trace.crossWatch?.ref);
  const update = trace.evidence.find(r => r.ref === trace.crossUpdate?.ref);
  const watch = trace.evidence.find(row => row.ref === trace.watchRef);
  return <div className="claude-claim">
    <h3>{trace.recoveredTopic === 'muCash' ? '现金覆盖对单项调整敏感' : '跨来源核查 · ' + verdicts[trace.verdict]}</h3>
    {trace.proposedBy && <p>由另一项研究提出 · <Link to={historyPath(trace.proposedBy)}>查看立项依据 ↗</Link></p>}
    {trace.pursueEvent && trace.pursueRef && <p>Agent 根据 {trace.pursueRef} 建议另行核查 · <Link
      to={radarLink(trace.pursueEvent)}>查看关联预警 ↗</Link></p>}
    <OpportunityNote idea={trace.opportunity} gap={trace.opportunityGap} label={watch?.fact.label} unit={watch?.fact.unit} range={trace.watchRange} />
    {watch && trace.watchRange && <WatchBounds range={trace.watchRange} fact={watch.fact} />}
    {current && trace.priorRange && <WatchBounds range={trace.priorRange} fact={current} current={current} prior />}
    {trace.priorExpectation && <p>上一轮机会假设预期跟踪指标{triggers[trace.priorExpectation]}。</p>}
    {priorTest && <p>原验证门槛 · {priorTest.label} · {priorTest.met == null ? '尚无新一期数据' : priorTest.met ? '已达到' : '未达到'}</p>}
    {trace.carried?.filter(r => r.topic !== trace.pendingGrid).map(r => <p key={r.topic}>
      继续等待 · {studyTopic(r.topic)} · 首次申请 <UtcTime value={r.requestedAt} />
    </p>)}
    {trace.pendingGrid && <p>归档时待补齐 · {studyTopic(trace.pendingGrid)}</p>}
    {secondary && trace.crossWatch && <p>第二跟踪条件 · {secondary.ref} · {secondary.fact.label} 较
      {period(secondary.fact)} 的 {amount(secondary.fact)} {triggers[trace.crossWatch.trigger]}。</p>}
    {update && trace.crossUpdate && <p>上轮第二条件触发 · {update.fact.label} 从 {trace.crossUpdate.baseline.date} 的
      {amount({ ...update.fact, value: trace.crossUpdate.baseline.value })} 变为 {period(update.fact)} 的 {amount(update.fact)}。</p>}
    {trace.recoveredTopic && !trace.crossUpdate && <p>{trace.recoveredTopic === 'muCash' ? '同一财季补充复核' : '已纳入上轮申请的补充资料'} · {studyTopic(trace.recoveredTopic)}</p>}
    {current && trace.firstUpdate && <p>上轮后首次记录 · {trace.firstUpdate.date} 为 {amount({ ...current, value: trace.firstUpdate.value })}。
      {trace.firstUpdate.date === current.date ? '同一期修订后' : current.date + ' 更新后'}为 {amount(current)}。</p>}
    {current && !!trace.priorSeries?.length && <details>
      <summary>复核时带入的历史观测 · {trace.priorSeries.length} 期</summary>
      <p>{current.label} · {current.basis}。仅列出同一任务中选为跟踪基准的观测。历史判断供回看，不能代替新证据。</p>
      <DataTable caption="同口径跟踪记录" labels={['观测日', '数值', '当时判断', '当时关注']} numericColumns={[1]}>
        {[...trace.priorSeries].reverse().map(row => <tr key={row.date}>
          <th scope="row">{row.date}</th>
          <td className="table-number">{amount({ ...current, value: row.value })}</td>
          <td>{verdicts[row.verdict]}</td><td>{triggers[row.trigger]}</td>
        </tr>)}
      </DataTable>
      <p>本轮复核 · {prior} · {period(current)} · {amount(current)}</p>
    </details>}
    {trace.evidence.some(e => e.topic === 'ticPace' && trace.comparison.refs.includes(e.ref)) &&
      <p className="research-note">持平门槛按上季度境外净买入减去新季度已披露合计计算。余下月份尚未公布，试算不代表实际交易。</p>}
    {trace.evidence.some(e => e.topic === 'collectionStress' && trace.comparison.refs.includes(e.ref)) &&
      <p className="research-note">以下包含回款延后情景。假设相当于季度收入 2% 的收款移出当季，其他项目不变。试算金额不代表实际披露。</p>}
    <p>{trace.comparison.text}</p>
    <ul className="claude-citations">
      {trace.comparison.refs.map(ref => {
        const fact = ref.startsWith('E') ? packet.facts[Number(ref.slice(1)) - 1]
          : trace.evidence.find(row => row.ref === ref)?.fact;
        if (!fact) return null;
        const link = safeSourceUrl(fact.url);
        const label = ref + ' · ' + fact.label;
        return <li key={ref}>{link ? <a className="text-link" href={link} target="_blank" rel="noreferrer">{label} ↗</a> : label}
          <strong>{amount(fact)}</strong><small>{period(fact)} · {fact.basis}</small>
        </li>;
      })}
    </ul>
    {watch && <p>下次跟踪 <strong>{studyTopic(watch.topic)} · {watch.fact.label}</strong>，重点关注{triggers[trace.trigger]}。
      <Link className="text-link" to="/workspace/radar?view=agent">查看研究任务 →</Link></p>}
    {trace.steps.map((step, index) => {
      const f = trace.evidence.find(e => e.ref === step.refs[0])?.fact;
      const s = step.series;
      if (!s || !f) return null;
      const display = (value: number) => amount({ ...f, value });
      const pos = { above: '高于前期范围', below: '低于前期范围', within: '位于前期范围内', short: '样本较少，仅展示差额' };
      return <div key={index} className="research-note">
        <b>{f.label} · {pos[s.position]}</b>
        <p>{period(f)} 为 {amount(f)}，与上一条观测相差 {s.change > 0 && '+'}
          {amount({ ...f, value: s.change, unit: s.changeUnit })}。</p>
        {s.sample >= 3 && <p>前 {s.sample} 期中位数为 {display(s.priorMedian)}，范围为 {display(s.priorLow)} 至 {display(s.priorHigh)}。</p>}
        <small>取自当次会话 · {step.refs.join('、')} · 按已有观测对照，未补缺失值。</small>
      </div>;
    })}
    {trace.steps.map(step => step.cashColumn && <CashBridge key={step.topic} current={step.cashColumn} />)}
    {trace.steps.map(step => step.loadShape && <LoadProfile key={step.topic} study={step.loadShape} />)}
    {trace.steps.map(step => step.rateHistory && <RateHistoryTable key={step.topic} history={step.rateHistory} archived />)}
    <details className="research-details">
      <summary>Claude Code · {trace.turns == null ? '未报告交互轮次' : trace.turns + ' 轮交互'} · {trace.steps.length} 次工具调用</summary>
      {trace.recoveryOf && <span>上次网关调用未形成报告，回执用量为零。补入持仓同期行情后接续。</span>}
      {trace.previousId && <Link className="text-link" to={historyPath(trace.previousId)}>上次研究{trace.priorDate && " · " + trace.priorDate + " 的基准"}</Link>}
      <ol>{trace.steps.map((step, i) => <li key={i}>{tools[step.tool]} · {studyTopic(step.topic)} · {sourceState[step.outcome]}
        {step.officialDate && ' · 核对日 ' + step.officialDate}
        {step.refs.length ? ' · ' + step.refs.join('、') : ''}</li>)}</ol>
      <ul className="claude-citations">{trace.evidence.map(({ ref, fact }) => <li key={ref}>
        {ref} · {fact.label}<strong>{amount(fact)}</strong><small>{period(fact)} · {fact.basis}</small>
      </li>)}</ul>
    </details>
  </div>;
}
