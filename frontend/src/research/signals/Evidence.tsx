import { PowerSupply } from './PowerSupply';
import { TreasuryDemand } from './TreasuryDemand';
import { StrengthPlan } from './StrengthPlan';
import { ChipDivergence, MatchedRates } from './ChipDivergence';
import { EarlyWindow } from './EarlyWindow';
import { ReportLinks } from './ReportLinks';
import { WeeklyBrief } from './WeeklyBrief';
import { StudyLinks } from './StudyLinks';
import { MarketResponse } from './MarketResponse';
import { FundingDistribution } from './FundingDistribution';
import { MatchedForecast } from './MatchedForecast';
import { WeekSensitivity } from './WeekSensitivity';
import { DemandComparison } from './DemandComparison';
import { LoadContributions } from './LoadContributions';
import type { ReactNode } from 'react';
import { Link } from 'react-router';
import { ArrowRight, ArrowUpRight, Clock3, Waypoints } from 'lucide-react';
import { FixtureBadge, safeSourceUrl, UtcTime } from '../../shared/display';
import { radarLink, radarPath, themeLink } from './api';
import { relatedTheme, themes } from './themeSignals';
import { EtfDebt } from './EtfDebt';
import { TicDivergence } from '../claude/TicDivergence';
import { FlowSplit } from './FlowSplit';
import { breakdown } from './capitalBreakdown';
import { PolicyRates } from './PolicyRates';
import { CapitalRotation } from './CapitalRotation';
import { PositionBackdrop, PositionReview } from './PositionReview';
import { BalancePanel, CollectionPlan, QuarterComparison } from './BalancePanel';
import { CycleTable } from './CycleTable';
import { CashStress } from './CashStress';
import { ReviewSummary } from './AssessmentSummary';
import { AgentEvidence } from '../claude/AgentEvidence';
import { historyPath } from '../claude/api';
import type { Assessment, Packet } from '../claude/contract';
import { LocalImpact, type useLocalImpact } from './LocalImpact';
import type { Funding, Lead, RadarEvent } from './contract';

export const names: Record<Lead['category'], string> = {
  market: '市场', grid: '电力', flows: '资金', earnings: '财报', rates: '利率', headline: '资讯',
};
export const status: Record<string, string> = {
  linked: '合并复核', pending: '待研判', local: '本地筛选', quota: '自动额度已用完', cooldown: '同类信号冷却中',
  offline: '等待本机网关恢复', disabled: '网关未就绪', budget: '共享预算不足', invalid: '证据待核验', running: '研判中',
  ready: 'AI 已研判', cached: '复用研判', failed: '研判失败，不自动重试', demo: '演示',
  threshold: '低于触发门槛', normal: '连续两窗回落', expired: '已到期', resolved: '故障已恢复',
  revised: '日前异常已撤回', interval: '采集间隔内补录', escalated: '已升级', superseded: '已更新',
};
const direction = { risk: '风险提示', opportunity: '机会线索', mixed: '双向观察' };

export function Original({ url, children }: { url: string | null; children: ReactNode }) {
  const href = safeSourceUrl(url);
  return href ? <a href={href} target="_blank" rel="noreferrer" className="signal-source">
    {children}<ArrowUpRight aria-hidden size={13} />
  </a> : <span>{children}</span>;
}

function References({ refs, packet }: { refs: string[]; packet: Packet }) {
  return refs.map(ref => {
    const fact = packet.facts[Number(ref.slice(1)) - 1];
    if (!fact) return null;
    return <div key={ref} className="signal-ref">
      <strong>{ref} · {fact.label}　{fact.value.toLocaleString('zh-CN', { maximumFractionDigits: 5 })} {fact.unit}</strong>
      <span>{fact.start ? fact.start + ' – ' : ''}{fact.date} · {fact.basis} · <Original url={fact.url}>{fact.source}</Original></span>
    </div>;
  });
}

const amount = new Intl.NumberFormat('zh-CN', { signDisplay: 'exceptZero', maximumFractionDigits: 2 });

function CapitalEvidence({ packet }: { packet: Packet }) {
  const table = breakdown(packet);
  if (!table) return null;
  return <section className="signal-capital" aria-label={table.title}>
    <h3>{table.title}</h3>
    <div className="signal-meta">{table.basis}</div>
    <table>
      <thead><tr><th>项目</th><th>{table.columns[0]}</th><th>{table.columns[1]}</th></tr></thead>
      <tbody>{table.items.map(row => <tr key={row.name}>
        <th scope="row">{row.name}<small>{row.refs.map(r => 'E' + r).join(' · ')}</small></th>
        <td>{amount.format(row.left)}</td><td>{amount.format(row.right)}</td>
      </tr>)}</tbody>
    </table>
    <p>{table.note}</p>
    <details>
      <summary>核对触发时的全部证据 · {packet.facts.length} 项</summary>
      <References packet={packet} refs={packet.facts.map((_, i) => 'E' + (i + 1))} />
    </details>
  </section>;
}

export function Claim({ label, claim, packet }: { label: string; claim: Assessment; packet: Packet }) {
  return <div className="signal-claim">
    <b>{label}</b>
    <div>{claim.text}
      <details>
        <summary>查看引用 · {claim.refs.join(' / ')}</summary>
        <References refs={claim.refs} packet={packet} />
      </details>
    </div>
  </div>;
}

export function Evidence({ event, demo, now, acknowledge, busy, impact, funding }: {
  funding: Funding | null;
  impact: ReturnType<typeof useLocalImpact>;
  event: RadarEvent; demo: boolean; now: string; acknowledge: () => void; busy: boolean;
}) {
  const { lead, result } = event;
  const expired = Date.parse(event.validUntil) <= Date.parse(now);
  const historical = event.closedAt || expired;
  const reading = result?.reading;
  const theme = relatedTheme(lead.topic, lead.symbols);
  const dateOnly = lead.topic !== 'AAPL' && !['headline', 'grid', 'market'].includes(lead.category);
  return <article className="signal-detail" data-signal={lead.direction} id="signal-detail">
    <div className="signal-split">
      <div className="signal-labels">
        {demo && <FixtureBadge />}
        <span className="signal-direction">{direction[lead.direction]}</span>
        <span>{names[lead.category]}</span>
        <span>{status[event.modelState]}</span>
      </div>
      {!demo && !event.seen && <button className="signal-link" disabled={busy} onClick={acknowledge}>标为已读</button>}
    </div>
    <h2>{lead.title}</h2>
    {lead.weeklyReports && <WeeklyBrief event={event} />}
    {lead.linkedResearch && <StudyLinks links={lead.linkedResearch} />}
    <div className="signal-meta">
      {!historical && !!lead.symbols.length && <Link className="signal-link" to={themeLink('risk')}>合并标的风险 →</Link>}
      {theme && <Link className="signal-link" to={themeLink(theme)}>交叉研判 · {themes[theme]} →</Link>}
      {(lead.category !== 'headline' || lead.topic === 'fedStatement') && event.reason !== 'revised' &&
        <Link className="signal-link" to={radarPath + '?view=review&track=' + event.id}>查看复核进度 →</Link>}
    </div>
    <div className="signal-meta">
      {demo ? '模拟电力数据' : <Original url={lead.sourceUrl}>{lead.sourceName}</Original>}
      <span>{dateOnly ? lead.observedAt.slice(0, 10) : <UtcTime value={lead.observedAt} />}</span>
    </div>
    {event.reason === 'interval' ? <p className="signal-note">采集间隔内补录。发现时已脱离原触发条件，仅用于回顾，没有调用模型。</p> :
      historical && <p className="signal-note">历史信号 · {lead.topic === 'sofrTail' && event.reason === 'normal' ? '高端先行条件已解除' : status[event.reason ?? 'expired']}。以下内容保留发现时的证据。</p>}
    <p className="signal-fact">{lead.observation}</p>
    {event.assessment && <ReviewSummary value={event.assessment} />}
    {lead.outlook && <p className="signal-caption">预警时冻结的同期预测中位数为 {lead.outlook.usualForecastMWh.toLocaleString()} MWh，
      实测中位数为 {lead.outlook.usualDemandMWh.toLocaleString()} MWh。总量门槛 {lead.outlook.thresholdPct.toFixed(2)}%。
      仅按预测登记观察，不调用模型。{event.reason === 'revised' && '后续预测已不满足原方向的触发条件。'}</p>}
    {lead.topic === 'nuclearSupply' && <PowerSupply event={event} />}
    {event.treasuryPlan && <TreasuryDemand key={event.treasuryPlan.reportId} event={event} />}
    {event.strengthPlan && <StrengthPlan event={event} />}
    {lead.packet?.focus === 'chipDivergence' && <ChipDivergence key={event.id} packet={lead.packet} />}
    {event.linkedStep && <section className="signal-stage">
      <div className="signal-split">
        <h3>{lead.topic === 'positions' ? (lead.packet?.focus === 'positionTurn' ? '回看原持仓预警' : '后续出现反向变化') :
          event.linkedStep.level === 'watch' ? '回看早期偏离' : '后续已升级为重点'}</h3>
        <Link className="signal-link" to={radarLink(event.linkedStep.id)}>核对这一阶段 →</Link>
      </div>
      <div className="signal-meta">观测至 {lead.category === 'grid' ? <UtcTime value={event.linkedStep.observedAt} /> :
        event.linkedStep.observedAt.slice(0, 10)} · 发现于 <UtcTime value={event.linkedStep.openedAt} /></div>
      <p>{event.linkedStep.observation}</p>
      {!!event.linkedStep.checks.length && <div className="signal-meta">该阶段的复核 · {event.linkedStep.checks.join(' / ')}</div>}
    </section>}
    {event.linkedStudyId && <section className="signal-stage">
      <h3>与同一时段的实测预警合并复核</h3>
      <p>本条保留完整预测偏差。补齐的预测交由原研究核查，报告与费用记在原任务下。</p>
      <Link className="signal-link" to={radarLink(event.linkedStudyId)}>查看原研究与取证进度 →</Link>
    </section>}
    {event.powerBaseline && <section aria-label="用电预警的财报基准">
      <details>
        <summary>预警时的经营背景 · 微软、英伟达和美光</summary>
        <p>最后一份公告入库于 <UtcTime value={event.powerBaseline.lastRetrievedAt} />，
          对照表保存于 <UtcTime value={event.powerBaseline.capturedAt} />。</p>
        <CycleTable rows={event.powerBaseline.rows} />
        <p>后续按公司核对下一季支出或收入增速和现金转换。财季不同，企业整体数据不能说明某小时的用电原因。</p>
        <Link className="signal-link" to={radarPath + '?view=review&track=' + event.id}>跟踪后续披露 →</Link>
      </details>
    </section>}
    {event.cycle && lead.packet && <section aria-label="三家公司单季对照">
      <CycleTable rows={event.cycle} />
      <details>
        <summary>核对三家公告与计算依据 · {lead.packet.facts.length} 项</summary>
        <References packet={lead.packet} refs={lead.packet.facts.map((_, i) => 'E' + (i + 1))} />
      </details>
    </section>}
    {lead.policyFunding && <PolicyRates event={event} />}
    {event.collectionPlan && <CollectionPlan event={event} />}
    {event.micronTiming && <QuarterComparison data={event.micronTiming} />}
    {!!event.balances?.length && <section><BalancePanel rows={event.balances} /></section>}
    {event.etfDebt && <EtfDebt mix={event.etfDebt} />}
    {lead.packet && <TicDivergence packet={lead.packet} />}
    {event.flowSplit && <FlowSplit split={event.flowSplit} />}
    {lead.packet?.focus === 'capitalRotation' && <CapitalRotation packet={lead.packet} basis={event.rotationBasis} />}
    {event.earlyDemand && <EarlyWindow data={event.earlyDemand} />}
    {event.partialForecast && <MatchedForecast data={event.partialForecast} />}
    {event.sensitivity && <WeekSensitivity study={event.sensitivity} />}
    {event.positionContext && <PositionBackdrop event={event} />}
    {event.positionReview && <PositionReview row={event.positionReview} />}
    {lead.packet && <CapitalEvidence packet={lead.packet} />}
    {lead.appleCash && <details>
      <summary>核对单季经营现金流 · 仅本机推算</summary>
      {[lead.appleCash.current, lead.appleCash.comparator].map(row => <p key={row.end}>
        截至 {row.end}，财年累计 {row.operatingCashYtd.toLocaleString()} 减前一季累计 {row.previousOperatingCashYtd.toLocaleString()}，
        本季为 {row.operatingCash.toLocaleString()} 美元。
      </p>)}
      <div className="signal-meta">
        <Original url={lead.appleCash.url}>本期报表</Original>
        <Original url={lead.appleCash.previousUrl}>上一期报表</Original>
      </div>
    </details>}
    {(event.cash || lead.appleCash) && <CashStress key={event.id} event={event} />}
    <section>
      <h3><Waypoints size={16} aria-hidden />可能的传导路径</h3>
      <ol className="signal-chain">{lead.chain.map((item, index) => <li key={item}>
        {index > 0 && <ArrowRight size={15} aria-hidden />}<span>{item}</span>
      </li>)}</ol>
    </section>
    {result && reading && lead.packet && <section className="signal-analysis">
      <div className="signal-split">
        <h3>Claude Code · {result.cached ? '复用研判' : result.agent ? '持续研究' : '自动研判'}</h3>
        <Link className="signal-link" to={historyPath(result.id)}>原始研报与费用 ↗</Link>
      </div>
      <div className="signal-meta">实际模型 {result.model} · {event.ledgerEstimateUsd == null ? '费用未知' : '账本估算 $' + event.ledgerEstimateUsd.toFixed(6)}</div>
      <Claim label="观察" claim={reading.observation} packet={lead.packet} />
      <Claim label="反证" claim={reading.counterpoint} packet={lead.packet} />
      <Claim label="复核" claim={reading.nextCheck} packet={lead.packet} />
      {result.agent && <AgentEvidence trace={result.agent} packet={lead.packet} />}
    </section>}
    <section>
      <h3>本地研究假设</h3>
      <dl className="signal-thesis">
        <div><dt>潜在机会</dt><dd>{lead.opportunity}</dd></div>
        <div><dt>其他解释</dt><dd>{lead.alternative}</dd></div>
        <div><dt>失效条件</dt><dd>{lead.invalidation}</dd></div>
      </dl>
      <div className="signal-horizon"><Clock3 size={14} aria-hidden />{lead.horizon}</div>
      <div className="signal-meta"><span>关联观察</span>{lead.symbols.map(symbol =>
        <span key={symbol} className="signal-symbol">{symbol}</span>)}</div>
    </section>
    {event.reserveFunding && <ReserveWindow data={event.reserveFunding} />}
    {event.chipRates && <MatchedRates rates={event.chipRates} deadline={event.marketReview?.fifthDate} />}
    {event.marketReview && <MarketResponse review={event.marketReview} opened={event.openedAt} />}
    {lead.topic === 'sofrTail' && lead.tailWindow && <section className="signal-funding">
      <h3>触发时的融资样本</h3>
      <FundingDistribution study={lead.tailWindow} />
      <p>先观察高端利差是否延续，再检查整体利差是否跟随。两项复核都固定使用触发时的门槛。</p>
    </section>}
    {['reserves', 'funding'].includes(lead.topic) && <FundingCheck funding={funding} event={event} />}
    {!!event.checks?.length && <section className="signal-checks">
      <h3>自动复核 · 追加证据</h3>
      <p className="signal-caption">只验证对应指标的变化。原研判和引用保持不变。</p>
      {event.checks.map(item => <article key={item.kind}>
        <div className="signal-split">
          <strong>{item.title}</strong>
          <span data-outcome={item.outcome}>{({ support: '符合假设', challenge: '出现反证', mixed: '未能确认' })[item.outcome]}</span>
        </div>
        <p>{item.text}</p>
        <ReportLinks pair={item.reportPair} />
        {item.demandWindows && <DemandComparison windows={item.demandWindows} />}
        {item.pairedLoad && <LoadContributions data={item.pairedLoad} />}
        <div className="signal-meta"><Original url={item.sourceUrl}>{item.source}</Original>
          {item.relatedEventId && <Link className="signal-link" to={radarLink(item.relatedEventId)}>核对关联预警 →</Link>}
          <span>{item.reportPair ? '研报生成于' : '观测至'} {item.relatedEventId || item.demandWindows || item.kind.startsWith('grid') || item.kind === 'region'
            ? <UtcTime value={item.through} /> : item.through.slice(0, 10)}</span>
          <span>归档于 <UtcTime value={item.recordedAt} /></span>
        </div>
      </article>)}
    </section>}
    <LocalImpact key={event.id} event={event} impact={impact} />
    <footer className="signal-meta">发现于 <UtcTime value={event.openedAt} /> · {historical ? '结束于' : '有效至'} <UtcTime value={event.closedAt ?? event.validUntil} /></footer>
  </article>;
}

function ReserveWindow({ data }: { data: NonNullable<RadarEvent['reserveFunding']> }) {
  const { start, end } = data;
  const change = end.spreadBp - start.spreadBp;
  const rates = [
    ['SOFR', start.sofr, end.sofr],
    ['IORB', start.iorb, end.iorb],
  ] as const;
  return <section className="signal-market">
    <div className="signal-split"><h3>准备金同期 · 两个周三的融资成本</h3><span>本机补充核查</span></div>
    <p>对齐美联储 H.4.1 两次周三余额，拆分隔夜担保融资利率（SOFR）与准备金余额利率（IORB）的变化。</p>
    <table>
      <thead><tr><th scope="col">指标</th><th scope="col">{start.day}</th><th scope="col">{end.day}</th><th scope="col">变化</th></tr></thead>
      <tbody>
        {rates.map(([key, a, b]) => <tr key={key}>
          <th scope="row">{key}</th><td>{a.toFixed(2)}%</td><td>{b.toFixed(2)}%</td>
          <td>{amount.format((b - a) * 100)} bp</td>
        </tr>)}
        <tr><th scope="row">利差</th><td>{amount.format(start.spreadBp)} bp</td><td>{amount.format(end.spreadBp)} bp</td>
          <td><b>{amount.format(change)} bp</b></td></tr>
      </tbody>
    </table>
    <p>扣除 IORB 变化后，利差{change === 0 ? '持平' : (change > 0 ? '扩大 ' : '收窄 ') + Math.abs(+change.toFixed(2)) + ' bp'}。
      两个时点无法说明周内路径，也不能确定准备金变化是原因。</p>
    <div className="signal-meta">
      <a className="signal-source" href="https://www.newyorkfed.org/markets/reference-rates/sofr" target="_blank" rel="noreferrer">纽约联储 ↗</a>
      <a className="signal-source" href="https://www.federalreserve.gov/monetarypolicy/reserve-balances.htm" target="_blank" rel="noreferrer">美联储 ↗</a>
      <span>归档 <UtcTime value={data.capturedAt} /></span>
    </div>
  </section>;
}

export function FundingCheck({ funding, event }: { funding: Funding | null; event?: RadarEvent }) {
  const latest = funding?.points.at(-1);
  const heading = event ? '后续核对 · 隔夜融资' : '隔夜融资监测';
  if (!latest || !funding) return <section className="signal-funding"><h3>{heading}</h3>
    <p>等待同日 SOFR 和 IORB。暂不能用融资价格核实准备金变化。</p></section>;
  const current = !event || latest.day >= event.lead.observedAt.slice(0, 10);
  const label = {
    normal: '未见利差超出门槛', watch: '短时偏高，等待持续性验证',
    persistent: '利差持续偏高，需排查月末与结算影响', stale: '数据滞后，暂停判断',
  };
  const threshold = Math.max(funding.baselineBp + 5, 10);
  const last = funding.points.slice(-5);
  const max = Math.max(threshold, ...last.map(p => Math.abs(p.spreadBp)));
  return <section className="signal-funding">
    <div className="signal-split"><h3>{heading}</h3><span>{latest.day} · {current ? label[funding.state] : '尚未覆盖预警日'}</span></div>
    <p><Original url="https://www.newyorkfed.org/markets/reference-rates/sofr">SOFR</Original> {latest.sofr.toFixed(2)}%
      {' − '}<Original url="https://www.federalreserve.gov/monetarypolicy/reserve-balances.htm">IORB</Original> {latest.iorb.toFixed(2)}%
      {' = '}<strong>{latest.spreadBp.toFixed(1)} bp</strong></p>
    <div className="signal-spreads">{last.map(p => <div key={p.day}>
      <span>{p.day.slice(5)}</span>
      <div className="signal-gauge" aria-hidden><i data-high={p.spreadBp >= threshold}
        style={{ width: 50 * Math.abs(p.spreadBp) / max + '%', left: 50 + 50 * Math.min(0, p.spreadBp) / max + '%' }} /></div>
      <b>{p.spreadBp.toFixed(1)} bp</b>
    </div>)}</div>
    <p>近 5 个配对日有 {funding.elevatedDays} 天达到 {threshold.toFixed(1)} bp 门槛。此前 20 次利差中位数为 {funding.baselineBp.toFixed(1)} bp。</p>
    {current && funding.state !== 'stale' && <FundingDistribution study={funding} />}
    <details><summary>如何理解融资压力？</summary>
      <p>担保隔夜融资利率反映以美债为抵押的隔夜融资价格，IORB 是美联储支付的准备金利率。只比较两项都有数据的同一观察日。</p>
      <p>筛选门槛取历史中位数加 5 bp 与 10 bp 中的较大值。最新一天达到门槛且最近五次中至少三次达到时标为持续偏高。月末、国债交割和抵押品供需也会影响利差，不能据此推断银行信用风险。</p>
      {funding.iorbCheckedAt && <p>IORB 采集于 <UtcTime value={funding.iorbCheckedAt} />。理事会可提前公布下一营业日的利率，仅复用明确列出的日期。</p>}
      <p>本栏使用最新缓存，独立于上方研判的原始输入。</p>
    </details>
  </section>;
}
