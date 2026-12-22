import { useMemo } from 'react';
import { Link, useLoaderData, useSearchParams } from 'react-router';
import { BrandIcon } from '../shared/brand-icon';
import { PageHeading } from '../shared/page-heading';
import { StatePanel } from '../shared/states';
import { Notice } from '../shared/surfaces';
import { chartParam } from '../stocks/contract';
import type { loadScreener } from './api';
import { compareCloses, comparisonIds, comparisonLimit, comparisonPath, comparisonProblem, periods } from './comparison';
import { useArchivedCharts } from './useArchivedCharts';
import { DailyComparison } from './DailyComparison';
import { SessionComparison } from './SessionComparison';
import { correlationPath, reportPath } from './researchActions';

export function ComparisonPage() {
  const { data: { rows, reportId, reportCreatedAt }, mode } = useLoaderData<typeof loadScreener>();
  const [query, setQuery] = useSearchParams();
  const selection = query.get('compare');
  const ids = useMemo(() => comparisonIds(selection), [selection]);
  const selected = useMemo(() => {
    const catalog = new Map(rows.map(row => [row.instrumentId, row]));
    return ids.flatMap(id => catalog.get(id) ?? []);
  }, [rows, ids]);
  const period = periods.find((value) => String(value) === query.get('range')) ?? 20;
  const invalid = ids.length !== selected.length || ids.length < 2 || ids.length > comparisonLimit;
  const problem = invalid || !reportId ? '请选择同一份报告中的 2–4 个标的' : comparisonProblem(selected);
  const chart = !query.has('reportId') && chartParam(query);
  const longRange = !problem && !chart && period > 60;
  const archive = useArchivedCharts(reportId, selected, longRange);
  const full = archive.charts;
  const history = longRange && full ? selected.map((row, i) => ({ ...row, closeHistory: full[i].bars })) : selected;
  const comparison = problem ? null : compareCloses(history, period);
  if (chart) return <SessionComparison rows={invalid ? [] : selected} initial={mode} chart={chart}
    archive={comparison && reportId ? comparisonPath(reportId, ids, query) : undefined} />;

  function switchPeriod(value: number) {
    if (value === period) return;
    const next = new URLSearchParams(query);
    next.set('range', String(value));
    setQuery(next, { preventScrollReset: true, replace: true });
  }

  return <>
    <PageHeading title="走势对比" description="按共同日期对齐，比较各标的相对期初收盘的涨跌幅。">
      <Link className="research-ghost-link" to={`/screener?${query}`}>调整标的</Link>
      {reportId && <Link className="research-ghost-link" to={reportPath(reportId)}>查看原报告</Link>}
      {comparison && selected.length === 2 && <Link className="research-primary" to={correlationPath(ids[0], ids[1])}>
        <BrandIcon name="workspace" />研究相关性
      </Link>}
    </PageHeading>
    {!comparison || !reportId ?
      <StatePanel title={problem ?? '没有足够的共同日期'} description="点击「调整标的」重新选择。所选标的至少需要两个共同的收盘日期。" /> :
      <DailyComparison comparison={comparison} period={period} periods={periods} switchPeriod={switchPeriod}
        reportId={reportId} reportCreatedAt={reportCreatedAt}
        notice={archive.pending ? <p role="status" className="comparison-hint">正在核对完整日线，暂时显示已加载的共同日期。</p>
          : archive.failed ? <Notice tone="warning" announce="polite">
            未能核对完整日线，保留已加载的 {comparison.available} 期。
            <button className="text-link" type="button" onClick={archive.retry}>重试完整日线</button>
          </Notice> : undefined} />}
  </>;
}
