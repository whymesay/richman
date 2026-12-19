import { DataTable, Panel } from '../ui';
import type { Packet, PublicFact } from './contract';

const display = new Intl.NumberFormat('zh-CN', { maximumFractionDigits: 4 });
const delta = new Intl.NumberFormat('zh-CN', { maximumFractionDigits: 4, signDisplay: 'exceptZero' });

function units(fact: PublicFact) {
  return fact.unit === 'USD' ? fact.value / 1e8 : fact.value;
}

export function BalanceSheet({ packet }: { packet: Packet }) {
  if (packet.focus !== 'balance' || packet.facts.length !== 24) return null;
  const current = packet.facts.slice(0, 12);
  const prior = packet.facts.slice(12);
  if (current.some((f, i) => f.label !== prior[i].label || f.unit !== prior[i].unit)) return null;
  const days = (Date.parse(current[0].date) - Date.parse(prior[0].date)) / 86400000;
  const change = (label: string) => {
    const index = current.findIndex(f => f.label === label);
    return index < 0 ? null : units(current[index]) - units(prior[index]);
  };
  const assets = change('流动资产合计');
  const debts = change('流动负债合计');
  const working = change('营运资金');
  function anchor(f: PublicFact, index: number) {
    const ref = 'E' + (index + 1);
    return <a className="text-link" href={'#fact-' + ref}>
      {display.format(units(f))}{f.unit === 'USD' ? '' : f.unit} <small>{ref}</small>
    </a>;
  }
  return <Panel title="短期偿债与资产结构" action={<span className="research-tag">两期相隔 {days} 天</span>}>
    {assets !== null && debts !== null && working !== null && <p className="research-note">
      流动资产变化 {delta.format(assets)} 亿美元，流动负债变化 {delta.format(debts)} 亿美元，
      营运资金净变化 {delta.format(working)} 亿美元。
    </p>}
    <DataTable caption="资产负债表两时点对照" labels={['项目 · 亿美元', current[0].date, prior[0].date, '两期差额']}
      numericColumns={[1, 2, 3]} stickyFirst>
      {current.map((fact, i) => <tr key={fact.label}>
        <th scope="row">{fact.label}</th>
        <td className="table-number">{anchor(fact, i)}</td>
        <td className="table-number">{anchor(prior[i], i + 12)}</td>
        <td className="table-number">{delta.format(units(fact) - units(prior[i]))}
          {fact.unit === '%' ? ' 个百分点' : fact.unit === 'USD' ? '' : fact.unit}</td>
      </tr>)}
    </DataTable>
    <p className="research-muted">营运资金为流动资产减流动负债，流动比率为两者相除。负债占资产比重含非付息负债。
      应收与存货占比用表中两项余额之和除以流动资产。余额变化可能受季节性、收购和结算时点影响。</p>
  </Panel>;
}
