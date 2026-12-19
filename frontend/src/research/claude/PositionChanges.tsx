import { useState } from 'react';
import { downloadCsv } from '../downloadCsv';
import { DataTable } from '../ui';
import type { FuturesSeries } from './contract';
import { positionIntervals } from './positionChange';

const pp = new Intl.NumberFormat('zh-CN', { signDisplay: 'exceptZero', maximumFractionDigits: 4 });
const count = new Intl.NumberFormat('zh-CN', { signDisplay: 'exceptZero' });
const total = new Intl.NumberFormat('zh-CN');

export function PositionChanges({ series }: { series: FuturesSeries }) {
  const [selected, choose] = useState('');
  const [onlyOpposite, filter] = useState(false);
  const intervals = positionIntervals(series).reverse();
  const opposite = intervals.filter(row => row.changes?.some(group => group.opposite));
  const visible = onlyOpposite && opposite.length ? opposite : intervals;
  const current = visible.find(row => row.end.date === selected) ?? visible[0];
  if (!current) return null;
  const { start, end, changes } = current;
  function download() {
    const records = intervals.flatMap(({ start, end, changes }) => {
      const common = [series.name, series.contractCode, start.date, end.date, start.openInterest, end.openInterest];
      return changes ? changes.map(row => [...common, row.name, row.before, row.after, row.change,
        row.startPct, row.endPct, row.countPp, row.interestPp, row.changePp,
        row.sides?.long ?? null, row.sides?.short ?? null, row.sides?.description ?? null]) :
        [[...common, '不可比', ...Array(11).fill(null)]];
    });
    downloadCsv('cftc-' + series.contractCode + '-' + intervals[0].end.date, [
      '品种', '合约代码', '期初日期', '期末日期', '期初未平仓量(张)', '期末未平仓量(张)', '机构类别',
      '期初净仓(张)', '期末净仓(张)', '净仓变化(张)', '期初占比(%)', '期末占比(%)',
      '净仓张数影响(百分点)', '未平仓量影响(百分点)', '占比变化(百分点)',
      '多头变化(张)', '空头变化(张)', '多空变动',
    ], records, [0, 1, 2, 3, 6, 17]);
  }
  return <details className="research-details">
    <summary>拆解净仓占比变化 · {series.name}</summary>
    <div className="research-actions claude-topics" role="group" aria-label="筛选净仓变化">
      <button type="button" className="secondary-button" aria-pressed={!onlyOpposite}
        onClick={() => { filter(false); choose(''); }}>全部区间 {intervals.length}</button>
      <button type="button" className="secondary-button" aria-pressed={onlyOpposite} disabled={!opposite.length}
        onClick={() => { filter(true); choose(''); }}>张数与占比反向 {opposite.length}</button>
    </div>
    <p className="research-muted">任一类机构净仓张数与占比方向相反时，计入一个区间。不可比区间不计入反向统计。</p>
    <div className="research-actions">
      <label className="research-field">持仓报告区间
        <select value={end.date} onChange={e => choose(e.currentTarget.value)}>
          {visible.map(row => <option key={row.end.date} value={row.end.date}>
            {row.start.date} 至 {row.end.date}{!row.changes && ' · 不可比'}
          </option>)}
        </select>
      </label>
      <button type="button" className="button-quiet" onClick={download}>导出全部区间 CSV</button>
    </div>
    {changes ? <>
      <p className="research-note">未平仓量 {total.format(start.openInterest)} → {total.format(end.openInterest)} 张
        （{count.format(end.openInterest - start.openInterest)} 张）</p>
      {changes.every(row => row.sides) ? <>
        <DataTable caption={series.name + '多空持仓变化'} stickyFirst numericColumns={[1, 2, 3]}
          labels={['机构', '多头变化（张）', '空头变化（张）', '净仓变化（张）', '多空变动']}>
          {changes.map(row => row.sides && <tr key={row.name}>
            <th scope="row">{row.name}</th>
            <td className="table-number">{count.format(row.sides.long)}</td>
            <td className="table-number">{count.format(row.sides.short)}</td>
            <td className="table-number">{count.format(row.change)}</td>
            <td>{row.sides.description}</td>
          </tr>)}
        </DataTable>
        <p className="research-muted">净仓变化等于多头变化减去空头变化。两边同时增减时，变动会相互抵消。这里只比较报告中的多头与空头两列。</p>
      </> : <p className="research-muted">本区间缺少可核对的多空明细，仅显示净仓分解。</p>}
      <DataTable caption={series.name + '净仓占比变化分解'} stickyFirst numericColumns={[1, 2, 3, 4, 5, 6]}
        labels={['机构', '净仓变化（张）', '期初占比', '期末占比', '净仓张数影响', '未平仓量影响', '占比变化']}>
        {changes.map(row => <tr key={row.name}>
          <th scope="row">{row.name}</th>
          <td className="table-number">{count.format(row.change)}</td>
          <td className="table-number">{row.startPct.toFixed(4)}%</td>
          <td className="table-number">{row.endPct.toFixed(4)}%</td>
          <td className="table-number">{pp.format(row.countPp)}</td>
          <td className="table-number">{pp.format(row.interestPp)}</td>
          <td className="table-number">{pp.format(row.changePp)}</td>
        </tr>)}
      </DataTable>
      {changes.filter(row => row.opposite).map(row => <p className="research-note" key={row.name}>
        {row.name}净仓张数与占比方向相反。未平仓量变化对占比的影响为 {pp.format(row.interestPp)} 个百分点，
        超过了净仓张数变化的影响（{pp.format(row.countPp)} 个百分点）。
      </p>)}
      <p className="research-muted">末三列单位为百分点。先改变净仓张数再改变未平仓量，和按相反顺序计算，
        对两种结果取平均。两项影响之和为净仓占比变化，显示值有舍入。净仓为负时，分母上升会使占比更接近零。</p>
    </> : <p className="research-note">报告日期不连续或持仓数据无法核对，暂停该区间拆解。</p>}
    <p className="research-muted">按各期报告日计算，间隔天数可能不同。净仓变化不能还原现金流或交易动机。切换与导出不改变模型输入。</p>
  </details>;
}
