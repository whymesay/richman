import { useState } from 'react';
import { DataTable, formatNumber } from '../ui';
import { downloadCsv } from '../downloadCsv';
import { flowWindows } from './flowComparison';
import type { TicMonth } from './contract';

type Row = NonNullable<ReturnType<typeof flowWindows>>['sectors'][number];

function amount(value: number | null) {
  return value === null ? '—' : (value > 0 ? '+' : '') + formatNumber(value / 100);
}

function direction(row: Row) {
  if (row.current === null || row.previous === null || row.difference === null) return '—';
  if (!row.current) return '买卖持平';
  if (row.reversed) return row.current > 0 ? '转为净买入' : '转为净卖出';
  const sign = row.current > 0 ? '净买入' : '净卖出';
  if (!row.previous) return sign;
  const change = Math.abs(row.current) - Math.abs(row.previous);
  return sign + (change > 0 ? '扩大' : change < 0 ? '收窄' : '持平');
}

function Compare({ caption, rows, column }: { caption: string; rows: Row[]; column: string }) {
  return <>
    <h3>{caption}</h3>
    <DataTable caption={caption} labels={[column, '上期', '本期', '净买入变化', '方向']}
      numericColumns={[1, 2, 3]} stickyFirst>
      {rows.map(row => <tr key={row.name}>
        <th scope="row">{row.name}</th>
        <td className="table-number">{amount(row.previous)}</td>
        <td className="table-number">{amount(row.current)}</td>
        <td className="table-number">{amount(row.difference)}</td>
        <td>{row.reversed ? <strong>{direction(row)}</strong> : direction(row)}</td>
      </tr>)}
    </DataTable>
  </>;
}

export function FlowWindows({ history, category, scope, code }: {
  history: TicMonth[]; category: string; scope: string; code: string;
}) {
  const [months, select] = useState(3);
  const [flips, setFlips] = useState(false);
  const lengths = [1, 3, 6].filter(n => n * 2 <= history.length);
  const length = lengths.includes(months) ? months : lengths[0];
  const windows = flowWindows(history, length, category, code);
  if (!windows) return null;
  const { sectors, assets, areas, previous, current } = windows;
  const shown = areas.filter(row => !flips || row.reversed);
  const missing = areas.filter(row => row.difference === null).length;
  function download() {
    const cells = (label: string, rows: Row[]) => rows.map(r =>
      [label, r.name, previous, current, r.previous, r.current, r.difference, r.reversed ? '是' : r.difference === null ? null : '否']);
    downloadCsv('tic-windows-' + history[0].month.slice(0, 7) + '-' + length + 'm',
      ['分组', '项目', '上期月份', '本期月份', '上期净买入（百万美元）', '本期净买入（百万美元）', '变化（百万美元）', '买卖反转'],
      [...cells('证券 · ' + scope, assets), ...cells('部门 · ' + category, sectors), ...cells('地区 · ' + category, areas)],
      [0, 1, 2, 3]);
  }
  return <details className="research-details flow-windows">
    <summary>比较相邻窗口的净买入变化</summary>
    <div className="research-actions claude-topics" role="group" aria-label="每期月份数">
      {lengths.map(n => <button key={n} type="button" className="secondary-button"
        aria-pressed={length === n} onClick={() => select(n)}>{n} 个月</button>)}
      <button type="button" className="button-quiet" onClick={download}>导出全部窗口对比 CSV</button>
    </div>
    <p className="research-note">上期 {previous} · 本期 {current} · 亿美元</p>
    <p className="research-muted">两期不重叠。正数为净买入，负数为净卖出。变化为本期减上期，不含估值变动。缺月的窗口留空。</p>
    <Compare caption={scope + ' · 分证券净买入'} rows={assets} column="证券" />
    <Compare caption={category + ' · 境外部门拆分'} rows={sectors} column="部门" />
    <p className="research-muted">合计减官方按同期差额推算。按部门和按地区的范围重叠，不能相加。此处仅作本地比较。</p>
    {!!areas.length && <>
      <div className="research-actions claude-topics">
        <button type="button" className="secondary-button" aria-pressed={flips} onClick={() => setFlips(!flips)}>
          仅看买卖反转 · {areas.filter(row => row.reversed).length}
        </button>
        {!!missing && <span className="research-muted">{missing} 个地区数据不全</span>}
      </div>
      {shown.length ? <Compare caption={category + ' · 所列地区净买入'} rows={shown} column="地区" />
        : <p className="research-note">有完整数据的所列地区未发生买卖反转。</p>}
      <p className="research-muted">按变化绝对值排序。地区可能反映托管地，无法识别最终投资者。导出包含全部所列地区。</p>
    </>}
  </details>;
}
