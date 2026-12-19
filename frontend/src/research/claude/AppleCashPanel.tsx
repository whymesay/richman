import { safeSourceUrl } from '../../shared/display';
import { DataTable, Panel, formatNumber, signed } from '../ui';
import type { AppleCash, AppleCashDelta } from './contract';

const million = (value: number) => (value / 1e6).toLocaleString('zh-CN');
const conversion = (v: AppleCashDelta) => v.netIncome > 0 ? v.operatingCash / v.netIncome * 100 : null;
const pct = (v: number | null) => v == null ? '—' : formatNumber(v) + '%';

export function AppleCashPanel({ study }: { study: AppleCash }) {
  const { current, comparator, quarter, url, previousUrl } = study;
  const latest = safeSourceUrl(url);
  const previous = safeSourceUrl(previousUrl);
  const rate = conversion(current);
  const before = conversion(comparator);
  const rows = [
    ['经营现金流', 'operatingCashYtd', 'previousOperatingCashYtd', 'operatingCash'],
    ['购置固定资产支出', 'capexYtd', 'previousCapexYtd', 'capex'],
  ] as const;
  return <Panel title={'苹果第 ' + quarter + ' 财季现金流推算'} action={<span className="research-tag">仅本机 · 百万美元</span>}>
    <p className="research-note">单季经营现金流 {million(current.operatingCash)}，减去购置固定资产支出 {million(current.capex)}，
      得到自由现金流 <strong>{million(current.freeCash)}</strong>。上年同期为 {million(comparator.freeCash)}。</p>
    <DataTable caption="苹果相邻公告现金流差额" stickyFirst numericColumns={[2, 3, 4]}
      labels={['项目', '季末', '财年累计', '上季末累计', '本机推算单季']}>
      {rows.flatMap(([name, cumulative, base, delta]) => [current, comparator].map(item =>
        <tr key={name + item.end}>
          <th scope="row">{name}</th>
          <td><time dateTime={item.end}>{item.end}</time></td>
          <td className="table-number">{million(item[cumulative])}</td>
          <td className="table-number">{million(item[base])}</td>
          <td className="table-number">{million(item[delta])}</td>
        </tr>))}
    </DataTable>
    <p className="research-note">经营现金流与正净利润之比为 {pct(rate)}，上年同期为 {pct(before)}。
      {rate != null && before != null && <>同比变化 {signed(rate - before, 'pp')}。</>}</p>
    <details className="research-details">
      <summary>核对两份原始公告和推算条件</summary>
      <p>各年用财年累计金额减上一季末累计金额。两年营收、毛利、营业利润和净利润的差额均须与公告单季金额一致。
        区间为 {current.previousEnd} 至 {current.end} 及 {comparator.previousEnd} 至 {comparator.end}，起始日为上一季末。</p>
      <p className="research-meta">
        {latest && <a className="text-link" target="_blank" rel="noreferrer" href={latest}>本期公告 PDF ↗</a>}
        {previous && <a className="text-link" target="_blank" rel="noreferrer" href={previous}>上一季公告 PDF ↗</a>}
      </p>
    </details>
    <p className="research-muted">单季差额可能受累计口径调整影响。本表与前季公告不进入模型输入或研判留档。</p>
  </Panel>;
}
