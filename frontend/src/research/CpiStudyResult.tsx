import { useState } from 'react';
import { Link } from 'react-router';
import { safeSourceUrl, UtcTime } from '../shared/display';
import { Notice } from '../shared/surfaces';
import type { CpiHorizon, CpiStudy } from './contract';
import { DataTable, ratio, signed, sourceLabel } from './ui';

const horizonLabel = { 0: '公告日', 1: '公告后第 1 日', 5: '公告后第 5 日' };

export function CpiStudyResult({ study }: { study: CpiStudy }) {
  const [horizon, setHorizon] = useState<CpiHorizon>(0);
  const unavailable = study.sources.filter((source) => source.status === 'unavailable');
  const count = study.samples.length;
  return <section className="research-subsection personal-result" aria-label="CPI 公告事件研究结果">
    <div className="research-row-title"><h3>SOXX 相对 QQQ</h3></div>
    {unavailable.length > 0 && <Notice tone="error" announce="assertive">
      {unavailable.map(({ source }) => sourceLabel[source] ?? source).join('、')} 取数失败。请重试或<Link className="text-link" to="/sources">查看数据源</Link>。
    </Notice>}
    {count > 0 ? <>
      <p className="research-muted">收益以公告前一交易日的复权收盘为基准，按交易日计算。表中汇总收益中位数和 SOXX 跑赢 QQQ 的比例。</p>
      <DataTable caption="CPI 公告窗口汇总" labels={['截至收盘', 'SOXX', 'QQQ', '收益差', '跑赢 QQQ']} numericColumns={[1, 2, 3, 4]}>
        {study.summaries.map((summary) => <tr key={summary.horizon}>
          <th scope="row">{horizonLabel[summary.horizon]}</th><td className="table-number">{ratio(summary.medianSoxxReturnRatio)}</td>
          <td className="table-number">{ratio(summary.medianQqqReturnRatio)}</td>
          <td className="research-delta table-number" data-direction={summary.medianExcessReturnRatio > 0 ? 'up' : summary.medianExcessReturnRatio < 0 ? 'down' : undefined}>{signed(summary.medianExcessReturnRatio * 100, 'pp')}</td>
          <td className="table-number">{summary.wins}/{count}（{ratio(summary.wins / count)}）</td>
        </tr>)}
      </DataTable>
      <details className="research-details"><summary>逐期收益（{count} 期）</summary>
        <label className="research-field research-filter-select"><span>查看期限</span><select value={horizon} onChange={(event) => setHorizon(Number(event.target.value) as CpiHorizon)}>
          {study.summaries.map(({ horizon }) => <option key={horizon} value={horizon}>{horizonLabel[horizon]}</option>)}
        </select></label>
        <DataTable caption="CPI 公告逐期收益" labels={['参考月与公告', 'BLS 公布时间', '基准交易日', '目标交易日', 'SOXX', 'QQQ', '收益差']}
          numericColumns={[4, 5, 6]}>
          {study.samples.map((sample) => {
            const result = sample.returns.find((item) => item.horizon === horizon);
            return <tr key={sample.referenceMonth}>
              <th scope="row"><a className="text-link" href={safeSourceUrl(sample.url) ?? undefined} target="_blank" rel="noreferrer">{sample.referenceMonth}</a></th>
              <td><UtcTime value={sample.releasedAt} /></td><td>{sample.sessionDates[0]}</td><td>{sample.sessionDates[horizon + 1]}</td>
              <td className="table-number">{ratio(result?.soxxReturnRatio)}</td><td className="table-number">{ratio(result?.qqqReturnRatio)}</td>
              <td className="table-number">{signed(result ? result.excessReturnRatio * 100 : null, 'pp')}</td>
            </tr>;
          })}
        </DataTable>
      </details>
    </> : <p className="research-muted">暂无完整回放样本。</p>}
    {(study.excludedReleases.length > 0 || (unavailable.length === 0 && study.missingQuoteMonths.length > 0)) && <div className="research-subsection">
      <h3>样本完整性</h3>
      {unavailable.length === 0 && study.missingQuoteMonths.length > 0 && <details className="research-details">
        <summary>{study.missingQuoteMonths.length} 期缺少完整复权日线窗口</summary>
        <p className="research-note">受影响的参考月为 {study.missingQuoteMonths.join('、')}。</p>
      </details>}
      {study.excludedReleases.length > 0 && <ul className="research-list" aria-label="BLS 公告缺期">
        {study.excludedReleases.map((release) => <li className="research-note" key={release.referenceMonth}>
          {release.referenceMonth} 缺期。{release.reason} <a className="text-link" href={safeSourceUrl(release.url) ?? undefined} target="_blank" rel="noreferrer">BLS 说明</a>
        </li>)}
      </ul>}
    </div>}
  </section>;
}
