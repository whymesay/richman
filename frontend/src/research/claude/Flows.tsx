import { useState } from 'react';
import { downloadCsv } from '../downloadCsv';
import { DataTable, Panel, formatNumber } from '../ui';
import { FlowWindows } from './FlowWindows';
import type { TicMonth } from './contract';

const amount = (millions: number) => (millions > 0 ? '+' : '') + formatNumber(millions / 100);

export function Flows({ history }: { history: TicMonth[] }) {
  const [selection, choose] = useState(0);
  const [segmentCode, selectSegment] = useState('');
  const latest = history[0];
  if (!latest) return null;
  const segments = latest.segments ?? [];
  const selected = segments.find(s => s.code === segmentCode);
  const label = selected?.name ?? '境外合计';
  const categories = selected?.categories ?? latest.categories;
  const monthly = history.map(row => selected ? row.segments?.find(s => s.code === selected.code)?.categories : row.categories);
  const series = history.map((row, i) => {
    const value = monthly[i]?.[selection];
    const prior = monthly[i + 1]?.[selection];
    const delta = value && prior ? value.holdings - prior.holdings : null;
    const other = value && delta !== null ? delta - value.netPurchases - value.valuationChange : null;
    return { month: row.month.slice(0, 7), value, delta, other };
  });
  const peak = Math.max(1, ...series.map(row => Math.abs(row.value?.netPurchases ?? 0)));
  const category = categories[selection].name;
  function download() {
    downloadCsv('tic-' + (selected?.code ?? '99996') + '-' + selection,
      ['统计范围', '证券类型', '月份', '期末持仓(百万美元)', '余额变化(百万美元)', '净买入(百万美元)',
        '估值变化(百万美元)', '其他差额(百万美元)'],
      series.map(({ month, value, delta, other }) => [label, category, month, value?.holdings ?? null, delta,
        value?.netPurchases ?? null, value?.valuationChange ?? null, other]), [0, 1, 2]);
  }
  return <Panel title="境外投资者净买入" action={<span className="research-tag">亿美元 · {latest.month.slice(0, 7)}</span>}>
    {segments.length > 0 && <label className="research-field flow-category">统计范围
      <select value={selected?.code ?? ''} onChange={event => selectSegment(event.currentTarget.value)}>
        <option value="">境外合计</option>
        {segments.map(s => <option value={s.code} key={s.code}>{s.name}</option>)}
      </select>
    </label>}
    {selected && <p className="research-note">{label} · 按财政部统计口径。地区可能反映托管地，无法据此确认最终投资者。
      官方机构与地区存在重叠。切换范围仅影响本地图表，模型证据仍用境外合计。</p>}
    <DataTable caption={label + '美国长期证券境外买卖，单位为亿美元'} labels={['资产', '当月净买入', '三个月累计', '当月估值变化']}
      numericColumns={[1, 2, 3]} stickyFirst>
      {categories.map((item, i) => {
        const [a, b, c] = monthly.slice(0, 3).map(row => row?.[i]);
        return <tr key={item.name}>
          <th scope="row">{item.name}</th>
          <td className="table-number">{amount(item.netPurchases)}</td>
          <td className="table-number">{a && b && c ? amount(a.netPurchases + b.netPurchases + c.netPurchases) : '—'}</td>
          <td className="table-number">{amount(item.valuationChange)}</td>
        </tr>;
      })}
    </DataTable>
    <p className="research-muted">合计已包含以下四类证券。交易额与估值变动分开统计，持仓余额还可能受到其他调整影响。</p>
    <label className="research-field flow-category">月度净买入
      <select value={selection} onChange={event => choose(Number(event.currentTarget.value))}>
        {categories.map(({ name }, i) => <option value={i} key={name}>{name}</option>)}
      </select>
    </label>
    <ol className="tic-bars" aria-label={label + ' · ' + category + '近月净买入，亿美元'}>
      {series.map(({ month, value }) => <li key={month}>
        <time dateTime={month}>{month}</time>
        <span aria-hidden="true">{value && <i data-sold={value.netPurchases < 0}
          style={{ width: Math.abs(value.netPurchases) / peak * 50 + '%' }} />}</span>
        <strong>{value ? amount(value.netPurchases) : '—'}</strong>
      </li>)}
    </ol>
    <p className="research-muted">向右为净买入，向左为净卖出。空缺月份不补零，原始单位为百万美元。</p>
    <FlowWindows history={history} category={category} scope={label} code={selected?.code ?? ''} />
    <details className="research-details">
      <summary>核对持仓余额变化 · {label} · {category}</summary>
      <DataTable caption="持仓余额与交易、估值核对，单位为亿美元" stickyFirst numericColumns={[1, 2, 3, 4, 5]}
        labels={['月份', '期末余额', '余额变化', '净买入', '估值变化', '其他差额']}>
        {series.map(({ month, value, delta, other }) => <tr key={month}>
          <th scope="row">{month}</th>
          <td className="table-number">{value ? formatNumber(value.holdings / 100) : '—'}</td>
          <td className="table-number">{delta !== null ? amount(delta) : '—'}</td>
          <td className="table-number">{value ? amount(value.netPurchases) : '—'}</td>
          <td className="table-number">{value ? amount(value.valuationChange) : '—'}</td>
          <td className="table-number">{other !== null ? amount(other) : '—'}</td>
        </tr>)}
      </DataTable>
      <p className="research-muted">其他差额为余额变化减净买入和估值变化，可能包含托管地调整和统计范围变化。缺少上月余额时不算差额。</p>
      <button type="button" className="button-quiet" onClick={download}>导出月度明细 CSV</button>
    </details>
  </Panel>;
}
