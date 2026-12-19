import './cashBridge.css';
import { UtcTime } from '../../shared/display';
import { cashRows } from './cashLines';
import type { CashColumn } from './contract';

const decimal = new Intl.NumberFormat('zh-CN', { maximumFractionDigits: 2 });
const amount = (value: number) => decimal.format(value / 1e8);
const signed = (value: number) => (value > 0 ? '+' : '') + amount(value);

interface Props {
  current: CashColumn;
  prior?: CashColumn;
  checkedAt?: string;
  balanceChange?: number;
}

export function CashBridge({ current, prior, checkedAt, balanceChange }: Props) {
  const gap = current.operatingCash - current.income;
  const scenario = gap - current.noncurrent;
  const columns = prior ? [prior, current] : [current];
  return <div className="cash-bridge">
    <strong>经营现金流减净利润 {signed(gap)} 亿美元</strong>
    <p>{balanceChange != null && <>应收期末余额环比变动 {signed(balanceChange)} 亿美元，</>}
      现金流量表的应收调整为 {signed(current.receivables)} 亿美元。两者口径不同，无法单凭差额判断回款。</p>
    <p>其他非流动负债调整为 {signed(current.noncurrent)} 亿美元。假设只扣除这一项，
      经营现金流减净利润为 <b>{signed(scenario)} 亿美元</b>。这项测算不代表下季走势。</p>
    <details>
      <summary>核对九项调整{prior ? '与上年同期' : ''} · 亿美元</summary>
      <table>
        <caption>净利润加九项调整等于经营现金流</caption>
        <thead><tr><th scope="col">单季截至</th>{columns.map(c => <th key={c.end} scope="col">{c.end}</th>)}</tr></thead>
        <tbody>{cashRows.map(([key, label]) => <tr key={key}>
          <th scope="row">{label}</th>
          {columns.map(c => <td key={c.end}>{key === 'income' || key === 'operatingCash' ? amount(c[key]) : signed(c[key])}</td>)}
        </tr>)}</tbody>
        <tfoot><tr><th scope="row">调整合计</th>{columns.map(c => <td key={c.end}>{signed(c.operatingCash - c.income)}</td>)}</tr></tfoot>
      </table>
      {checkedAt && <small>现金流量表核验 <UtcTime value={checkedAt} /></small>}
    </details>
  </div>;
}
