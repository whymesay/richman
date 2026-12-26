import { Link } from 'react-router';
import { UtcTime } from '../../shared/display';
import { companyPath } from './contract';
import { CashDrivers } from './CashDrivers';
import { TableFrame } from '../../shared/surfaces';
import { delta, fmt, periods, Source, sources } from './common';
import type { CompanyQuality, RollingWindow } from './contract';
import { cashDivergence, focusQuality, periodConflict, qualityLabel } from './quality';

const methods = {
  annual: '同一截止日的全年报表',
  quarters: '连续四个单季相加',
  rollForward: '上一财年 + 本年累计 − 上年同期累计',
};
const names = { ...periods, ytd: '累计' };
const fcf = ({ cash, capex }: Pick<RollingWindow, 'cash' | 'capex'>) => cash == null || capex == null ? null : cash - capex;

function WindowDetails({ data, end }: { data: RollingWindow; end: string }) {
  const charge = data.terms.some(term => term.purchaseBasis === 'productivePurchases') ? '购置生产性资产' : '资本开支';
  const title = '截至 ' + end + ' 的近 12 个月';
  return <div className="op-window">
    <strong>{title}</strong>
    <TableFrame label={title}>
      <table className="ui-table" data-sticky="first">
        <caption className="sr-only">{title}</caption>
        <thead><tr><th scope="col">期间与来源</th><th scope="col">营业收入</th><th scope="col">营业利润</th>
          <th scope="col">经营现金流</th><th scope="col">{charge}</th><th scope="col">自由现金流</th></tr></thead>
        <tbody>{data.terms.map(term => <tr key={term.period + term.end}>
          <th scope="row">
            <span>{term.subtract ? '− ' : '+ '}{names[term.period]} {term.start && term.start + ' 至 '}{term.end}</span>
            <small>{term.available} {term.filedKnown ? '披露' : '采集'} · {term.reference}
              {term.observed && term.filedKnown && <> · 采集于 <UtcTime value={term.observed} /></>}
              <Source url={term.url} /><Source url={term.baseUrl} label="基期" /></small>
          </th>
          <td>{fmt(term.revenue)}</td><td>{fmt(term.operating)}</td>
          <td>{fmt(term.cash)}</td><td>{fmt(term.capex)}</td><td>{fmt(fcf(term))}</td>
        </tr>)}</tbody>
        <tfoot><tr><th scope="row">近 12 个月合计</th>
          <td>{fmt(data.revenue)}</td><td>{fmt(data.operating)}</td>
          <td>{fmt(data.cash)}</td><td>{fmt(data.capex)}</td><td>{fmt(fcf(data))}</td>
        </tr></tfoot>
      </table>
    </TableFrame>
    <p>营业利润率 {fmt(data.operating == null ? null : data.operating / data.revenue * 100, '%')} ·
      自由现金流率 {fmt(fcf(data) == null ? null : fcf(data)! / data.revenue * 100, '%')}</p>
  </div>;
}

export function RollingPerformance({ quality, history = false }: { quality: CompanyQuality; history?: boolean }) {
  const { current, prior, rolling, rollingEvidence } = quality;
  if (!current || !prior) return null;
  const link = !history && <Link className="text-link" to={companyPath(quality.instrumentId, 'financials') +
    '&period=ttm&source=' + current.source}>查看历期变化 ↗</Link>;
  if (!history && current.period === 'annual') return <div className="op-links">{link}</div>;
  if (!rolling || !rollingEvidence) return <p>未凑齐两段连续、同口径的近 12 个月报表，暂不计算全年同比。{link}</p>;
  const contrast = current.period === 'quarter' && periodConflict(quality);
  const divergence = cashDivergence(rolling);
  const { current: now, prior: before } = rollingEvidence;
  const productive = rolling.purchaseBasis === 'productivePurchases';
  return <div className="op-rolling" role="group" aria-label="近 12 个月经营对照">
    <div className="op-heading">
      <strong>近 12 个月</strong>
      <strong data-trend={rolling.trend}>{qualityLabel(focusQuality(quality, true))}</strong>
      <span>{current.end} 对比 {prior.end} · {sources[current.source]}</span>
      {link}
    </div>
    {(contrast || divergence) && <p className="op-estimate">{[contrast, divergence && '近 12 个月' + divergence].filter(Boolean).join('。')}</p>}
    {productive && <p className="op-estimate">按生产性资产购置支出扣减经营现金流，支出可能包含无形资产。</p>}
    <dl className="op-figures">
      <div><dt>收入同比</dt><dd>{delta(rolling.growthPct)}</dd></div>
      <div><dt>营业利润率变化</dt><dd>{delta(rolling.marginChangePp, ' pp')}</dd></div>
      <div><dt>营业利润增减</dt><dd>{delta(rolling.operatingChange, '')}</dd></div>
      <div><dt>自由现金流增减</dt><dd>{delta(rolling.cashChange, '')}</dd></div>
    </dl>
    <CashDrivers change={rolling.cashChange} productive={productive}
      operating={now.cash != null && before.cash != null ? now.cash - before.cash : null}
      purchases={now.capex != null && before.capex != null ? now.capex - before.capex : null} />
    <p className="op-split">{rolling.cashMarginChangePp != null ? <>
      每 100 美元收入产生的自由现金流同比变化 <b>{delta(rolling.cashMarginChangePp, ' 美元')}</b>。
    </> : '经营现金流或购置支出缺失、口径不一或无法核实，暂停比较自由现金流。'}
      {methods[rolling.method]}，金额以百万美元计。</p>
    <details>
      <summary>核对近 12 个月的计算和来源</summary>
      <p>先汇总各期金额，再用营业利润或自由现金流除以收入。自由现金流按经营现金流减{productive ? '生产性资产购置支出' : '资本开支'}计算。表内显示各期原值，按行首符号加减。</p>
      <WindowDetails data={rollingEvidence.current} end={current.end} />
      <WindowDetails data={rollingEvidence.prior} end={prior.end} />
    </details>
  </div>;
}
