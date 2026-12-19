import { Link } from 'react-router';
import { radarPath } from './api';
import { historyPath } from '../claude/api';
import { CashBridge } from '../claude/CashBridge';
import { useState } from 'react';
import { UtcTime, safeSourceUrl } from '../../shared/display';
import type { BalanceCheck, MicronTiming, RadarEvent } from './contract';

const number = new Intl.NumberFormat('zh-CN', { maximumFractionDigits: 2 });
const amount = (n: number) => number.format(n / 1e8);
const change = (n: number) => (n > 0 ? '+' : '') + amount(n);
const names = { MSFT: '微软', NVDA: '英伟达', MU: '美光' };

function finding(row: BalanceCheck, total: number) {
  if (!row.adjacent) return '跨多个季度，无法用这段余额变化解释当季经营现金流。需要补齐上季末余额。';
  if (total > 0 && row.cashLessIncome < 0) return '应收与存货合计增加，经营现金流低于利润。核对应付变动、减值与现金流量表的调整项。';
  if (total > 0) return '应收与存货合计增加，经营现金流仍覆盖利润。核对新增应收能否在下季回收。';
  if (row.cashLessIncome < 0) return '应收与存货合计未上升。两项余额合计无法解释现金缺口，需核对应付和其他调整。';
  return '应收与存货合计未上升，经营现金流覆盖利润。核对季末集中收款对本季现金流的影响。';
}

export function CollectionPlan({ event }: { event: RadarEvent }) {
  const plan = event.collectionPlan;
  if (!plan) return null;
  const outcome = event.checks.find(c => c.kind === 'muCollection');
  return <section className="collection-comparison" aria-label="下季回款验证">
    <strong>美光 · 下季回款验证{outcome ? '已完成' : '条件'}</strong>
    <p>与 {plan.end} 对比，营收至少 {amount(plan.sales)} 亿美元，应收余额低于 {amount(plan.receivables)} 亿美元。
      还需应收调整转正，且剔除其他非流动负债调整后，经营现金流仍能覆盖净利润。</p>
    <p>{outcome?.text ?? <>半年累计减首季，还原第二财季。另看经营现金流扣除固定资产购置支出后能否超过
      {amount(plan.cashAfterSpend)} 亿美元。数据不齐时保留待核查状态。</>}</p>
    <div className="signal-meta">
      <Link className="signal-link" to={historyPath(plan.reportId)}>原研判 ↗</Link>
      <UtcTime value={plan.registeredAt} />
      <Link className="signal-link" to={radarPath + '?view=review&track=' + event.id}>核查进度 →</Link>
    </div>
  </section>;
}

export function QuarterComparison({ data }: { data: MicronTiming }) {
  const source = safeSourceUrl(data.url);
  const delta = data.gapPp - data.priorGapPp;
  const figures = [
    ['净利率', data.priorMarginPct, data.marginPct, '%'],
    ['经营现金流率', data.priorMarginPct + data.priorGapPp, data.marginPct + data.gapPp, '%'],
    ['两者之差（百分点）', data.priorGapPp, data.gapPp, ''],
  ] as const;
  return <section className="collection-comparison signal-market quarter-comparison" aria-label="美光相邻季度核查">
    <strong>美光 · 经营现金流率减净利率{delta === 0 ? '环比持平' :
      '环比' + (delta < 0 ? '下降 ' : '上升 ') + number.format(Math.abs(delta)) + ' 个百分点'}</strong>
    <table>
      <caption>同一公告 · 上季与本季</caption>
      <thead><tr><th scope="col">季末</th><th scope="col">{data.base}</th><th scope="col">{data.end}</th></tr></thead>
      <tbody>{figures.map(([label, previous, current, unit]) => <tr key={label}>
        <th scope="row">{label}</th><td>{number.format(previous)}{unit}</td><td>{number.format(current)}{unit}</td>
      </tr>)}</tbody>
    </table>
    <p>应收余额环比 {number.format(data.receivablesGrowthPct)}%，单季营收环比 {number.format(data.salesGrowthPct)}%。
      季末余额会受发货和结算时点影响，还需核对后续回款。</p>
    {data.cash && <CashBridge current={data.cash.columns[0]} prior={data.cash.columns[1]}
      checkedAt={data.cash.checkedAt} balanceChange={data.cash.balanceChange} />}
    <small>{source && <a href={source} target="_blank" rel="noreferrer">本季公告 ↗</a>} · 本机核验 <UtcTime value={data.capturedAt} /></small>
  </section>;
}

export function ConversionSummary({ row }: { row: BalanceCheck }) {
  const c = row.conversion;
  if (!c) return null;
  const delta = c.marginGap - c.previousGap;
  return <div className="collection-comparison">
    <strong>经营现金流率减净利率 · {delta === 0 ? '同比持平' :
      '同比' + (delta > 0 ? '上升 ' : '下降 ') + number.format(Math.abs(delta)) + ' 个百分点'}</strong>
    <p>上年同期 {number.format(c.previousGap)} → 本季 {number.format(c.marginGap)} 个百分点。
      {c.marginGap < 0 ? '本季经营现金流低于净利润。' : c.marginGap > 0 ? '本季经营现金流高于净利润。' : ''}</p>
    <p>期末应收占单季收入 {number.format(c.receivablesPct)}%，存货占 {number.format(c.inventoryPct)}%。</p>
  </div>;
}

export function CollectionComparison({ row }: { row: BalanceCheck }) {
  const g = row.growth;
  if (!g || !row.adjacent) return null;
  const source = safeSourceUrl(g.previousUrl);
  const pct = (value: number) => number.format(value) + '%';
  return <div className="collection-comparison">
    <strong>{row.symbol} · 应收增幅{g.spreadPp === 0 ? '与收入持平' :
      (g.spreadPp > 0 ? '高于' : '低于') + '收入增幅 ' + number.format(Math.abs(g.spreadPp)) + ' 个百分点'}</strong>
    <p>应收环比 {pct(g.receivablesGrowthPct)}，单季收入环比 {pct(g.salesGrowthPct)}。
      {g.spreadPp > 0 ? '下季核对应收回收、账龄与现金流。' : '核对季末集中回款与季节性。'}</p>
    <details>
      <summary>核对两季收入 · {g.imported ? (g.extracted ? '本地导入摘录' : '本地导入') :
        g.imported === null ? '历史来源待确认' : '已归档公告'}</summary>
      <p>{row.base} 至 {row.end}，单季收入 {amount(g.previousSales)} → {amount(g.sales)} 亿美元。
        期末应收 {amount(row.priorReceivables)} → {amount(row.receivables)} 亿美元。</p>
      <p>增速差按应收增幅减收入增幅计算。没有使用赊销明细，无法据此判断实际回款天数。</p>
      {source && <a href={source} target="_blank" rel="noreferrer">上季公告 · {g.previousFiled} ↗</a>}
      <small> · 本机补证 <UtcTime value={g.capturedAt} /></small>
    </details>
  </div>;
}

function BalanceCard({ row }: { row: BalanceCheck }) {
  const ar = row.receivables - row.priorReceivables;
  const stock = row.inventories - row.priorInventories;
  const url = safeSourceUrl(row.url);
  const arLabel = row.symbol === 'MU' ? '应收款项' : '应收账款净额';
  return <article>
    <div className="signal-split">
      <b>{names[row.symbol]} · {row.symbol}</b>
      {url && <a href={url} target="_blank" rel="noreferrer">公告 ↗</a>}
    </div>
    <small>{row.base} 至 {row.end}</small>
    <div className="balance-basis" data-adjacent={row.adjacent}>{row.adjacent ? '相邻季末' : '跨季 · 不作环比'}</div>
    <dl>
      <div><dt>{arLabel}变动</dt><dd>{change(ar)}</dd></div>
      <div><dt>存货变动</dt><dd>{change(stock)}</dd></div>
      <div><dt>剔除两项后覆盖倍数</dt><dd>{row.priorStrippedCoverage.toFixed(2)} → {row.strippedCoverage.toFixed(2)}</dd></div>
      <div><dt>单季经营现金流减净利润</dt><dd>{change(row.cashLessIncome)}</dd></div>
    </dl>
    <p>{finding(row, ar + stock)}</p>
    <ConversionSummary row={row} />
    <CollectionComparison row={row} />
    <details>
      <summary>核对两期余额</summary>
      <dl>
        <div><dt>{arLabel}</dt><dd>{amount(row.priorReceivables)} → {amount(row.receivables)}</dd></div>
        <div><dt>存货</dt><dd>{amount(row.priorInventories)} → {amount(row.inventories)}</dd></div>
        <div><dt>流动资产</dt><dd>{amount(row.priorAssets)} → {amount(row.assets)}</dd></div>
        <div><dt>流动负债</dt><dd>{amount(row.priorObligations)} → {amount(row.obligations)}</dd></div>
      </dl>
      <small>本机核对 <UtcTime value={row.capturedAt} /></small>
    </details>
  </article>;
}

function CollectionStress({ rows }: { rows: BalanceCheck[] }) {
  const [pct, setPct] = useState(2);
  const available = rows.filter(row => row.conversion?.sales > 0);
  if (!available.length) return null;
  const scenario = available.map(row => {
    const delayed = row.conversion.sales * pct / 100;
    const after = row.cashLessIncome - delayed;
    return { row, delayed, after, crossed: row.cashLessIncome >= 0 && after < 0 };
  });
  const crossed = scenario.filter(s => s.crossed).map(s => s.row.symbol);
  return <section className="collection-stress" aria-label="回款压力试算">
    <div className="signal-split">
      <h4>回款压力试算</h4>
      <small>假设情景 · 亿美元</small>
    </div>
    <label>延后收回的金额占单季收入 <b>{pct.toFixed(1)}%</b>
      <input type="range" min={0} max={10} step={0.1} value={pct}
        aria-label="延后收回的金额占单季收入" aria-valuetext={pct.toFixed(1) + '%'}
        onChange={e => setPct(e.currentTarget.valueAsNumber)} />
    </label>
    <div className="stress-presets">{[0, 1, 2, 5, 10].map(value =>
      <button type="button" key={value} aria-pressed={pct === value} onClick={() => setPct(value)}>
        {value === 0 ? '原值' : value + '%'}
      </button>)}</div>
    <p>经营现金流减净利润 · 公告值 → 试算值</p>
    <ul>{scenario.map(({ row, delayed, after, crossed }) => <li key={row.symbol}>
      <div className="signal-split">
        <b>{names[row.symbol]} · {row.symbol}</b>
        <span>{change(row.cashLessIncome)} → <strong data-crossed={crossed}>{change(after)}</strong></span>
      </div>
      <small>延后收回 {amount(delayed)} 亿美元 · {row.cashLessIncome < 0 ? '原值已低于零' :
        '收款延后相当于收入的 ' + number.format(row.conversion.marginGap) + '% 时差额归零'}</small>
    </li>)}</ul>
    <p aria-live="polite">{crossed.length ? crossed.join('、') + ' 在本情景下从覆盖净利润转为不足。' :
      '本情景未使原先能覆盖净利润的公司转为不足。'}</p>
    <small>把部分现金收款移到季末以后，利润与其余现金流保持不变。试算未改变实际披露，不代表逾期或坏账。滑块只影响本页，Agent 使用独立的固定 2% 假设。</small>
  </section>;
}

export function BalancePanel({ rows }: { rows: BalanceCheck[] }) {
  if (!rows?.length) return null;
  return <div className="cycle-review balance-review">
    <div className="signal-split"><h3>回款核查 · 应收与存货</h3><small>余额来自同一公告 · 亿美元 · 本机补充</small></div>
    <div className="cycle-metrics">
      {rows.map(row => <BalanceCard key={row.symbol} row={row} />)}
    </div>
    <CollectionStress key={rows.map(r => r.symbol + r.end).join('-')} rows={rows} />
    <small>覆盖倍数为流动资产扣除应收与存货后除以流动负债。美光披露的应收款项口径较宽。
      两率之差为当季经营现金流减净利润，再除以当季收入。期末余额与当季收入的比值不能直接换算为周转天数。
      余额变动受并购、汇率和重分类等影响，无法直接还原经营现金流。相邻两季的增速差只在本机计算，模型收到的公开指标以当次工具记录为准。</small>
  </div>;
}
