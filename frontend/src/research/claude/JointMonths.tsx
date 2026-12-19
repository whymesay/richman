import { useEffect, useRef, useState } from 'react';
import { useLocation } from 'react-router';
import { DataTable } from '../ui';
import { jointMonths } from './cpiChange';
import type { MonthlyLevel } from './contract';

const signed = new Intl.NumberFormat('zh-CN', { signDisplay: 'exceptZero', maximumFractionDigits: 4 });
const month = (row: MonthlyLevel) => row.month.slice(0, 7);
const inequality = (up: boolean) => up ? '高于' : '低于';

export function JointMonths({ rows }: { rows: MonthlyLevel[] }) {
  const [prices, setPrices] = useState(false);
  const [rates, setRates] = useState(true);
  const { hash } = useLocation();
  const ref = useRef<HTMLDetailsElement>(null);
  useEffect(() => {
    if (hash === '#joint-months' && ref.current) {
      ref.current.open = true;
      ref.current.scrollIntoView({ block: 'center' });
    }
  }, [hash]);
  const data = jointMonths(rows, prices, rates);
  if (!data) return null;
  const { next, windows, skipped } = data;
  const matches = windows.filter(w => w.prices && w.rates);
  return <details id="joint-months" ref={ref} className="research-details">
    <summary>核查 CPI 与失业率方向 · 环比和近三个月</summary>
    <p className="research-muted">同时对比前一个月与三个月前。持平不计，不要求中间每个月同向。只读取本机最新季调序列。</p>
    <div className="research-actions">
      <label className="research-field">CPI 方向
        <select value={prices ? 'up' : 'down'} onChange={e => setPrices(e.currentTarget.value === 'up')}>
          <option value="down">两段均下降</option><option value="up">两段均上升</option>
        </select>
      </label>
      <label className="research-field">失业率方向
        <select value={rates ? 'up' : 'down'} onChange={e => setRates(e.currentTarget.value === 'up')}>
          <option value="up">两段均上升</option><option value="down">两段均下降</option>
        </select>
      </label>
    </div>
    <div aria-live="polite">
      {next ? <>
        <p className="research-note">{next.month} 要同时满足所选方向，CPI 指数须{inequality(prices)} <strong>{next.cpi}</strong>，
          失业率须{inequality(rates)} <strong>{next.unemployment}%</strong>。</p>
        <p className="research-muted">环比对照 {month(next.prior)} · {next.prior.cpi} 和 {next.prior.unemployment}%。
          三个月对照 {month(next.base)} · {next.base.cpi} 和 {next.base.unemployment}%。条件假设基期不修订，不代表预测。</p>
      </> : <p className="research-note">最近三个月缺少成对数据，暂停计算下月条件。</p>}
      <p>完整窗口 {windows.length} 个，同时满足 {matches.length} 个。{matches.length > 0 && '最近一次为 ' + month(matches[0].end) + '。'}
        {skipped > 0 && '另跳过缺值窗口 ' + skipped + ' 个。'}</p>
    </div>
    {windows.length > 0 && <details className="research-details">
      <summary>核对每个完整窗口</summary>
      <p className="research-muted">窗口有重叠。按修订后数据回看，次数不能当作未来概率。失业率变化单位为百分点。</p>
      <DataTable caption="通胀就业双窗口方向核查" stickyFirst numericColumns={[1, 2, 3, 4]}
        labels={['末月', 'CPI 环比', 'CPI 三个月', '失业率环比', '失业率三个月', '符合条件']}>
        {windows.map(w => <tr key={w.end.month}>
          <th scope="row">{month(w.end)}</th>
          {[w.prior, w.base].map(p => <td key={p.month} className="table-number">{signed.format((w.end.cpi / p.cpi - 1) * 100)}%</td>)}
          {[w.prior, w.base].map(p => <td key={'u' + p.month} className="table-number">{signed.format(w.end.unemployment - p.unemployment)}</td>)}
          <td>{w.prices ? w.rates ? '两项' : '仅 CPI' : w.rates ? '仅失业率' : '均不符合'}</td>
        </tr>)}
      </DataTable>
    </details>}
  </details>;
}
