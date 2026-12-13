import { Link, useLoaderData, useNavigation, useRevalidator, useSearchParams } from 'react-router';
import { FixtureBadge, UtcTime } from '../shared/display';
import { PageHeading } from '../shared/page-heading';
import { StatePanel } from '../shared/states';
import { Notice } from '../shared/surfaces';
import { windows } from './quality/api';
import type { loadQuality } from './quality/api';
import type { ProviderQuality, QualityDetail } from './quality/contract';
import { reportPath } from './researchActions';
import { DataTable, Panel, ratio, sourceLabel } from './ui';
import './quality/styles.css';

const providerLabel: Record<string, string> = {
  ...sourceLabel, gdelt_cloud: 'GDELT Cloud', fred: 'FRED / ALFRED', sec: 'SEC EDGAR', rss: 'RSS 订阅',
  calendar: '日历订阅', skewtape: 'Skewtape', unknown: '来源未确认', demo: '内置行情与新闻',
};
const scopes = { snapshot: '标的快照', news: '相关新闻', feed: '订阅与发布', prediction: '预测市场', derivative: '衍生品', archive: '旧归档' };
const reasons = {
  timeout: '请求超时', io_error: '读取失败', invalid_value: '数据校验失败', upstream_unavailable: '上游暂不可用',
  configuration: '来源配置缺失或无效', unknown: '未记录具体原因',
};
const statusLabel = { fresh: '可用', stale: '已过期', empty: '空结果', unavailable: '不可用' };
const groups = { live: '实际来源', unknown: '未识别来源', demo: '离线样例' } as const;

function duration(value: number | null) {
  if (value === null) return '未计时';
  if (value < 0.01) return '< 0.01 ms';
  return `${value.toLocaleString('zh-CN', { maximumFractionDigits: 2 })} ms`;
}

function Outcome({ item }: { item: QualityDetail }) {
  return <>
    <span className="research-tag" data-state={item.status}>{statusLabel[item.status]}</span>
    {item.reason && <span className="research-muted"> · {reasons[item.reason]}</span>}
  </>;
}

function ProviderDetails({ row, open }: { row: ProviderQuality; open: boolean }) {
  const name = providerLabel[row.source] ?? '其他来源';
  return <details className="quality-source" open={open}>
    <summary>
      <div className="quality-source-name">
        <strong>{name}</strong>
        <span className="research-muted">{row.fresh} / {row.total} 项可用</span>
      </div>
      <div className="quality-metric">
        <span>成功率</span><strong>{ratio(row.successRate)}</strong>
        <div className="quality-bar" aria-hidden="true">
          <span data-state="fresh" style={{ width: `${row.successRate * 100}%` }} />
          <span data-state="stale" style={{ width: `${row.stale / row.total * 100}%` }} />
          <span data-state="empty" style={{ width: `${row.empty / row.total * 100}%` }} />
          <span data-state="unavailable" style={{ width: `${row.unavailable / row.total * 100}%` }} />
        </div>
      </div>
      <div className="quality-metric"><span>空结果 / 不可用 / 过期</span>
        <strong>{row.empty} / {row.unavailable} / {row.stale}</strong></div>
      <div className="quality-metric"><span>平均耗时 / P95</span>
        <strong>{row.timedCount ? `${duration(row.meanMs)} / ${duration(row.p95Ms)}` : '未计时'}</strong>
        {row.timedCount > 0 && <small>{row.timedCount} 次计时</small>}</div>
      <div className="quality-metric quality-last-failure"><span>最近失败</span>
        {row.lastFailure ? <><strong>{reasons[row.lastFailure.reason ?? 'unknown']}</strong><UtcTime value={row.lastFailure.createdAt} /></>
          : <strong>窗口内无失败记录</strong>}</div>
    </summary>
    <div className="quality-detail">
      <div className="research-meta">
        <span>最近 {row.recent.length} 项观测</span>
        {row.lastFailure && <Link className="text-link" to={reportPath(row.lastFailure.reportId)}>查看最近失败报告</Link>}
      </div>
      <DataTable caption={`${name}最近观测`} labels={['报告时间', '采集项', '状态与原因', '采集耗时', '归档']} numericColumns={[3]}>
        {row.recent.map((item, index) => <tr key={`${item.reportId}-${index}`}>
          <th scope="row"><UtcTime value={item.createdAt} /></th>
          <td>{scopes[item.scope]}{item.target && ` · ${item.target}`}</td>
          <td><Outcome item={item} /></td>
          <td className="table-number">{duration(item.elapsedMs)}</td>
          <td><Link className="text-link" to={reportPath(item.reportId)}>查看报告</Link></td>
        </tr>)}
      </DataTable>
    </div>
  </details>;
}

export function QualityPage() {
  const report = useLoaderData<typeof loadQuality>();
  const [query, setQuery] = useSearchParams();
  const navigation = useNavigation();
  const revalidator = useRevalidator();
  const loading = navigation.state !== 'idle' || revalidator.state !== 'idle';
  function selectWindow(days: number) {
    const next = new URLSearchParams(query);
    next.set('days', String(days));
    setQuery(next, { preventScrollReset: true });
  }
  return <>
    <PageHeading title="数据质量" description="核对已归档报告中的来源可用性、缺失数据和采集耗时。">
      <button className="research-primary" type="button" aria-busy={loading} disabled={loading} onClick={() => void revalidator.revalidate()}>
        {loading ? '正在读取…' : '刷新统计'}
      </button>
      <Link className="research-ghost-link" to="/sources">管理数据源</Link>
    </PageHeading>
    <div className="research-stack quality-page">
      <div className="quality-toolbar">
        <div className="segmented-control" role="group" aria-label="统计窗口">
          {windows.map((days) => <button className="segmented-option" type="button" key={days} aria-pressed={report.days === days}
            onClick={() => selectWindow(days)}>{days === 1 ? '24 小时' : `${days} 天`}</button>)}
        </div>
        <div className="research-meta" role="status"><span>{report.reportCount} 份报告</span>
          <span><UtcTime value={report.startAt} /> 至 <UtcTime value={report.endAt} /></span></div>
      </div>
      {report.legacyCount > 0 && <Notice>窗口中有 {report.legacyCount} 份旧报告，未记录采集耗时。旧报告的失败原因以归档信息为限。</Notice>}
      {!report.providers.length && <StatePanel title="当前窗口暂无来源观测" layout="panel"
        description="可选更长的时间窗口，或在市场总览生成研究报告。"
        actions={<Link className="secondary-button" to="/">前往市场总览</Link>} />}
      {(Object.keys(groups) as ProviderQuality['mode'][]).map((mode) => {
        const rows = report.providers.filter((provider) => provider.mode === mode);
        if (!rows.length) return null;
        return <Panel key={mode} title={groups[mode]} action={mode === 'demo' ? <FixtureBadge /> :
          <span className="research-muted">{rows.length} 组来源</span>}>
          {rows.map((row) => <ProviderDetails key={`${row.source}-${report.days}`} row={row} open={rows.length === 1} />)}
        </Panel>;
      })}
      <details className="research-details"><summary>统计口径与覆盖范围</summary>
        <p className="research-muted">每份报告按行情、新闻、订阅和预测市场等采集项分别计数。成功率为可用项数除以全部观测项数。空结果可能表示当天没有新增内容，过期表示数据时效不足。本窗口排除了 {report.excludedCount} 项没有采集时间的空结果。</p>
        <p className="research-muted">耗时来自本机计时，包含缓存读取、数据源切换和数据处理。标的快照包含行情和新闻，只在行情来源下计时一次。预测市场按详情采集计时。P95 为 95% 的计时样本不超过的耗时。</p>
        <p className="research-muted">仅统计已生成报告中的观测，未包含未生成报告的任务、实时推送或供应商逐次请求。来源显示最终结果所属供应商。缺少可靠归属的观测单列，旧报告无独立计时。</p>
      </details>
    </div>
  </>;
}
