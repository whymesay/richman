import { Link } from 'react-router';
import { UtcTime } from '../../shared/display';
import { verdicts } from '../claude/AgentEvidence';
import { historyPath } from '../claude/api';
import { amount, period, triggers } from '../claude/factFormat';
import { usd } from '../claude/usd';
import { radarLink } from './api';
import type { Mission, RadarEvent } from './contract';
import './weekly.css';

const topics = { chipDivergence: '半导体', reserves: '银行准备金', positions: '股指期货' };
const signed = new Intl.NumberFormat('zh-CN', { signDisplay: 'exceptZero', maximumFractionDigits: 2 });

export function WeeklyBrief({ event, overview = false, active }: { event: RadarEvent; overview?: boolean; active?: Mission }) {
  const { lead, result } = event;
  const check = event.checks.find(c => c.kind === 'weekFunding');
  const links = lead.weeklyReports;
  const facts = lead.packet?.facts;
  if (!links || !facts || facts.length !== 16) return null;
  const [sox, ndx, relative, bank, managed, leveraged] = facts;
  const trace = result?.agent;
  const watch = trace?.evidence.find(r => r.ref === trace.watchRef)?.fact;
  return <section className="weekly-review" aria-label="收盘周报">
    <header>
      <h3>收盘周报 · {relative.date}</h3>
      <span>{links.length} 份原研判 · 3 组公开数据</span>
    </header>
    <div className="weekly-sources">
      <div>
        <b>半导体相对成长股</b>
        <strong>{signed.format(relative.value)} 个百分点</strong>
        <span>费城半导体 {signed.format(sox.value)}% · 纳斯达克 100 {signed.format(ndx.value)}%</span>
        <small>{period(relative)}</small>
      </div>
      <div>
        <b>银行准备金变化</b>
        <strong>{signed.format(bank.value / 100)} 亿美元</strong>
        <span>美联储周三余额，未季调</span>
        <small>{period(bank)}</small>
      </div>
      <div>
        <b>标普股指期货净仓变化</b>
        <strong>杠杆资金 {signed.format(leveraged.value)} 张</strong>
        <span>资管机构 {signed.format(managed.value)} 张</span>
        <small>{period(leveraged)}</small>
      </div>
    </div>
    {overview && (result ? <>
      <p>{result.reading.observation.text}</p>
      {trace && <p><b>交叉核查 · {verdicts[trace.verdict]}　</b>{trace.comparison.text}</p>}
      <details><summary>其他解释与失效条件</summary>
        <p>{result.reading.counterpoint.text}</p><p>{lead.invalidation}</p>
      </details>
      {trace && watch && <div className="weekly-watches">
        <p><b>主指标　</b>{watch.label} · {period(watch)} 为 {amount(watch)} · 关注{triggers[trace.trigger]}
          {active?.nextCheck && <> · 最早可查 <UtcTime value={active.nextCheck} /></>}</p>
        {active?.crossWatch && !active.crossWatch.consumed && <p><b>第二条件　</b>{active.crossWatch.baseline.label} ·
          {period(active.crossWatch.baseline)} 为 {amount(active.crossWatch.baseline)} ·
          关注{triggers[active.crossWatch.trigger]}
          {active.crossWatch.dueAt && <> · 最早可查 <UtcTime value={active.crossWatch.dueAt} /></>}</p>}
      </div>}
      <div className="signal-meta">
        <Link className="signal-link" to={historyPath(result.id)}>本周研判与回执 →</Link>
        <span>{result.model} · CLI 估算 {usd(result.estimatedUsd)}</span>
      </div>
    </> : <p>{lead.observation}</p>)}
    {check && <p><b>{check.title}　</b>{check.text}</p>}
    <details>
      <summary>对照原研判和计算明细</summary>
      <div className="weekly-links">{links.map(link =>
        <Link className="signal-link" key={link.topic} to={historyPath(link.report)}>
          {topics[link.topic]} · {verdicts[link.verdict]} ↗
        </Link>)}</div>
      <p>原研判针对各自的问题，可能共用指标。准备金变化和期货净仓都不能直接换算为股票资金流。</p>
      <dl>{[[6, 8], [7, 9], [10, 11], [12, 13], [14, 15]].map(([start, end]) =>
        <div key={start}><dt>{facts[start].label}</dt>
          <dd>{facts[start].date}　{amount(facts[start])} → {facts[end].date}　{amount(facts[end])}</dd></div>)}</dl>
    </details>
    {overview && <Link className="signal-link" to={radarLink(event.id)}>查看触发条件与原始证据 →</Link>}
  </section>;
}
