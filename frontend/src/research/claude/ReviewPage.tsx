import { Link, useLoaderData, useRevalidator, useSearchParams } from 'react-router';
import { RefreshCw } from 'lucide-react';
import { UtcTime } from '../../shared/display';
import { PageHeading } from '../../shared/page-heading';
import { DataTable, Panel } from '../ui';
import { radarLink } from '../signals/api';
import { boardPath, historyPath, isCompany, path, reviewPath } from './api';
import type { loadReview } from './api';
import { amount, period } from './factFormat';
import type { Assessment, ResearchReview } from './contract';
import { ReviewPrint, reviewStatus as status, checkStatus as changes } from './ReviewPrint';
import { ReviewChecks } from './ReviewChecks';
import { topics } from './topics';
import './claude.css';

const keys = ['changed', 'unavailable', 'unchanged'] as const;

function Claim({ claim, title, archive }: { claim: Assessment; title: string; archive: string }) {
  return <div className="claude-review-claim">
    <strong>{title}</strong>
    <p>{claim.text} {claim.refs.map(ref => <Link className="text-link" key={ref}
      aria-label={'核对' + title + '的原始证据 ' + ref} to={archive + '#fact-' + ref}>{ref}</Link>)}</p>
  </div>;
}

function Item({ report }: { report: ResearchReview }) {
  const { subject, focus, evidence, checks } = report;
  const title = isCompany(focus) ? subject + ' · ' + topics[focus] : topics[focus];
  const archive = historyPath(report.id);
  const query = new URLSearchParams({ focus });
  if (isCompany(focus)) query.set('instrument', subject);
  if (evidence === 'changed') query.set('compare', report.id);
  const destination = path + '?' + query + (evidence === 'changed' ? '#claude-comparison' : '');
  return <Panel title={title} action={<span className="research-tag">{status[evidence]}</span>}>
    <div className="research-meta"><UtcTime value={report.createdAt} /><span className="claude-model">CLI 返回模型 · {report.model}</span></div>
    <Claim archive={archive} title="后续核查" claim={report.nextCheck} />
    <details className="research-details">
      <summary>回看原判断与反向解释</summary>
      <Claim archive={archive} title="主要观察" claim={report.observation} />
      <Claim archive={archive} title="反向解释" claim={report.counterpoint} />
    </details>
    <ReviewChecks report={report} />
    {checks.length > 0 && evidence !== 'unavailable' ? <DataTable caption={title + '核查项'} stickyFirst
      labels={['跟踪指标', '留档时最新', '本机最新', '进度']} numericColumns={[1, 2]}>
      {checks.map(({ previous, current, previousRef, change }) => <tr key={previousRef}>
        <th scope="row">{previous.label}<br /><small>{previous.basis}</small></th>
        <td className="table-number"><Link className="text-link" to={archive + '#fact-' + previousRef}>{amount(previous)}</Link>
          <br /><small>{period(previous)}</small></td>
        <td className="table-number">{current ? <>{amount(current)}<br /><small>{period(current)}</small></> : '—'}</td>
        <td>{changes[change]}</td>
      </tr>)}
    </DataTable> : <p className="research-note">缺少可唯一匹配的公开观测，或来源正在同步。仍可查看原始留档。</p>}
    <div className="research-actions">
      <Link className="text-link" to={archive}>原始留档</Link>
      {report.radarEventId && <Link className="text-link" to={radarLink(report.radarEventId)}>预警与后续复核</Link>}
      {evidence !== 'unavailable' && <Link className="text-link" to={destination}>
        {evidence === 'changed' ? '逐项对照变化' : '查看公开数据'}
      </Link>}
    </div>
  </Panel>;
}

export function ReviewPage() {
  const reports = useLoaderData<typeof loadReview>();
  const [query] = useSearchParams();
  const pinned = query.has('recordId');
  const filter = pinned ? undefined : keys.find(key => key === query.get('state'));
  const refresh = useRevalidator();
  const groups = keys.map(key => ({ key, rows: reports.filter(row => row.evidence === key) }));
  const shown = groups.filter(group => !filter || group.key === filter).flatMap(group => group.rows);
  return <>
    <PageHeading title="研判复核" description={pinned
      ? '跟进指定留档的判断与引用。新研判不会替换这一版，只读取本机证据。'
      : '按主题跟进最近一次研判，只读本机归档。不会同步数据或调用模型。'}>
      <button type="button" className="button-quiet" disabled={refresh.state !== 'idle'}
        onClick={() => void refresh.revalidate()}><RefreshCw size={15} aria-hidden="true" />重读归档</button>
      <ReviewPrint reports={shown} />
      <Link className="research-ghost-link" to={boardPath}>投研速览</Link>
      <Link className="research-ghost-link" to={path}>公开数据研判</Link>
    </PageHeading>
    <div className="research-stack claude-desk claude-review">
      {pinned ? <Link className="text-link" to={reviewPath}>查看各主题最新研判</Link>
        : <nav aria-label="按证据变化筛选" className="research-actions">
        <Link className="secondary-button" aria-current={!filter ? 'page' : undefined} to={reviewPath}>全部 {reports.length}</Link>
        {groups.map(({ key, rows }) => <Link className="secondary-button" key={key}
          aria-current={filter === key ? 'page' : undefined} to={reviewPath + '?state=' + key}>{status[key]} {rows.length}</Link>)}
      </nav>}
      <p className="research-muted">{!pinned && '最多展示最近 30 个主题。'}状态按整份证据判断，表格只跟进核查项引用的同来源、同指标及同口径观测。
        新一期表示观测日期推进，无法据此确认原判断成立。证据未变时仍需核对观测日期。</p>
      {!reports.length ? <p className="research-note">尚无可核对的研判留档。可先在公开数据研判中查看已有证据。</p>
        : !shown.length ? <p className="research-note">当前筛选下没有研判。</p>
        : shown.map(report => <Item key={report.id} report={report} />)}
    </div>
  </>;
}
