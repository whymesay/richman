import { UtcTime } from '../../shared/display';
import { LoadProfile } from '../claude/LoadProfile';
import { DataTable } from '../ui';
import type { Sensitivity } from './contract';

const pct = new Intl.NumberFormat('zh-CN', { maximumFractionDigits: 2, signDisplay: 'exceptZero' }).format;

export function WeekSensitivity({ study }: { study: Sensitivity }) {
  const count = study.cases.length;
  if (count !== 4) return null;
  return <section className="week-sensitivity" aria-label="用电预警对历史周的敏感性">
    <h4>逐周排除后，{study.retained} / {count} 次仍满足原预警条件</h4>
    <p>{study.retained < count ? '预警受对照周选择影响。' : '分别移除任一周后，偏离方向与强度仍符合门槛。'}
      每次移除一周，重算三个时段的偏离幅度、波动门槛和逐小时一致性。样本相互重叠，不能当作概率。</p>
    {study.shape && <LoadProfile study={study.shape} />}
    <details>
      <summary>查看四次试算与门槛</summary>
      <p>原始数据入库于 <UtcTime value={study.fetchedAt} />。对照周按纽约当地时段配对，日期按 UTC 窗口截止日显示。各列为变化幅度和最低绝对偏离门槛。</p>
      <DataTable caption="排除单周后的偏离与门槛" labels={['排除周', '3 小时', '6 小时', '24 小时', '结果']} stickyFirst>
        {study.cases.map(c => <tr key={c.omittedThrough}>
          <th scope="row">{c.omittedThrough.slice(0, 10)}</th>
          {c.windows.map(w => <td key={w.hours}>
            {pct(w.changePct)}% / {w.thresholdPct.toFixed(2)}%
            <small style={{ display: 'block' }}>同向 {w.aligned} / {w.hours} 小时 · {w.direction === 'flat' ? '未达标' : '达标'}</small>
          </td>)}
          <td>{c.retained ? '保留' : '不保留'}</td>
        </tr>)}
      </DataTable>
    </details>
  </section>;
}
