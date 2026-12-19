import { useState } from 'react';
import { downloadCsv } from '../downloadCsv';
import { DataTable, Panel } from '../ui';
import type { EtfQuarter, Packet } from './contract';

const names = {
  issued: 'ETF 份额净发行', equities: '公司股票净取得', bonds: '债务证券净取得',
  treasuries: '其中美国国债净取得', municipals: '其中市政债净取得', corporates: '其中公司债和外国债净取得',
  moneyFunds: '货币市场基金净取得', other: '其他资产净取得',
};
const keys = Object.keys(names) as (keyof typeof names)[];
const level = new Intl.NumberFormat('zh-CN', { minimumFractionDigits: 1, maximumFractionDigits: 1 });
const change = new Intl.NumberFormat('zh-CN', { minimumFractionDigits: 1, maximumFractionDigits: 1, signDisplay: 'exceptZero' });
const quarter = (stamp: string) => stamp.slice(0, 4) + ' Q' + Number(stamp.slice(5, 7)) / 3;

export function EtfFlows({ packet, history }: { packet: Packet; history: EtfQuarter[] | null }) {
  const [selected, select] = useState<keyof typeof names>('issued');
  const [year, compareYear] = useState(false);
  if (packet.focus !== 'etf' || !packet.facts.length) return null;
  const dates = [...new Set(packet.facts.map(f => f.date))].sort().reverse();
  const [latest, prior, annual] = dates;
  const base = year ? annual : prior;
  if (dates.length !== 3) return null;
  const scale = Math.max(.1, ...(history ?? []).map(r => Math.abs(r[selected])));
  function lookup(day: string, key: keyof typeof names) {
    const i = packet.facts.findIndex(f => f.label === names[key] && f.date === day);
    const fact = packet.facts[i];
    return fact ? { value: fact.value, display: <a className="text-link" href={'#fact-E' + (i + 1)}
      aria-label={quarter(day) + ' · ' + names[key] + ' · 证据 E' + (i + 1)}>{level.format(fact.value)}</a> } : null;
  }
  function download() {
    if (!history) return;
    downloadCsv('fed-etf-' + latest, ['季末', '表格更新日', '单位', ...keys.map(k => names[k]), '来源'],
      history.map(row => [row.end, packet.facts[0].filed, '十亿美元 · 季调年率',
        ...keys.map(k => row[k]), packet.facts[0].url]), [0, 1]);
  }
  return <Panel title="ETF 净发行与资产流向" action={history && <button className="button-quiet" type="button"
    onClick={download}>导出季度数据 CSV</button>}>
    <p className="research-note">十亿美元 · 季调年率 · 美联储表格更新于 {packet.facts[0].filed}。
      净发行等于金融资产净取得总额。债务证券已包含三项明细。季调年率不代表当季实际现金额。</p>
    {history && <>
      <label className="research-field flow-category">季度走势
        <select value={selected} onChange={event => select(event.currentTarget.value as keyof typeof names)}>
          {keys.map(k => <option key={k} value={k}>{names[k]}</option>)}
        </select>
      </label>
      <ol className="tic-bars" aria-label={names[selected] + ' · 季调年率'}>
        {history.map(row => <li key={row.end}>
          <time dateTime={row.end}>{quarter(row.end)}</time>
          <span aria-hidden="true"><i style={{ width: Math.abs(row[selected]) * 50 / scale + '%' }} data-sold={row[selected] < 0} /></span>
          <strong>{level.format(row[selected])}</strong>
        </li>)}
      </ol>
    </>}
    <div className="research-actions etf-period">
      <button className="secondary-button" type="button" aria-pressed={!year} onClick={() => compareYear(false)}>与上季比较</button>
      <button className="secondary-button" type="button" aria-pressed={year} onClick={() => compareYear(true)}>与上年同期比较</button>
    </div>
    <DataTable caption="美国 ETF 净发行与资产净取得对照" stickyFirst
      labels={['科目', quarter(latest), quarter(base), year ? '同比增减' : '环比增减']} numericColumns={[1, 2, 3]}>
      {keys.map(k => {
        const a = lookup(latest, k);
        const b = lookup(base, k);
        const child = names[k].startsWith('其中');
        return <tr key={k}>
          <th scope="row">{child ? <small className="research-muted">{names[k].replace('其中', '↳ ')}</small> : names[k]}</th>
          <td className="table-number">{a?.display ?? '—'}</td><td className="table-number">{b?.display ?? '—'}</td>
          <td className="table-number">{a && b ? change.format(a.value - b.value) : '—'}</td>
        </tr>;
      })}
    </DataTable>
    <p className="research-muted">点金额核对公开证据。按 ETF 持有的资产分类，与基金的投资目标分类分开。
      净发行可能包含实物申赎，无法据此推断单只 ETF 的资金流或二级市场买卖。</p>
  </Panel>;
}
