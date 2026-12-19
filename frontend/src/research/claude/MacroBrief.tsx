import { Link } from 'react-router';
import { DataTable, Panel } from '../ui';
import { path } from './api';
import type { Packet } from './contract';

const display = new Intl.NumberFormat('zh-CN', { maximumFractionDigits: 4 });
const signed = new Intl.NumberFormat('zh-CN', { maximumFractionDigits: 4, signDisplay: 'exceptZero' });

export function MacroBrief({ packet, archived = false }: { packet: Packet; archived?: boolean }) {
  if (packet.focus !== 'macroBrief') return null;
  const { facts } = packet;
  const links = !archived && <nav className="research-actions" aria-label="宏观证据来源">
    <Link className="text-link" to={path + '?focus=inflation'}>通胀与就业</Link>
    <Link className="text-link" to={path}>名义美债</Link>
    <Link className="text-link" to={path + '?focus=realRates'}>实际利率</Link>
    <Link className="text-link" to={path + '?focus=policy'}>议息窗口</Link>
  </nav>;
  if (facts.length !== 15 && facts.length !== 18) return <Panel title="核对公开数据">{links}</Panel>;
  function value(index: number) {
    const f = facts[index];
    const number = f.start || f.unit === 'bp' ? signed : display;
    const ref = 'E' + (index + 1);
    return <a href={'#fact-' + ref} className="text-link" title={f.label}>
      {number.format(f.value)}{f.unit === '%' ? '' : ' '}{f.unit} <small>{ref}</small>
    </a>;
  }
  return <Panel title="物价、就业与利率对照" action={<span className="research-tag">本机整理</span>}>
    <h3 className="macro-brief-section">{facts[0].date.slice(0, 7)} · 美国季调月度观测</h3>
    <DataTable caption="物价和失业率变化" labels={['指标', '当月水平', '环比', '近三个月']} numericColumns={[1, 2, 3]} stickyFirst>
      {[0, 3].map(i => <tr key={i}>
        <th scope="row">{i === 0 ? 'CPI' : '失业率'}</th>
        {[i, i + 1, i + 2].map(n => <td className="table-number" key={n}>{value(n)}</td>)}
      </tr>)}
    </DataTable>
    <p className="research-muted">CPI 变动用百分比，失业率变动用百分点。近三个月是累计变化，未经年化。</p>
    <h3 className="macro-brief-section">十年期美债 · 五个配对间隔</h3>
    <DataTable caption="同日美债利率分解" labels={['收益率', facts[9].date, facts[6].date, '变化']} numericColumns={[1, 2, 3]} stickyFirst>
      {['名义', '实际', '通胀补偿代理'].map((name, i) => <tr key={name}>
        <th scope="row">{name}</th>
        {[9 + i, 6 + i, 12 + i].map(n => <td className="table-number" key={n}>{value(n)}</td>)}
      </tr>)}
    </DataTable>
    <p className="research-muted">名义收益率减实际收益率还包含风险和流动性溢价。两组数据频率不同，不能把市场变化直接归因于前一观测月。</p>
    {facts.length === 18 && <>
      <h3 className="macro-brief-section">{facts[15].date} · 已核对的美联储决定</h3>
      <p className="research-note">联邦基金目标区间为 {value(15)} 至 {value(16)}，调整幅度 {value(17)}。</p>
    </>}
    {links}
  </Panel>;
}
