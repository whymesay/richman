import { Link } from 'react-router';
import { FixtureBadge, UtcTime } from '../../shared/display';
import { TableFrame } from '../../shared/surfaces';
import { amounts, fmt, delta, margin, periods, sources, Source } from './common';
import { companyPath } from './contract';
import { earningsLink, earningsStatus, qualityLabel } from './quality';
import type { CompanyQuality, Filing } from './contract';
import { CashDrivers } from './CashDrivers';
import { RollingPerformance } from './RollingPerformance';
import './operating-bridge.css';

const bases = { operating: '经营收入', total: '总收入', reported: '报表收入' };

function FilingSource({ row }: { row: Filing }) {
  return <div className="op-source">
    <strong>{row.end}</strong>
    <span>{sources[row.source]} · {row.reference}</span>
    {row.filedKnown ? <span>{row.filed} 披露</span> : <span>披露日未核实</span>}
    {!!row.observed && <span>采集于 <UtcTime value={row.observed} /></span>}
    <Source url={row.url} label="查阅来源" />
    {row.baseUrl && row.url !== row.baseUrl && <Source url={row.baseUrl} label="基期来源" />}
  </div>;
}

function CashReconciliation({ row }: { row: Filing }) {
  const proof = row.secCash;
  if (!proof) return null;
  const { cumulative, previous, previousEnd, previousFiled, previousUrl } = proof;
  const productive = proof.purchaseBasis === 'productivePurchases';
  return <div className="op-proof">
    <div className="op-source">
      <strong>{row.end} · 第 {proof.quarter} 财季</strong>
      <Source url={row.url} label={row.filed + ' 本期申报'} />
      <Source url={previousUrl} label={previousFiled + ' 上期申报'} />
    </div>
    <p>财年起点 {proof.start}。两份报表的累计数相减，收入、营业利润、净利润和已单列的毛利润差额须与本期申报的单季金额逐项相等。</p>
    <TableFrame label={row.end + ' 累计差额核对'}>
      <table className="ui-table">
        <caption className="sr-only">{row.end} 累计差额核对</caption>
        <thead><tr><th scope="col">百万美元</th><th scope="col">累计至 {row.end}</th>
          <th scope="col">累计至 {previousEnd}</th><th scope="col">相减得单季</th><th scope="col">单季披露</th></tr></thead>
        <tbody>{(['revenue', 'gross', 'operating', 'net', 'cash', 'capex'] as const).map(field =>
          <tr key={field}>
            <th scope="row">{field === 'capex' && productive ? '购置生产性资产' : amounts[field]}</th>
            <td>{fmt(cumulative[field])}</td><td>{fmt(previous[field])}</td>
            <td>{fmt(cumulative[field] != null && previous[field] != null ? cumulative[field] - previous[field] : null)}</td><td>{fmt(row[field])}</td>
          </tr>)}</tbody>
      </table>
    </TableFrame>
  </div>;
}

function attribution({ bridge }: CompanyQuality) {
  if (!bridge || bridge.operatingChange == null || bridge.revenueEffect == null || bridge.marginEffect == null) {
    return '缺少可比的营业利润，暂时只能核对营收和已披露的现金流。';
  }
  const { operatingChange, revenueEffect, marginEffect, cashChange } = bridge;
  const scale = Math.abs(revenueEffect) > Math.abs(marginEffect);
  const driver = scale ? '收入变化' : '利润率变化';
  const operation = operatingChange > 0 ? '增加' : '减少';
  const first = !operatingChange ? '营业利润与上年同期持平。' :
    `营业利润${operation} ${fmt(Math.abs(operatingChange))} 百万美元，` +
    (Math.abs(revenueEffect) === Math.abs(marginEffect) ? '两项贡献相同。' : `主要来自${driver}。`);
  const second = cashChange == null ? '缺少现金流或资本开支，暂时无法交叉验证。'
    : cashChange === 0 ? '自由现金流持平。' :
      `自由现金流${operatingChange * cashChange < 0 ? '却' : ''}${cashChange > 0 ? '增加' : '减少'} ${fmt(Math.abs(cashChange))} 百万美元。`;
  return first + second;
}

export function OperatingBridge({ quality, compact = false, rollingFirst = false }: {
  quality: CompanyQuality; compact?: boolean; rollingFirst?: boolean;
}) {
  const { instrumentId, demo, current, prior, bridge, status, trend, nextEarnings } = quality;
  const derived = bridge?.cashBasis === 'secDifference';
  const a = derived ? prior?.secCash : prior;
  const b = derived ? current?.secCash : current;
  const inferred = derived || bridge?.cashBasis === 'issuerDifference';
  const operatingCashChange = b?.cash != null && a?.cash != null ? b.cash - a.cash : null;
  const productive = bridge?.purchaseBasis === 'productivePurchases';
  const oldCharge = productive && !derived ? prior?.productivePurchases : a?.capex;
  const newCharge = productive && !derived ? current?.productivePurchases : b?.capex;
  const capexChange = newCharge != null && oldCharge != null ? newCharge - oldCharge : null;
  const rows = bridge && current && prior ? [
    ['营业收入', fmt(prior.revenue), fmt(current.revenue), delta(bridge.growthPct)],
    ['毛利润', fmt(prior.gross), fmt(current.gross), delta(current.gross != null && prior.gross != null ? current.gross - prior.gross : null, '')],
    ['营业利润率', fmt(margin(prior, 'operating'), '%'), fmt(margin(current, 'operating'), '%'), delta(bridge.marginChangePp, ' pp')],
    ['营业利润', fmt(prior.operating), fmt(current.operating), delta(bridge.operatingChange, '')],
    [inferred ? '经营现金流（推算）' : '经营现金流', fmt(a?.cash), fmt(b?.cash), delta(operatingCashChange, '')],
    [(productive ? '购置生产性资产' : '资本开支') + (inferred ? '（推算）' : ''), fmt(oldCharge), fmt(newCharge), delta(capexChange, '')],
    ['自由现金流', fmt(bridge.priorFreeCashFlow), fmt(bridge.freeCashFlow), delta(bridge.cashChange, '')],
  ] : [];
  const link = companyPath(instrumentId, 'financials') + (current ? '&period=' + current.period : '');
  return <div className="op-bridge">
    {rollingFirst && <RollingPerformance quality={quality} />}
    <div className="op-heading">
      <strong data-trend={trend}>{qualityLabel(quality)}</strong>
      {current && <span>{periods[current.period]} · {current.end}{prior && ' 对比 ' + prior.end} · {sources[current.source]}</span>}
      {demo && <FixtureBadge />}
      <Link className="text-link" to={link}>核对原始财报 ↗</Link>
    </div>
    {nextEarnings && <div className="op-calendar">
      <Link className="text-link" to={earningsLink(instrumentId, nextEarnings.date)}>
        下次财报 {nextEarnings.date} · {earningsStatus(nextEarnings)} ↗</Link>
      {nextEarnings.checkedAt && <span>日历核对 <UtcTime value={nextEarnings.checkedAt} /></span>}
      {nextEarnings.stale && <span>日历来源过期或暂不可用，请重新核实日期。</span>}
    </div>}
    {bridge && current && prior ? <>
      <p className="op-summary">{attribution(quality)}</p>
      {productive && <p className="op-estimate">本组按生产性资产购置支出扣减经营现金流，支出可能包含无形资产。请与公司披露的自由现金流定义核对。</p>}
      {inferred && <p className="op-estimate">单季现金流由相邻两期累计金额相减推算。下方可核对原始资料。</p>}
      <dl className="op-figures">
        <div><dt>收入同比</dt><dd>{delta(bridge.growthPct)}</dd></div>
        <div><dt>营业利润率变化</dt><dd>{delta(bridge.marginChangePp, ' pp')}</dd></div>
        <div><dt>营业利润增减</dt><dd>{delta(bridge.operatingChange, '')}</dd></div>
        <div><dt>自由现金流增减</dt><dd>{delta(bridge.cashChange, '')}</dd></div>
      </dl>
      {bridge.operatingChange != null && <div className="op-identity">
        <span>收入贡献 <b>{delta(bridge.revenueEffect, '')}</b></span><span aria-hidden>+</span>
        <span>利润率贡献 <b>{delta(bridge.marginEffect, '')}</b></span><span aria-hidden>＝</span>
        <span>营业利润增减 <b>{delta(bridge.operatingChange, '')}</b></span>
      </div>}
      {bridge.grossMarginEffect != null && bridge.expenseRatioEffect != null &&
        <p className="op-split">利润率贡献中，毛利率变化贡献 <b>{delta(bridge.grossMarginEffect, '')}</b>，
          费用率变化贡献 <b>{delta(bridge.expenseRatioEffect, '')}</b>。</p>}
      <CashDrivers operating={operatingCashChange} purchases={capexChange} change={bridge.cashChange} productive={productive} />
      <p>金额单位为百万美元，pp 为百分点。收入与营业利润率同比同升为改善，同降为走弱，其余为分化。经营变化独立于股价趋势。</p>
      {derived && <details>
        <summary>核对单季现金流推算</summary>
        <CashReconciliation row={current} />
        <CashReconciliation row={prior} />
      </details>}
      <details>
        <summary>核对两期报表与计算口径</summary>
        <TableFrame label="同期财报明细">
          <table className="ui-table">
            <caption className="sr-only">同期财报明细</caption>
            <thead><tr><th scope="col">指标</th><th scope="col">{prior.end}</th><th scope="col">{current.end}</th><th scope="col">同比变化</th></tr></thead>
            <tbody>{rows.map(([name, a, b, change]) => <tr key={name}>
              <th scope="row">{name}</th><td>{a}</td><td>{b}</td><td>{change}</td>
            </tr>)}</tbody>
          </table>
        </TableFrame>
        <p>按{bases[current.revenueBasis]}比较。收入贡献 = 收入增减 × 上年同期营业利润率。利润率贡献 = 本期收入 × 营业利润率之差。
          毛利率贡献 = 本期收入 × 毛利率之差。费用率按（毛利润 − 营业利润）÷ 收入计算，费用率下降对营业利润有正贡献。
          自由现金流 = 经营现金流 − 资本开支。缺失值为 —，分项显示时有舍入。</p>
        <FilingSource row={current} />
        <FilingSource row={prior} />
      </details>
    </> : <>
      <p>{status === 'stale' ? '最近单季期末距今超过 150 天或年度期末超过 460 天，暂停判断。'
        : status === 'incomparable' ? '未找到来源、收入口径、期间均可比的唯一上年同期，暂不做同比判断。'
          : status === 'partial' ? '财报数值超出可比范围，请核实两期数据和单位。'
          : '尚无可核对的财报。可进入公司研究同步公开财报或录入已披露的数据。'}</p>
      {current && <FilingSource row={current} />}
    </>}
    {!rollingFirst && <RollingPerformance quality={quality} />}
    {compact && <div className="op-links">
      <Link className="text-link" to={companyPath(instrumentId, 'valuation')}>核对估值情景 ↗</Link>
      <Link className="text-link" to={companyPath(instrumentId, 'tracking')}>追踪投资逻辑 ↗</Link>
    </div>}
  </div>;
}
