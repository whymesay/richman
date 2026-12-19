import { Fragment } from 'react';
import { downloadCsv } from '../downloadCsv';
import { DataTable, Panel } from '../ui';
import type { Packet, PublicFact } from './contract';

const number = new Intl.NumberFormat('zh-CN', { signDisplay: 'exceptZero', maximumFractionDigits: 6 });
const measures = ['名义收益率', '实际收益率', '通胀补偿代理'];
const width = 12;

function direction(first: number, later: number) {
  if (!first) return later ? '仅随后变动' : '均持平';
  if (!later) return '随后持平';
  if (Math.sign(first) === Math.sign(later)) return '同向延续';
  if (Math.abs(first) === Math.abs(later)) return '完全抵消';
  return Math.abs(first) > Math.abs(later) ? '部分抵消' : '反向超过';
}

function lines(facts: PublicFact[]) {
  return facts.flatMap((fact, index) => {
    if (index % width || index + width > facts.length) return [];
    const event = facts[index + 2].date;
    const through = facts[index + 4].date;
    return measures.map((label, i) => {
      const first = facts[index + 6 + i].value;
      const later = facts[index + 9 + i].value;
      return { event, label, before: fact.date, through, first, later,
        total: Math.round((first + later) * 1e6) / 1e6, note: direction(first, later),
        firstRef: 'E' + (index + 7 + i), laterRef: 'E' + (index + 10 + i) };
    });
  });
}

export function PolicyPath({ packet }: { packet: Packet }) {
  if (packet.focus !== 'policyPath' || !packet.facts.length || packet.facts.length % width) return null;
  const rows = lines(packet.facts);
  function save() {
    downloadCsv('fomc-ten-year-' + rows[0].event,
      ['声明日', '指标', '基准日', '第五次观测', '当日 bp', '随后五次 bp', '合计 bp', '方向', '当日引用', '随后引用'],
      rows.map(r => [r.event, r.label, r.before, r.through, r.first, r.later, r.total, r.note, r.firstRef, r.laterRef]),
      [0, 1, 2, 3, 7, 8, 9]);
  }
  return <Panel title="十年期美债 · 声明当日与随后五次观测"
    action={<button type="button" className="button-quiet" onClick={save}>导出窗口 CSV</button>}>
    <p className="research-muted">单位为基点。名义变化等于实际利率变化加通胀补偿变化。点击数值可核对两段各自的证据。</p>
    <div className="policy-windows">
      <DataTable caption="议息前后十年期收益率的两段变化" numericColumns={[1, 2, 3]}
        labels={['指标', '当日', '随后', '合计', '方向']}>
        {rows.map((row, i) => <Fragment key={row.firstRef}>
          {i % 3 === 0 && <tr className="policy-period">
            <th colSpan={5} id={'event-' + row.event}>
              <span>声明日 {row.event}</span>
              <small>{row.before} 至 {row.through}</small>
            </th>
          </tr>}
          <tr>
            <th scope="row" headers={'event-' + row.event}>{row.label}</th>
            <td className="table-number"><a className="text-link" href={'#fact-' + row.firstRef}
              title={row.firstRef}>{number.format(row.first)}</a></td>
            <td className="table-number"><a className="text-link" href={'#fact-' + row.laterRef}
              title={row.laterRef}>{number.format(row.later)}</a></td>
            <td className="table-number">{number.format(row.total)}</td>
            <td>{row.note}</td>
          </tr>
        </Fragment>)}
      </DataTable>
    </div>
    <p className="research-muted">当日从前一次观测至声明日，随后从声明日至第五次观测，不重复计入当日。
      通胀补偿按同期名义与实际平价收益率之差估算，还包含风险与流动性溢价。
      <a className="text-link" target="_blank" rel="noreferrer" href="https://www.federalreserve.gov/monetarypolicy/fomccalendars.htm">美联储议息日历 ↗</a>
    </p>
  </Panel>;
}
