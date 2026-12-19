import { useState } from 'react';
import { Link } from 'react-router';
import { DataTable, Panel } from '../ui';
import { downloadCsv } from '../downloadCsv';
import { CoverageControls } from './CoverageControls';
import { path } from './api';
import type { Packet } from './contract';
import { capitalRows, stressCoverage } from './capitalMath';

const ratio = new Intl.NumberFormat('zh-CN', { maximumFractionDigits: 4 });
const cash = new Intl.NumberFormat('zh-CN', { signDisplay: 'exceptZero', maximumFractionDigits: 4 });

export function WorkingCapital({ packet }: { packet: Packet }) {
  const [delay, setDelay] = useState(0);
  const [inventory, setInventory] = useState(0);
  if (packet.focus !== 'workingCapital') return null;
  const rows = capitalRows(packet.facts);
  if (!rows.length) return null;
  const latest = rows.filter(r => r.latest);
  const scenarios = latest.map(r => ({ ...r, ...stressCoverage(r, delay, inventory) }));
  function download() {
    downloadCsv('working-capital-' + delay + '-' + inventory,
      ['公司', '报表日', '流动资产 USD', '流动负债 USD', '应收 USD', '存货 USD', '应收不计入比例 %', '存货不计入比例 %',
        '情景覆盖倍数', '情景差额 USD', '流动比率', '完全剔除两项后倍数', '原公告'],
      scenarios.map(r => [r.symbol, r.date, r.assets, r.obligations, r.receivables, r.inventory, delay, inventory,
        r.coverage, r.buffer, r.ratio, r.floor, r.url]), [0, 1, 12]);
  }
  return <Panel title="流动负债覆盖对照" action={<span className="research-tag">{latest.length} 家 · 余额按亿美元</span>}>
    <p className="research-muted">各公司以同一份公告列示的两个时点对照。点击编号核对原数。剔除后仍可能含预付等项目，不能视为现金。</p>
    <DataTable caption="按报表日核对流动负债覆盖" stickyFirst numericColumns={[2, 3, 4, 5]}
      labels={['公司', '报表日', '营运资金', '流动比率', '剔除两项后', '两项影响（倍）']}>
      {rows.map(row => <tr key={row.symbol + row.date}>
        <th scope="row"><Link className="text-link" to={path + '?' + new URLSearchParams({ focus: 'balance', instrument: 'XNAS:' + row.symbol })}>
          {row.symbol}</Link> · {row.latest ? '本期' : '对照'}</th>
        <td>{row.date}</td>
        {[cash.format(row.working / 1e8), ratio.format(row.ratio), ratio.format(row.floor)].map((value, i) => {
          const ref = 'E' + (row.offset + 5 + i);
          return <td key={ref} className="table-number"><a className="text-link" href={'#fact-' + ref}>{value} <small>{ref}</small></a></td>;
        })}
        <td className="table-number">{ratio.format((row.receivables + row.inventory) / row.obligations)}</td>
      </tr>)}
    </DataTable>
    <p className="research-muted">营运资金＝流动资产－流动负债。流动比率＝流动资产 ÷ 流动负债。剔除两项后，分子扣除应收与存货。
      美光披露应收款项，其他公司为应收账款净额。分项取整可能造成尾差。</p>
    <details className="research-details coverage-test">
      <summary>试算应收和存货暂时无法变现的影响</summary>
      <p className="research-note">仅对本期试算。假设其他流动资产与流动负债不变，不计入的比例只在浏览器使用，不进入研判。</p>
      <CoverageControls delay={delay} inventory={inventory} setDelay={setDelay} setInventory={setInventory} />
      <DataTable caption="应收与存货变现情景" labels={['公司', '覆盖倍数', '距 1 倍差额', '应收影响', '存货影响']}
        stickyFirst numericColumns={[1, 2, 3, 4]}>
        {scenarios.map(row => <tr key={row.symbol}>
          <th scope="row">{row.symbol}</th>
          <td className="table-number">{ratio.format(row.coverage)}</td>
          <td className="table-number">{cash.format(row.buffer / 1e8)}</td>
          <td className="table-number">{cash.format(-row.delayed / 1e8)}</td>
          <td className="table-number">{cash.format(-row.held / 1e8)}</td>
        </tr>)}
      </DataTable>
      <p className="research-muted">差额为调整后流动资产减流动负债。负数表示账面覆盖不足一倍，未考虑回款周期、负债到期顺序、经营现金流和融资安排，不能推断违约。</p>
      <div className="research-actions">
        <button className="secondary-button" type="button" onClick={() => { setDelay(0); setInventory(0); }}>恢复报表口径</button>
        <button type="button" className="button-quiet" onClick={download}>导出本期情景 CSV</button>
      </div>
    </details>
  </Panel>;
}
