import { Link } from 'react-router';
import { safeSourceUrl } from '../../shared/display';
import { DiscountScenario } from './DiscountScenario';
import { ReviewThreshold } from './CashThreshold';
import { InflationCheck } from './MonthlyHistory';
import { DataTable } from '../ui';
import { historyPath, path } from './api';
import type { CashConversion, ResearchReview } from './contract';
import { amount } from './factFormat';

const number = new Intl.NumberFormat('zh-CN', { minimumFractionDigits: 2, maximumFractionDigits: 2 });
const delta = new Intl.NumberFormat('zh-CN', { signDisplay: 'exceptZero', maximumFractionDigits: 2 });

function PairedCurve({ window }: { window: NonNullable<ResearchReview['nextCurve']> }) {
  const rows = [
    ['原研判窗口', window.originalPairs],
    ['随后五个间隔', window.followingPairs],
  ] as const;
  const available = rows.flatMap(([name, pairs]) => {
    if (pairs?.length !== 6) return [];
    const [a, b] = [pairs[0], pairs[5]];
    const change = (key: 'nominalPct' | 'realPct' | 'compensationPct') => {
      const bp = Math.round((b[key] - a[key]) * 1e8) / 1e6;
      return delta.format(bp) + ' bp';
    };
    return [{ name, a, b, change }];
  });
  if (!available.length) return null;
  return <section className="claude-comparison">
    <h3>同一窗口的十年期利率拆分</h3>
    <DataTable caption="原窗口与后续窗口的十年期名义及实际利率" stickyFirst numericColumns={[2, 3, 4]}
      labels={['窗口', '起止观测日', '名义变化', '实际变化', '通胀补偿代理变化']}>
      {available.map(({ name, a, b, change }) => <tr key={name}>
        <th scope="row">{name}</th>
        <td>{a.sessionDate} 至 {b.sessionDate}</td>
        <td className="table-number">{change('nominalPct')}</td>
        <td className="table-number">{change('realPct')}</td>
        <td className="table-number">{change('compensationPct')}</td>
      </tr>)}
    </DataTable>
    <details className="research-details"><summary>核对各窗口起止值</summary>
      {available.map(({ name, a, b }) => <p key={name}>{name} · 名义收益率 {number.format(a.nominalPct)}% → {number.format(b.nominalPct)}%，
        实际收益率 {number.format(a.realPct)}% → {number.format(b.realPct)}%，
        通胀补偿代理 {number.format(a.compensationPct)}% → {number.format(b.compensationPct)}%。</p>)}
    </details>
    <p className="research-muted">事后补充，使用本机当前的 TIPS 归档，两端与中间四日均须同日配对。
      原研判没有接收这些实际收益率。名义减实际还包含风险和流动性溢价。
      <Link className="text-link" to={path + '?focus=realRates'}>核对实际利率</Link></p>
  </section>;
}

function CurveDirection({ points }: { points: NonNullable<ResearchReview['nextCurve']>['points'] }) {
  if (points.length !== 6) return null;
  const [a, b] = [points[0], points[5]];
  const long = Math.round((b.tenYearPct - a.tenYearPct) * 1e10);
  const short = Math.round((b.twoYearPct - a.twoYearPct) * 1e10);
  const direction = long > 0 ? '上行' : long < 0 ? '下行' : '持平';
  const spread = long > short ? '扩大' : long < short ? '收窄' : '持平';
  return <p className="research-note">十年期收益率{direction}，十年减两年利差{spread}。
    {long <= 0 && long > short && '利差扩大来自短端降幅更大，长端没有上行。'}
    {long > 0 && long <= short && '长端上行幅度未超过短端。'}
  </p>;
}

function CurveWindow({ window }: { window: NonNullable<ResearchReview['nextCurve']> }) {
  if (window.status === 'missing' || window.status === 'revised') return <p className="research-note">
    {window.status === 'missing' ? '未找到从原观察日开始的连续美债观测。' : '原观察日的收益率已有修订。'}
    已暂停等长窗口对照。</p>;
  return <section className="claude-followup">
    <h3>留档后首个完整窗口 · {window.observations} / 5</h3>
    <p className="research-muted">从 {window.anchor} 起算，固定取此后的五个完整报价间隔，与原窗口不重叠。
      下方跟踪表另列最近的滚动结果。</p>
    {window.status === 'complete' && <p>{window.changes.map(f => f.label + ' ' + amount(f)).join(' · ')}</p>}
    {window.status === 'complete' && <CurveDirection points={window.points} />}
    {window.points.length > 0 && <DiscountScenario key={JSON.stringify(window.points)} start={window.points[0]}
      last={window.points[window.points.length - 1]} pending={window.status === 'waiting'} />}
    <PairedCurve window={window} />
    <details className="research-details">
      <summary>查看起点及已收录报价</summary>
      <DataTable caption="留档后固定窗口美债报价" labels={['观测日', '2 年期', '10 年期']} numericColumns={[1, 2]}>
        {window.points.map(p => <tr key={p.sessionDate}>
          <th scope="row">{p.sessionDate}</th>
          <td className="table-number">{number.format(p.twoYearPct)}%</td>
          <td className="table-number">{number.format(p.tenYearPct)}%</td>
        </tr>)}
      </DataTable>
    </details>
  </section>;
}

function CashChange({ value, archive }: { value: CashConversion; archive?: string }) {
  if (value.profit <= 0 || value.priorProfit <= 0) return null;
  const nv = value.principal != null && value.priorPrincipal != null;
  const rows: [string, number, number, number][] = [
    ['经营现金流', value.operating, value.priorOperating, 1],
    [nv ? '购置固定资产和无形资产支出' : '购置固定资产支出', value.capex, value.priorCapex, -1],
  ];
  if (nv) rows.push(['固定资产和无形资产本金偿付', value.principal!, value.priorPrincipal!, -1]);
  if (rows.some(([, a, b]) => !Number.isFinite(a) || !Number.isFinite(b))
      || (archive && value.operandRefs?.length !== rows.length * 2)) return null;
  const metric = (n: number, index: number) => {
    const ratio = number.format(n * 100 / (index < rows.length ? value.profit : value.priorProfit)) + '%';
    const ref = value.operandRefs?.[index];
    return <td className="table-number">{ratio}<br /><small>
      {archive && <Link to={archive + '#fact-' + ref} className="text-link">{ref} · </Link>}
      {number.format(n / 1e6)}
    </small></td>;
  };
  return <details className="research-details">
    <summary>拆解{archive ? '原研判' : '下一季'}的转化率变化</summary>
    <DataTable caption={(archive ? '留档' : '后续') + '单季自由现金流转化率的同比变化来源'}
      labels={['占净利润比重', value.quarter, value.prior, '比重变化', '对转化率的贡献']} stickyFirst numericColumns={[1, 2, 3, 4]}>
      {rows.map(([label, a, b, direction], i) => {
        const change = (a / value.profit - b / value.priorProfit) * 100;
        return <tr key={label}>
          <th scope="row">{label}</th>
          {metric(a, i)}{metric(b, i + rows.length)}
          <td className="table-number">{delta.format(change)} 个百分点</td>
          <td className="table-number">{delta.format(direction * change)} 个百分点</td>
        </tr>;
      })}
    </DataTable>
    <p className="research-muted">本地拆解 · 各项均除以各期净利润。经营现金流比重的变化减去购置支出{nv && '和本金偿付'}比重的变化，
      等于自由现金流转化率的同比变化。支出比重下降时贡献为正，支出金额仍可能上升。金额单位为百万美元。</p>
  </details>;
}

const origin = { snapshot: '当前公告', archived: '历史公告', imported: '本机导入', extract: '公告表格摘录', unknown: '历史公告 · 采集方式未知' };

function Quarter({ value, archive }: { value: CashConversion; archive?: string }) {
  const current = value.cash * 100 / value.profit;
  const prior = value.priorCash * 100 / value.priorProfit;
  const metric = (n: number, index: number) => {
    const amount = number.format(n / 1e6);
    return archive ? <Link className="text-link" to={archive + '#fact-' + value.refs[index]}>{amount}</Link> : amount;
  };
  const source = value.url && safeSourceUrl(value.url);
  return <tr>
    <th scope="row">{archive ? '原研判' : '下一季'}<br /><small>{value.quarter}</small>
      {!archive && source && <><br /><a href={source} rel="noopener noreferrer" target="_blank" className="text-link">
        {origin[value.origin]}</a></>}</th>
    <td className="table-number">{number.format(current)}%<br /><small>{metric(value.cash, 0)} / {metric(value.profit, 1)}</small></td>
    <td className="table-number">{number.format(prior)}%<br /><small>{metric(value.priorCash, 2)} / {metric(value.priorProfit, 3)}</small></td>
    <td className="table-number">{delta.format(current - prior)} 个百分点</td>
  </tr>;
}

export function ReviewChecks({ report }: { report: ResearchReview }) {
  if (report.nextInflation) return <InflationCheck window={report.nextInflation} />;
  if (report.nextCurve) return <CurveWindow window={report.nextCurve} />;
  if (report.cashBaseline) return <section className="claude-followup">
    <h3>单季自由现金流 / 净利润</h3>
    <DataTable caption="利润现金转化率同比复核" stickyFirst labels={['截至', '当季', '上年同期', '同比变化']} numericColumns={[1, 2, 3]}>
      <Quarter value={report.cashBaseline} archive={historyPath(report.id)} />
      {report.nextQuarter && <Quarter value={report.nextQuarter} />}
    </DataTable>
    <p className="research-muted">分子、分母均为百万美元。{report.cashBaseline.principal != null
      ? '英伟达公司口径从经营现金流扣除固定资产和无形资产购置支出及相关本金偿付。'
      : '自由现金流按经营现金流减购置固定资产支出计算。'}
      {report.nextQuarter?.origin && report.nextQuarter.origin !== 'snapshot' && '最新财报已跨过下一季，此处只用本机留存的相邻季度核查。'}
      {!report.nextQuarter && '尚无可核对的下一季及其上年同期正利润数据。'}</p>
    <CashChange value={report.cashBaseline} archive={historyPath(report.id)} />
    {report.nextQuarter ? <CashChange value={report.nextQuarter} /> :
      <ReviewThreshold key={report.id} subject={report.subject} baseline={report.cashBaseline} />}
  </section>;
  if (report.focus === 'inflation') {
    const pairs = report.checks.filter(c => c.previous.start && c.current && c.change === 'new_period');
    if (pairs.some(c => c.current?.start && c.current.start < c.previous.date)) return <p className="research-note">
      部分变化窗口仍有重叠。请结合环比核对变化方向，避免把连续两次滚动数据当作两段独立观察。</p>;
  }
  return null;
}
