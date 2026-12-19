import { useState } from 'react';
import { DataTable, Panel } from '../ui';
import type { Packet, PublicFact } from './contract';
import { companyFree, days, key, period, principal, purchases } from './statementMetrics';
import type { Metric } from './statementMetrics';

const money = new Intl.NumberFormat('zh-CN', { maximumFractionDigits: 2 });
const percent = new Intl.NumberFormat('zh-CN', { minimumFractionDigits: 2, maximumFractionDigits: 2 });
const change = new Intl.NumberFormat('zh-CN', { signDisplay: 'exceptZero', maximumFractionDigits: 2 });
const metrics = [
  '营业收入', '毛利率', '营业利润率', '净利润', '净利率', '经营现金流', '购置固定资产支出', '自由现金流',
  '经营现金流 / 净利润', '自由现金流 / 净利润', '资本开支 / 经营现金流', '资本开支 / 营业收入',
  '自由现金流率', '公司调整后自由现金流', purchases, principal, companyFree, '公司口径自由现金流率', '公司披露自由现金流 / 净利润',
];

export function displayMetric(metric: Metric | undefined, showRefs: boolean) {
  if (!metric) return '—';
  return <>{metric.unit === '%' ? percent.format(metric.value) + '%' : money.format(metric.value / 1000000)}
    {showRefs && <div className="claude-operands">{metric.refs.map((ref, index) =>
      <span key={ref}>{index > 0 && ' / '}<a className="text-link" href={'#fact-' + ref}>{ref}</a></span>)}</div>}
  </>;
}

function CashBridge({ latest, prior }: { latest: Map<string, Metric>; prior: Map<string, Metric> }) {
  function increase(label: string) {
    const a = latest.get(label);
    const b = prior.get(label);
    return a?.unit === 'USD' && b?.unit === 'USD' ? (a.value - b.value) / 1000000 : null;
  }
  const cash = increase('经营现金流');
  if (latest.has(companyFree)) {
    const amounts = ['经营现金流', purchases, principal, companyFree].map(label => latest.get(label)?.value);
    const [operating, bought, payments, disclosed] = amounts;
    if (operating == null || bought == null || payments == null || disclosed == null ||
        operating - bought - payments !== disclosed) return null;
    const million = (n: number) => money.format(n / 1e6);
    return <p className="research-note">公司披露自由现金流 <strong>{million(disclosed)}</strong> 百万美元
      ＝ 经营现金流 {million(operating)} − 购置支出 {million(bought)} − 本金偿付 {million(payments)}。</p>;
  }
  const capex = increase('购置固定资产支出');
  const free = increase('自由现金流');
  if (cash === null || capex === null || free === null || Math.abs(cash - capex - free) > .000001) return null;
  return <p className="research-note">自由现金流同比增减 <strong>{change.format(free)}</strong> 百万美元，
    其中经营现金流变化贡献 {change.format(cash)}，购置固定资产支出变化贡献 {change.format(-capex)}。</p>;
}

function Comparison({ facts, horizon, showRefs }: {
  facts: PublicFact[]; horizon: '全年' | '单季' | '财年累计'; showRefs: boolean;
}) {
  const rows = facts.filter(row => (row.start || row.source.endsWith('_ir')) && row.basis.includes(horizon)).sort((a, b) => b.date.localeCompare(a.date));
  const current = rows[0];
  if (!current) return null;
  const previous = rows.find(fact => {
    const offset = days(current.date, fact.date);
    if (!current.start || !fact.start) {
      return current.source.endsWith('_ir') && fact.source === current.source &&
        current.basis === fact.basis && offset >= 350 && offset <= 380;
    }
    const startOffset = days(current.start, fact.start);
    return offset >= 350 && offset <= 380 && startOffset >= 350 && startOffset <= 380 &&
      Math.abs(offset - startOffset) <= 7 && current.source === fact.source;
  });
  const latest = period(rows.filter(row => key(row) === key(current)), facts);
  const prior = period(previous ? rows.filter(row => key(row) === key(previous)) : [], facts);
  return <section className="claude-comparison">
    <h3>{horizon === '财年累计' ? current.basis : horizon} · 截至 {current.date}</h3>
    <CashBridge latest={latest} prior={prior} />
    <DataTable labels={['指标', '本期', '上年同期', '同比变化']} numericColumns={[1, 2, 3]}
      caption={horizon + '财报对比，金额单位为百万美元'} stickyFirst>
      {metrics.map(label => {
        const a = latest.get(label);
        const b = prior.get(label);
        if (!a && !b) return null;
        const delta = !a || !b || a.unit !== b.unit ? '—' :
          a.unit === '%' ? change.format(a.value - b.value) + ' 个百分点' :
          b.value > 0 ? change.format((a.value / b.value - 1) * 100) + '%' : '—';
        return <tr key={label}>
          <th scope="row">{label}</th>
          <td className="table-number">{displayMetric(a, showRefs)}</td>
          <td className="table-number">{displayMetric(b, showRefs)}</td>
          <td className="table-number">{delta}</td>
        </tr>;
      })}
    </DataTable>
    {!previous && <p className="research-muted">未找到起止日期和期间长度可比的上年数据。</p>}
  </section>;
}

export function Statements({ packet }: { packet: Packet }) {
  const [showRefs, setShowRefs] = useState(false);
  if (!packet.facts.length || !['quality', 'cash'].includes(packet.focus)) return null;
  return <Panel title="财报对比" action={<div className="research-meta">
    <span className="research-tag">本地计算 · 百万美元</span>
    <button type="button" className="button-quiet" aria-pressed={showRefs} onClick={() => setShowRefs(!showRefs)}>
      {showRefs ? '收起证据编号' : '核对证据与比率'}
    </button>
  </div>}>
    {showRefs && <p className="research-note">点击编号定位证据。比率按所示分子除以分母，再乘 100% 展示。</p>}
    {(['单季', '财年累计', '全年'] as const).map(horizon =>
      <Comparison key={horizon} facts={packet.facts} horizon={horizon} showRefs={showRefs} />)}
    <p className="research-muted">{packet.facts.some(row => row.source === 'nvidia_ir')
      ? '公司披露自由现金流为非 GAAP 指标，购置与本金偿付均包含固定资产和无形资产。'
      : '自由现金流按经营现金流减购置固定资产支出计算。'}自由现金流率以营业收入为分母。
      金额同比、现金流比率遇到非正分母时留空。百分比指标对比展示百分点变化。</p>
  </Panel>;
}
