import { Link, useLoaderData, useRevalidator, useSearchParams } from 'react-router';
import { RefreshCw } from 'lucide-react';
import { FixtureBadge, safeSourceUrl, UtcTime } from '../shared/display';
import { PageHeading } from '../shared/page-heading';
import { StatePanel } from '../shared/states';
import { stockPath } from '../stocks/contract';
import { AmountPrivacy, useHiddenAmounts } from './AmountPrivacy';
import { HoldingStatements } from './HoldingStatements';
import { EarningsExposure } from './EarningsExposure';
import { CashReplay } from './CashReplay';
import { WindowAttribution } from './WindowAttribution';
import { Drawdown, Shock } from './RiskDiagnostics';
import type { loadRisk } from './api';
import type { RiskGroup, RiskReview, TradeFlow } from './contract';
import { DataTable, Panel, formatNumber, labelSymbol, signed, sourceLabel } from './ui';
import './risk.css';

const pct = (value: number | null) => value === null ? '—' : `${formatNumber(value)}%`;

const inputs = {
  treasury: ['美债名义利率', 'curve'], tips: ['TIPS 实际利率', 'realRates'], fomc: ['美联储声明日历', 'policy'],
};
const states = { ok: '已采集', empty: '未同步', unavailable: '不可用', refreshing: '同步中' };

function RateSources({ rows }: { rows: RiskReview['publicSources'] }) {
  if (!rows?.length) return null;
  return <details className="research-details">
    <summary>利率与议息数据 · {rows.filter(row => row.observations).length} / {rows.length} 个来源有记录</summary>
    <DataTable caption="本次持仓风险计算的宏观数据" labels={['公开来源', '最近观测', '记录数', '采集时间', '状态']}
      stickyFirst numericColumns={[2]}>
      {rows.map(row => <tr key={row.source}>
        <th scope="row"><Link className="text-link" to={'/workspace/claude?focus=' + inputs[row.source][1]}>{inputs[row.source][0]}</Link></th>
        <td>{row.through ?? '—'}</td>
        <td className="table-number">{row.observations}</td>
        <td>{row.fetchedAt ? <UtcTime value={row.fetchedAt} /> : '—'}</td>
        <td>{row.observations > 0 && row.state === 'unavailable' ? '同步失败 · 沿用归档' : states[row.state]}</td>
      </tr>)}
    </DataTable>
    <p className="research-muted">按同一时点读取公开库，记录数为归档中的观测日期数。仅同日匹配的部分纳入各组分析。
      声明日历不保证已有对应利率决定。点击来源可核对公开数据，不会传递持仓。</p>
  </details>;
}

function Allocation({ value }: { value: number | null }) {
  return <span className="risk-share">{pct(value)}
    {value !== null && <span aria-hidden="true"><i style={{ width: `${Math.min(Math.abs(value), 100)}%` }}
      data-negative={value < 0} /></span>}
  </span>;
}

function RateFactors({ factors }: { factors: RiskGroup['rateFactors'] }) {
  const issues = {
    short_history: '两种报价同时覆盖的区间不足 20 期。',
    flat: '至少一个序列的变化近似为常数。',
    collinear: '两个因素高度相关，无法可靠区分各自的敏感度。',
  };
  return <details className="research-details">
    <summary>拆分实际利率与通胀补偿{factors ? ' · ' + factors.paired + ' 期' : ''}</summary>
    <p className="research-note">
      <Link className="text-link" to="/workspace/claude?focus=realRates">核对十年期名义与实际利率</Link>
      {!factors && ' · 本库暂无可用的实际利率报价。'}
      {factors?.start && <> · {factors.start} 至 {factors.end}</>}
    </p>
    {factors?.issue && <p>{issues[factors.issue]} 暂不显示双因素估计。</p>}
    {factors?.real && factors.compensation && factors.rSquared !== null && <>
      <p>两因素变化相关系数 {formatNumber(factors.factorCorrelation)} · 样本内 R² {pct(factors.rSquared * 100)}</p>
      <DataTable caption="十年期利率双因素敏感度" stickyFirst
        labels={['因素', '上行 10 bp · 斜率', '逐期剔除后的斜率范围', '方向检查']} numericColumns={[1, 2]}>
        {([['实际利率', factors.real], ['通胀补偿代理', factors.compensation]] as const).map(([title, f]) => {
          const low = f.omitOneMin;
          const high = f.omitOneMax;
          return <tr key={title}>
            <th scope="row">{title}</th>
            <td className="table-number">{signed(f.per10Bp, 'pp')}</td>
            <td className="table-number">{low === null || high === null ? '—' : <>{signed(low, 'pp')} 至 {signed(high, 'pp')}</>}</td>
            <td>{low === null || high === null ? '样本不足或不稳定'
              : low <= 0 && high >= 0 || low * f.per10Bp <= 0 ? '方向不稳' : '方向一致'}</td>
          </tr>;
        })}
      </DataTable>
      <p className="research-muted">两项变化同时回归，斜率假定另一项不变。通胀补偿取同日名义减实际，含风险与流动性溢价。
        每次去掉一期重新估计，若不足 20 期或无法拆分，范围留空。该范围不代表置信区间。</p>
    </>}
  </details>;
}

function RateSensitivity({ group }: { group: RiskGroup }) {
  if (group.issue || group.demo || group.assetClass !== 'equity' || group.currency !== 'USD') return null;
  const exposure = group.rateExposure;
  return <div className="risk-trades">
    <h3>10 年期美债利率敏感度</h3>
    <p className="research-note">
      <Link className="text-link" to="/workspace/claude">查看或同步美债曲线</Link>
      {exposure ? <> · 配对 {exposure.paired} / {(group.path?.length ?? 1) - 1} 期
        {exposure.start && <> · {exposure.start} 至 {exposure.end}</>}</> :
        ' · 本库暂无历史收益率，下次成功同步后可在本机对照。'}
    </p>
    {exposure && <>
      {exposure.slopePpPer10Bp === null ? <p className="research-muted">
        {exposure.paired < 20 ? '有效配对未满 20 期，暂不估算敏感度。' : '利率变动或组内涨跌近似不变，暂不估算敏感度。'}
      </p> : <dl className="research-metrics risk-metrics">
        <div><dt>同期相关系数</dt><dd>{formatNumber(exposure.correlation)}</dd></div>
        <div><dt>利率每上行 10 bp · 回归斜率</dt><dd>{signed(exposure.slopePpPer10Bp, 'pp')}</dd></div>
      </dl>}
      {!!exposure.largestMoves.length && <details className="research-details">
        <summary>利率变动幅度最大的 {exposure.largestMoves.length} 期</summary>
        <DataTable caption="美债利率变动与组内同期涨跌" labels={['相邻交易日', '收益率变化', '组内涨跌']} numericColumns={[1, 2]} stickyFirst>
          {exposure.largestMoves.map(move => <tr key={move.end}>
            <th scope="row">{move.start} → {move.end}</th>
            <td className="table-number">{move.moveBp > 0 ? '+' : ''}{move.moveBp} bp</td>
            <td className="table-number">{signed(move.groupReturnPct)}</td>
          </tr>)}
        </DataTable>
      </details>}
      <RateFactors factors={group.rateFactors} />
      <p className="research-muted">仅按美股相邻交易日的起止日期精确配对。用组内涨跌幅对利率变化做含截距线性回归。
        美债报价和美股收盘时刻可能不同。历史相关性无法说明因果或预测损益。持仓不进入公开研判。</p>
    </>}
  </div>;
}

function PolicyReaction({ group }: { group: RiskGroup }) {
  if (group.issue || group.demo || group.assetClass !== 'equity' || group.currency !== 'USD') return null;
  const bp = (move: number | null) => move == null ? '—' : (move > 0 ? '+' : '') + move + ' bp';
  return <div className="risk-trades">
    <h3>美联储声明日与持仓</h3>
    <p className="research-note">
      <Link className="text-link" to="/workspace/claude?focus=policy">核对议息日期和收益率</Link>
      {!group.fomcReactions?.length && ' · 本窗口暂无与美股收盘日配对的声明。'}
    </p>
    {!!group.fomcReactions?.length && <>
      <DataTable caption="美股持仓与十年期美债的议息窗口" stickyFirst numericColumns={[1, 2, 3, 4, 5, 6]}
        labels={['声明日', '目标区间调整', '组内当日', '随后五日', '组内至 D5', '当日 · 2 年 / 10 年', '至 D5 · 2 年 / 10 年', '当日影响最大', '基准日 → D5']}>
        {group.fomcReactions.map(item => {
          const url = safeSourceUrl(item.sourceUrl);
          const decision = item.decision;
          return <tr key={item.dayZero}>
            <th scope="row">{url ? <a href={url} className="text-link" target="_blank" rel="noreferrer">{item.dayZero}</a> : item.dayZero}</th>
            <td className="table-number">{decision ? <>
              {decision.changeBp === 0 ? '维持' : bp(decision.changeBp)}<br />
              <small>{(decision.lowerBp / 100).toFixed(2)}%–{(decision.upperBp / 100).toFixed(2)}%</small>
            </> : '未核实'}</td>
            <td className="table-number">{signed(item.returnD0Pct)}</td>
            <td className="table-number">{signed(item.afterD0Pct ?? null)}</td>
            <td className="table-number">{signed(item.returnD5Pct)}</td>
            <td className="table-number">{bp(item.twoYearD0Bp)} / {bp(item.tenYearD0Bp)}</td>
            <td className="table-number">{bp(item.twoYearD5Bp)} / {bp(item.tenYearD5Bp)}</td>
            <td>{labelSymbol(item.largestMover)} · {signed(item.contributionPp, 'pp')}</td>
            <td>{item.baseDate} → {item.dayFive ?? '观测不足'}</td>
          </tr>;
        })}
      </DataTable>
      <p className="research-muted">按当前权重回看。至 D5 从声明前一收盘日起算，随后五日从声明当日收盘起算，两段收益按复利衔接。
        目标区间只读取已核实的美联储决定。国债按美股交易日期匹配，可能与议息页按美债观测排序的窗口不同。同期变化无法推断因果。</p>
    </>}
  </div>;
}

function Coverage({ group, sessions }: { group: RiskGroup; sessions: number }) {
  const [query, setQuery] = useSearchParams();
  const { alignedSessions, issue } = group;
  if (!Number.isInteger(alignedSessions) || group.members.some(row => !Number.isInteger(row.availableSessions))) {
    return issue ? <p className="research-note">日线不足或交易日不一致，暂停历史风险计算。</p> : null;
  }
  const sameEnd = group.members.every(member => member.priceDate === group.members[0].priceDate);
  const canShorten = sameEnd && alignedSessions >= 20 && alignedSessions < sessions;
  const limited = group.members.filter(row => row.availableSessions < sessions)
    .sort((a, b) => a.availableSessions - b.availableSessions);
  return <>
    {issue && <div className="research-note" role="status">
      {!sameEnd ? '各标的最后收盘日不一致，暂停组内估值与风险计算。缩短窗口无法对齐期末，请核对日线。' :
        <>近 {sessions} 期{issue === 'short_history' ? '连续日线不足' : '交易日不一致'}，暂停历史风险计算。
          {limited.length > 0 && <>最短的是 {labelSymbol(limited[0].instrumentId)}，从 {limited[0].windowStart} 至 {limited[0].priceDate} 有 {limited[0].availableSessions} 期连续收益。</>}
          {canShorten ? <div className="research-actions">
            <button className="secondary-button" type="button" onClick={() => {
              const next = new URLSearchParams(query);
              next.set('sessions', String(alignedSessions));
              setQuery(next, { preventScrollReset: true });
            }}>用共同的 {alignedSessions} 期回看</button>
            <span className="research-muted">切换全部组的窗口，只重读本机归档。</span>
          </div> : alignedSessions < 20 && '共同区间不足 20 期，暂不能缩短窗口。'}
        </>}
    </div>}
    <details className="research-details">
      <summary>连续收盘价覆盖 · {sameEnd ? `共同 ${alignedSessions} / ${sessions} 期` : '期末不一致'}</summary>
      <p className="research-muted">从各自最后一个完整收盘日向前数，遇到缺口即停止。一期收益需要两个相邻收盘价，最多核对当前窗口。
        不跨缺失交易日，不回退估值日期。这里只列出已有报价的标的。</p>
      <DataTable caption="回看窗口日线覆盖" stickyFirst numericColumns={[1, 2]} labels={['标的', '连续收益期数', '差额（期）', '首个收盘', '最后收盘', '日线来源']}>
        {[...group.members].sort((a, b) => a.availableSessions - b.availableSessions).map(row =>
          <tr key={row.instrumentId}><th scope="row">{labelSymbol(row.instrumentId)}</th>
            <td className="table-number">{row.availableSessions}</td>
            <td className="table-number">{sessions - row.availableSessions}</td>
            <td>{row.windowStart}</td><td>{row.priceDate}{row.stale && ' · 已过期'}</td>
            <td>{sourceLabel[row.source] ?? row.source}</td></tr>)}
      </DataTable>
    </details>
  </>;
}

function RiskPanel({ group, sessions }: { group: RiskGroup; sessions: number }) {
  const name = `${group.assetClass === 'equity' ? '美股' : '加密货币'} · ${group.currency}`;
  const members = [...group.members].sort((a, b) => (b.contributionPct ?? 0) - (a.contributionPct ?? 0));
  const top = members[0];
  return <Panel title={name} action={<div className="research-meta">
    {group.demo && <FixtureBadge />}
    {members.some((row) => row.stale) && <span className="research-tag" data-state="stale">含过期日线</span>}
    {group.start && <span>{group.start} 至 {group.end}</span>}
  </div>}>
    {group.issue ? <Coverage group={group} sessions={sessions} /> :
      <>
        <dl className="research-metrics risk-metrics">
          <div><dt>组内市值 · {group.currency}</dt><dd>{formatNumber(group.marketValue)}</dd></div>
          <div><dt>年化波动率</dt><dd>{pct(group.volatilityPct)}</dd></div>
          <div><dt>最大回撤</dt><dd>{pct(group.maxDrawdownPct)}</dd></div>
          <div><dt>最弱单日 · {group.worstDay}</dt><dd>{signed(group.worstReturnPct)}</dd></div>
        </dl>
        <Drawdown group={group} />
        <WindowAttribution group={group} />
        <p className="research-note">{top.contributionPct === null ? '组合波动接近零，无法分摊波动贡献。' :
          <>波动贡献最高的是 <strong>{labelSymbol(top.instrumentId)}</strong>，占组内波动的 {pct(top.contributionPct)}，市值权重为 {pct(top.weightPct)}。</>}</p>
      </>}
    <DataTable caption={`${name} 风险分解`} stickyFirst numericColumns={[1, 2, 3, 4, 5]}
      labels={['标的', '市值权重', '波动贡献', '弱势日平均贡献', '年化波动率', 'CMF 20', '日线与来源']}>
      {members.map((row) => <tr key={row.instrumentId}>
        <th scope="row"><Link className="text-link" to={stockPath(row.instrumentId)}>{labelSymbol(row.instrumentId)}</Link></th>
        <td className="table-number"><Allocation value={row.weightPct} /></td>
        <td className="table-number"><Allocation value={row.contributionPct} /></td>
        <td className="table-number">{signed(row.weakDayContributionPp ?? null, 'pp')}</td>
        <td className="table-number">{pct(row.volatilityPct)}</td>
        <td className="table-number">{row.cmf20?.toFixed(3) ?? '—'}</td>
        <td>{row.priceDate} · {sourceLabel[row.source] ?? row.source} {row.stale && <span className="research-tag" data-state="stale">已过期</span>}</td>
      </tr>)}
    </DataTable>
    {!group.issue && <Coverage group={group} sessions={sessions} />}
    <CashReplay group={group} />
    <Shock group={group} />
    <RateSensitivity group={group} />
    <PolicyReaction group={group} />
    {!group.issue && <div className="risk-trades">
      <h3>美国 CPI 公告窗口{group.demo && ' · 模拟事件'}</h3>
      {group.cpiReactions.length ? <>
        <p className="research-note">D0 为公告后首次收盘，D5 为再过 5 期的收盘。累计涨跌从公告前收盘算起，包含公告前波动，不能单独归因于 CPI。</p>
        <DataTable caption={`${name} CPI 窗口`} stickyFirst numericColumns={[3, 4]}
          labels={['参考月', '公布时间', '基准日 → D0', 'D0 涨跌', 'D5 累计', 'D0 影响最大']}>
          {group.cpiReactions.map((event) => {
            const url = safeSourceUrl(event.sourceUrl);
            return <tr key={event.referenceMonth}>
              <th scope="row">{url ? <a className="text-link" href={url} rel="noreferrer" target="_blank">{event.referenceMonth}</a> : event.referenceMonth}</th>
              <td><UtcTime value={event.releasedAt} /></td>
              <td>{event.baseDate} → {event.dayZero}</td>
              <td className="table-number">{signed(event.returnD0Pct)}</td>
              <td className="table-number">{signed(event.returnD5Pct)}</td>
              <td>{labelSymbol(event.largestMover)} · {signed(event.contributionPp, 'pp')}</td>
            </tr>;
          })}
        </DataTable>
      </> : <p className="research-muted">当前窗口没有能与日线配对的已归档公告。
        {!group.demo && <Link className="text-link" to="/sources">查看公告同步状态</Link>}</p>}
    </div>}
  </Panel>;
}

function TradeTable({ rows, currency }: { rows: TradeFlow[]; currency: string }) {
  const net = rows.reduce((total, row) => total + row.netInvested, 0);
  return <div className="risk-trades">
    <h3>{currency} · {net < 0 ? '净收回' : '净投入'} {formatNumber(Math.abs(net))}</h3>
    <DataTable caption={`${currency} 买卖资金`} stickyFirst numericColumns={[1, 2, 3, 4, 5]}
      labels={['标的', '笔数', '买入额', '卖出额', '手续费', '净投入']}>
      {rows.map((row) => <tr key={row.instrumentId}>
        <th scope="row">{labelSymbol(row.instrumentId)}</th>
        <td className="table-number">{row.trades}</td>
        {[row.bought, row.sold, row.fees, row.netInvested].map((value, i) =>
          <td className="table-number" key={i}>{formatNumber(value)}</td>)}
      </tr>)}
    </DataTable>
  </div>;
}

export function RiskPage() {
  const review = useLoaderData<typeof loadRisk>();
  const [query, setQuery] = useSearchParams();
  const hidden = useHiddenAmounts();
  const revalidator = useRevalidator();
  const days = Number(query.get('days') || 30);
  function selector(key: string, title: string, value: number, options: number[], unit: string) {
    return <label className="research-field"><span>{title}</span>
      <select value={value} onChange={(event) => {
        const next = new URLSearchParams(query);
        next.set(key, event.currentTarget.value);
        setQuery(next, { preventScrollReset: true });
      }}>
        {Array.from(new Set([...options, value])).sort((a, b) => a - b).map((option) =>
          <option key={option} value={option}>近 {option} {unit}</option>)}
      </select>
    </label>;
  }
  return <>
    <PageHeading title="风险与资金" description="用当前持仓回看历史波动，按币种核对个人买卖资金。">
      <Link className="research-ghost-link" to="/portfolio">个人持仓</Link>
      <Link className="research-ghost-link" to="/workspace/claude?focus=etf">ETF 净发行</Link>
      <Link className="research-ghost-link" to="/workspace/claude?focus=flows">跨境资金</Link>
      <Link className="research-ghost-link" to="/workspace/claude?focus=positions">机构期货持仓</Link>
      <Link className="research-ghost-link" to="/screener?sort=cmf20">市场量价</Link>
      <AmountPrivacy scope="风险与资金" />
    </PageHeading>
    {hidden ? <StatePanel title="持仓与资金已隐藏" description="显示金额后查看持仓风险和买卖记录。" /> :
      <div className="research-stack risk-stack">
        <div className="research-actions risk-controls">
          {selector('sessions', '回看窗口', review.sessions, [20, 60, 120], '期')}
          {selector('days', '买卖记录', days, [7, 30, 90, 365], '天')}
          <button className="secondary-button" type="button" disabled={revalidator.state !== 'idle'}
            onClick={() => void revalidator.revalidate()}><RefreshCw size={15} aria-hidden="true" />刷新归档</button>
          <span className="research-muted">核对时间 <UtcTime value={review.asOf} /></span>
        </div>
        {review.missing.length > 0 && <div className="research-note" role="status">
          <span className="research-tag" data-tone="warn">估值不完整</span> {review.missing.map(labelSymbol).join('、')} 缺少可用收盘价，已从各组剔除。
          <Link className="text-link" to="/">前往总览生成报告</Link>
        </div>}
        {review.leveraged.length > 0 && <p className="research-note">{review.leveraged.map(labelSymbol).join('、')} 设置了杠杆。以下仅按持仓市值计算，未模拟融资或强平。</p>}
        {!review.groups.length && <StatePanel title="暂无可分析的持仓" description="先在个人持仓中记录标的，再到市场总览生成一份含该标的的研究报告。" />}
        <RateSources rows={review.publicSources} />
        <EarningsExposure review={review} />
        <HoldingStatements review={review} />
        {review.groups.map((group) => <RiskPanel key={`${review.revision}-${review.sessions}-${group.assetClass}-${group.currency}-${group.demo}-${group.members.map(m => m.snapshotId).join()}`} group={group} sessions={review.sessions} />)}
        <details className="research-details"><summary>风险与量价指标如何计算</summary>
          <p className="research-note">按市场、币种及数据类型分组。假设每天恢复到当前组内市值权重，用连续收盘价回看，不含股息、税费和现金，不能代表账户实际收益。美股按 252 期、加密货币按 365 期年化。最大回撤从窗口起点或后续高点算至之后低点。</p>
          <p className="research-note">波动贡献等于市值权重乘以标的与组合日收益的协方差，再除以组合日收益方差。负贡献说明在本窗口内抵消了部分波动，其他标的的贡献可能超过 100%。条形长度上限为 100%。</p>
          <p className="research-note">CMF 20 按成交量加权衡量近 20 期收盘价在日内区间的位置。正值偏向高点，负值偏向低点，无法据此确认机构资金进出。</p>
        </details>
        <Panel title="个人买卖资金" action={<Link className="text-link" to="/portfolio#position-activity">核对操作记录</Link>}>
          <p className="research-note">自 <UtcTime value={review.flowSince} /> 起，净投入为买入额减卖出额加手续费，负值表示收回资金。仅统计本地买卖记录，含已清仓标的。编辑与导入不计入。</p>
          {!review.flows.length && <p className="research-muted">所选期间没有买卖记录。</p>}
          {Array.from(new Set(review.flows.map((row) => row.currency))).map((currency) =>
            <TradeTable key={currency} currency={currency} rows={review.flows.filter((row) => row.currency === currency)} />)}
        </Panel>
      </div>}
  </>;
}
