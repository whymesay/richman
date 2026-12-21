import { useState } from 'react';
import { Link, useSearchParams } from 'react-router';
import { UtcTime } from '../../shared/display';
import { historyPath } from '../claude/api';
import { radarLink, radarPath, themeLink } from './api';
import { RateHistoryTable } from '../claude/RateHistoryTable';
import { TicDivergence } from '../claude/TicDivergence';
import { FlowSplit } from './FlowSplit';
import { breakdown } from './capitalBreakdown';
import { CapitalRotation } from './CapitalRotation';
import { RiskScenario } from './RiskScenario';
import { PolicyTransmission } from './PolicyTransmission';
import { BalancePanel } from './BalancePanel';
import { CycleTable, signed } from './CycleTable';
import { Claim, FundingCheck } from './Evidence';
import { loadStates, pct } from './GridMonitor';
import { LocalImpact, useLocalImpact } from './LocalImpact';
import { equitySignals, modelCash, selectEvent, themes } from './themeSignals';
import type { Dashboard, RadarEvent } from './contract';
import './themes.css';

const format = new Intl.NumberFormat('zh-CN', { maximumFractionDigits: 2 });
const change = new Intl.NumberFormat('zh-CN', { signDisplay: 'exceptZero', maximumFractionDigits: 2 });
const money = (n: number) => format.format(n / 1e8) + ' 亿';

function Reading({ event }: { event: RadarEvent }) {
  const { lead, result } = event;
  const reading = result?.reading;
  return <article className="theme-panel">
    <div className="signal-split">
      <h2>{lead.title}</h2>
      <Link className="signal-link" to={radarLink(event.id)}>触发条件与原始证据 →</Link>
    </div>
    <p>{lead.observation}</p>
    <p className="theme-focus"><b>机会条件　</b>{lead.opportunity}</p>
    {result && reading && lead.packet ? <div className="theme-reading">
      <div className="signal-split">
        <h3>Claude Code · {result.cached ? '复用研判' : '自动研判'}</h3>
        <Link className="signal-link" to={historyPath(result.id)}>研报与费用 →</Link>
      </div>
      <div className="signal-meta">实际模型 {result.model} · <UtcTime value={result.createdAt} /></div>
      <Claim label="判断" claim={reading.observation} packet={lead.packet} />
      <Claim label="反向解释" claim={reading.counterpoint} packet={lead.packet} />
      <Claim label="下次核对" claim={reading.nextCheck} packet={lead.packet} />
    </div> : <><p>其他解释　{lead.alternative}</p><p>撤销条件　{lead.invalidation}</p></>}
  </article>;
}

function Spending({ event }: { event: RadarEvent }) {
  const [cash, setCash] = useState(0);
  const [cost, setCost] = useState(0);
  const x = modelCash(event, cash, cost);
  if (!x) return null;
  return <article className="theme-panel">
    <div className="signal-split"><h3>微软还能留多少现金？</h3>
      <button type="button" className="signal-link" disabled={!cash && !cost}
        onClick={() => { setCash(0); setCost(0); }}>还原本季</button>
    </div>
    <p>以原报告本季金额为基准，单独改变经营现金流和固定资产购置支出。单位为美元，仅本地试算。</p>
    <div className="theme-columns">
      <label>经营现金流变化 <b>{signed(cash, 0)}%</b>
        <input type="range" min="-50" max="50" step="1" value={cash} aria-label="经营现金流变化百分比"
          aria-valuetext={cash + '%'} onChange={e => setCash(Number(e.target.value))} />
      </label>
      <label>购置支出变化 <b>{signed(cost, 0)}%</b>
        <input type="range" min="-50" max="50" step="1" value={cost} aria-label="购置支出变化百分比"
          aria-valuetext={cost + '%'} onChange={e => setCost(Number(e.target.value))} />
      </label>
    </div>
    <div className="theme-scenario" aria-live="polite">
      <div>{money(x.operations)} − {money(x.purchases)}<strong>余量 {money(x.after)}</strong></div>
      <div>相对已披露本季<strong>{change.format(x.delta / 1e8)} 亿</strong></div>
      <div>相对上年同期<strong>{change.format(x.priorDelta / 1e8)} 亿</strong></div>
    </div>
    <p>{x.after < 0 && '经营现金流不足以覆盖假设支出。'}按该购置金额，若要达到上年同期余量，经营现金流需达到
      {money(x.target)}美元，较本季变动 {signed(x.requiredPct, 2)}%。</p>
    <small>按 E3、E4、E7、E8 复算。未计融资、并购及其他投资，不代表现金余额或下季预测。</small>
  </article>;
}

function Context({ data }: { data: Dashboard }) {
  const grid = data.grid;
  const six = grid?.windows.find(w => w.hours === 6);
  const rates = data.rateWatch;
  const ahead = data.outlook.find(o => o.direction !== 'flat' && Date.parse(o.endAt) > Date.parse(data.now));
  return <article className="theme-panel">
    <h3>后续观察 · 最新本地数据</h3>
    <div className="theme-columns">
      <div>
        <Link to={radarPath + '?view=grid'} className="signal-link">美国 PJM 区域用电 →</Link>
        {six && grid ? <><strong>6 小时相对预测 {pct(six.surprisePct)}</strong>
          <small><UtcTime value={grid.through} /> · {loadStates[grid.state]}</small></> :
          <p>等待六小时连续实测与同窗预测。</p>}
        {ahead && <p>预测偏离 {pct(ahead.changePct)} · 截至 <UtcTime value={ahead.endAt} /> 的三小时待实测。</p>}
        {data.regional && <p>Dominion 与其余地区的六小时同期变化相差 {signed(data.regional.six.spreadPp, 2)} 个百分点。
          {data.regional.state === 'stale' && '分区观测滞后，仅供回看。'}截至 <UtcTime value={data.regional.through} />。</p>}
        <p>区域用电无法单独识别算力需求。先排查气温、节假日与云服务中断，再核对订单和利用率。</p>
      </div>
      <div>
        <Link to={radarPath + '?view=feeds'} className="signal-link">美国十年期利率 →</Link>
        {rates?.state === 'paired' && rates.realBp != null && rates.nominalBp != null && rates.compensationBp != null ?
          <><strong>实际收益率 {signed(rates.realBp)} bp</strong>
            <small>{rates.start} 至 {rates.nominalDate} · 名义 {signed(rates.nominalBp)} bp</small>
            <p>通胀补偿代理变化 {signed(rates.compensationBp)} bp。实际利率上升可能提高远期现金流的折现压力，无法据此判断订单变化。</p>
          </> : <p>等待名义与实际收益率的同日、连续配对。</p>}
      </div>
    </div>
    <small>两项观察按各自时点更新，不加入原报告，也不计作对财报的独立确认。</small>
  </article>;
}

function Compute({ data }: { data: Dashboard }) {
  const event = selectEvent(data.events, 'capexCycle');
  const divergence = selectEvent(data.events, 'chipDivergence');
  const supply = selectEvent(data.events, 'nuclearSupply');
  const singles = ['MSFT', 'NVDA', 'MU'].flatMap(name => selectEvent(data.events, name) ?? []);
  const impact = useLocalImpact(data.events, data.localImpactAvailable);
  return <>{event?.cycle && <Reading event={event} />}
    <article className="theme-panel">
      {event?.cycle ? <><CycleTable rows={event.cycle} />
        <BalancePanel rows={event.balances} />
        <LocalImpact event={event} impact={impact} />
      </> : <><h2>算力投入与回款</h2>
        <p>暂无正在跟踪的三家公司联合预警。需要微软、英伟达和美光同时具备可比单季数据，且购置支出和现金流占比同时达到变化门槛。</p></>}
      {singles.length > 0 && <>
        <h3>单家公司线索</h3>
        {singles.map(e => <div key={e.id}><Link className="signal-link" to={radarLink(e.id)}>{e.lead.title} →</Link>
          <p>{e.lead.observation}</p></div>)}
        <small>单家公司和联合研判可能引用同一公告，不能重复计为多份证据。</small>
      </>}
    </article>
    {supply && <Reading event={supply} />}
    {divergence && <Reading event={divergence} />}
    {data.rateHistory && <article className="theme-panel"><RateHistoryTable history={data.rateHistory} /></article>}
    {event && <Spending key={event.id} event={event} />}
    <Context data={data} />
  </>;
}

function Capital({ data }: { data: Dashboard }) {
  const flows = selectEvent(data.events, 'flows');
  const divergence = selectEvent(data.events, 'ticDivergence');
  const rotation = selectEvent(data.events, 'capitalRotation');
  const rows = equitySignals(data.events);
  const split = rows.some(r => r.delta > 0) && rows.some(r => r.delta < 0);
  const sources = new Set(rows.map(r => r.topic)).size;
  return <article className="theme-panel">
    <div className="signal-split">
      <h2>股票资金的方向一致吗？</h2>
      <small>{sources} / 3 组数据触发有效预警</small>
    </div>
    {divergence?.lead.packet && <>
      <TicDivergence packet={divergence.lead.packet} />
      <Link className="signal-link" to={radarLink(divergence.id)}>查看部门分歧与跟踪条件 →</Link>
    </>}
    {flows?.flowSplit && <>
      <FlowSplit split={flows.flowSplit} />
      <Link className="signal-link" to={radarLink(flows.id)}>查看月度资金预警与复核 →</Link>
    </>}
    {rotation?.lead.packet && <>
      <CapitalRotation packet={rotation.lead.packet} basis={rotation.rotationBasis} />
      <Link className="signal-link" to={radarLink(rotation.id)}>查看股债预警与复核 →</Link>
    </>}
    <p className="theme-focus">{split ? '观察到反向变化。先看各类资金原有仓位，再查后续是否延续。' :
      sources < 2 ? '多个口径尚未同时触发预警。未出现预警的口径不能按零变化处理。' :
      rows.every(r => r.delta > 0) || rows.every(r => r.delta < 0) ? '各口径变化方向相同，仍需核对新一期数据。' :
        '暂未形成一致方向。'}</p>
    <div className="theme-columns">
      {rows.map(({ event, label, basis, left, right, delta, refs, columns, trend }) =>
        <div key={label}>
          <h3>{label}</h3><small>{basis}</small>
          <strong>{trend}　{change.format(delta)}</strong>
          <p>{columns[0]} {format.format(left)} → {columns[1]} {format.format(right)}</p>
          <Link className="signal-link" to={radarLink(event.id)}>核对 {refs.map(i => 'E' + i).join('、')} 与来源 →</Link>
        </div>)}
    </div>
    <p>标普 500 E-mini 期货净仓变化可能来自对冲调整。境外股票净买入按月与前两月均值比较，ETF 公司股票净取得按季度比较季调年率。三种口径的时间、单位和参与者均不同，不相加，也不等同于 SPY 申购。</p>
    <p><b>下一步　</b>若下期杠杆资金和资管机构净仓同步上升，再核对下期境外股票交易是否为净买入。净空收窄仍是净空，不能推定新增多头。</p>
  </article>;
}

function Funding({ data }: { data: Dashboard }) {
  const event = selectEvent(data.events, 'reserves');
  const funding = selectEvent(data.events, 'funding');
  const tail = selectEvent(data.events, 'sofrTail');
  const table = event?.lead.packet && breakdown(event.lead.packet);
  const through = event?.lead.observedAt.slice(0, 10);
  const points = data.funding?.points ?? [];
  const after = through ? points.filter(p => p.day > through && p.day < data.now.slice(0, 10)) : [];
  const known = points.some(p => p.day === through);
  const result = event?.checks.find(c => c.kind === 'funding');
  const impact = useLocalImpact(data.events, data.localImpactAvailable);
  return <>
    {event && <Reading event={event} />}
    <article className="theme-panel">
      <h2>准备金变化传到隔夜融资了吗？</h2>
      {table && <><small>{table.basis}</small><p>{table.note}</p></>}
      <FundingCheck funding={data.funding} event={event} />
      {result ? <p className="theme-focus"><b>{result.title}　</b>{result.text}</p> :
        !event ? <p className="theme-focus">当前没有在跟踪的准备金预警，暂不判断传导。</p> :
        !known || data.funding?.state === 'stale' ? <p>缺少覆盖基准日的有效配对窗口。</p> :
        <p className="theme-focus">基准日 {through} 后已观察 {Math.min(2, after.length)} / 2 个配对日。
          按基准日及此前共 20 期的利差中位数加 5 bp 与 10 bp 取较高值。两次均达到门槛才确认利差持续偏高。</p>}
      <p>仅在准备金下降、随后融资利差持续偏高时，进一步排查银行资金成本。先排除月末结算和财政缴款。XLF 与 KRE 作为观察标的，不能据此推断单家银行风险。</p>
      {tail && <p><Link className="signal-link" to={radarLink(tail.id)}>核对回购高端利差观察 · {tail.lead.observedAt.slice(0, 10)} →</Link></p>}
      {funding && <Link className="signal-link" to={radarLink(funding.id)}>核对独立融资预警 →</Link>}
      {(event || funding) && <LocalImpact impact={impact} event={event || funding} />}
    </article>
  </>;
}

export function Themes({ data }: { data: Dashboard }) {
  const [query] = useSearchParams();
  const raw = query.get('topic');
  const topic = raw === 'capital' || raw === 'funding' || raw === 'policy' || raw === 'risk' ? raw : 'compute';
  return <div className="theme-desk">
    <div className="signal-split">
      <nav aria-label="交叉研判主题">
        {Object.entries(themes).map(([key, label]) => <Link key={key} preventScrollReset
          aria-current={topic === key ? 'page' : undefined} to={themeLink(key)}>{label}</Link>)}
      </nav>
      <small>仅使用本地已采集数据</small>
    </div>
    {data.nextBefore && <p className="signal-note">仅展示第一页跟踪中的预警，部分线索可能未纳入。</p>}
    {topic === 'risk' ? <RiskScenario data={data} /> : topic === 'policy' ? <PolicyTransmission data={data} /> :
      topic === 'capital' ? <Capital data={data} /> : topic === 'funding' ? <Funding data={data} /> : <Compute data={data} />}
  </div>;
}
