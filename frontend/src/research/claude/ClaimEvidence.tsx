import { useEffect, useRef } from 'react';
import { Link, useLocation } from 'react-router';
import { UtcTime } from '../../shared/display';
import { DataTable } from '../ui';
import { labels } from './exportReading';
import { topics } from './topics';
import { citedRatios } from './statementMetrics';
import { displayMetric } from './Statements';
import { amount, period } from './factFormat';
import { historyPath } from './api';
import type { ArchivedReading, Packet, PublicFact, RelatedReport } from './contract';

const change = new Intl.NumberFormat('zh-CN', { signDisplay: 'exceptZero', maximumFractionDigits: 2 });

function references(packet: Packet, refs: string[]) {
  return refs.flatMap(ref => {
    const fact = packet.facts[Number(ref.slice(1)) - 1];
    return fact ? [{ fact, ref }] : [];
  });
}

export function RelatedClaims({ packet, reports }: { packet: Packet; reports: RelatedReport[] }) {
  const { hash } = useLocation();
  const panel = useRef<HTMLDetailsElement>(null);
  useEffect(() => {
    if (hash === '#related' && panel.current) {
      panel.current.open = true;
      panel.current.scrollIntoView({ block: 'center' });
    }
  }, [hash]);
  if (!reports?.length) return null;
  const count = reports.reduce((total, report) => total + report.claims.length, 0);
  return <details className="research-details research-panel" id="related" ref={panel}>
    <summary>先读已有研报 · {count} 段引用完全匹配 · 无新调用</summary>
    <p className="research-muted">以下是其他问题的留档原文。每段引用的数值、时间、单位、口径和来源均能在本页逐一核对。
      这里只核对引用，原文没有回答本页的新问题。</p>
    {reports.map(report => <section key={report.id}>
      <h3><Link className="text-link" to={historyPath(report.id)}>打开原研报 · {topics[report.focus]}</Link></h3>
      <p className="research-meta">实际模型 {report.model} · <UtcTime value={report.createdAt} /></p>
      {report.claims.map(({ part, original, currentRefs }) => <div key={part} className="claude-comparison">
        <strong>{labels[part]}</strong>
        <p>{original.text}</p>
        <div className="research-actions">{original.refs.map((ref, i) => <span className="research-meta" key={ref}>
          <Link className="text-link" to={historyPath(report.id) + '#fact-' + ref}>原 {ref}</Link>
          {' → '}<a className="text-link" href={'#fact-' + currentRefs[i]}>本页 {currentRefs[i]}</a>
        </span>)}</div>
        <ClaimEvidence packet={packet} refs={currentRefs} hideLinks />
      </div>)}
    </section>)}
  </details>;
}

export function ClaimEvidence({ packet, refs, hideLinks }: { packet: Packet; refs: string[]; hideLinks?: boolean }) {
  const rows = references(packet, refs);
  const ratios = citedRatios(packet, refs);
  return <>
    {!hideLinks && <div className="research-actions">{rows.map(({ ref, fact }) =>
      <a className="research-tag" href={'#fact-' + ref} aria-label={'查阅证据 ' + ref} key={ref}
        title={[fact.label, amount(fact), period(fact)].join(' · ')}>{ref}</a>)}</div>}
    <details className="research-details">
      <summary>核对本段 {rows.length} 条依据</summary>
      {ratios.length > 0 && <section className="claude-comparison">
        <h3>仅用本段引用验算 · 单季同比</h3>
        <DataTable caption="本段依据可复算的财报比率" stickyFirst numericColumns={[1, 2, 3]}
          labels={['本地计算', ratios[0].end, ratios[0].previous, '同比变化']}>
          {ratios.map(ratio => <tr key={ratio.label}>
            <th scope="row">{ratio.label}</th>
            <td className="table-number">{displayMetric(ratio.latest, true)}</td>
            <td className="table-number">{displayMetric(ratio.older, true)}</td>
            <td className="table-number">{change.format(ratio.delta)} 个百分点</td>
          </tr>)}
        </DataTable>
        <p className="research-muted">按编号相除后转成百分比，变化按未舍入值计算。仅供核算，不代表模型原文使用了这些比率。</p>
      </section>}
      <ul className="claude-citations">{rows.map(({ fact, ref }) => <li key={ref}>
        <a className="text-link" href={'#fact-' + ref}>{ref} · {fact.label}</a>
        <strong>{amount(fact)}</strong><small>{period(fact)} · {fact.basis}</small>
      </li>)}</ul>
    </details>
  </>;
}

function seriesKey(f: PublicFact) {
  return JSON.stringify([f.source, f.label, f.unit, f.basis, !!f.start]);
}

function latest(packet: Packet, key: string) {
  const list = packet.facts.filter(f => seriesKey(f) === key);
  const last = list.reduce((day, item) => item.date > day ? item.date : day, '');
  const matches = list.filter(f => f.date === last);
  return matches.length === 1 ? matches[0] : null;
}

function progression(prior: PublicFact, current: PublicFact | null) {
  if (!current || current.date < prior.date) return '暂无可比新值';
  if (current.date > prior.date) return '新一期';
  if (current.start !== prior.start) return '期间变化';
  if (current.value !== prior.value) return '同期间数值变化';
  if (current.filed !== prior.filed || current.url !== prior.url) return '来源更新';
  return '未变化';
}

export function FollowUp({ packet, report }: { packet: Packet; report: ArchivedReading }) {
  const claim = report.result.reading.nextCheck;
  // A single citation can be the prior-year column. Compare to the newest
  // observation already present in the whole old packet, not that column.
  const seen = new Set<string>();
  const checks = references(report.packet, claim.refs).flatMap(({ fact }) => {
    const key = seriesKey(fact);
    if (seen.has(key)) return [];
    seen.add(key);
    const previous = latest(report.packet, key);
    if (!previous) return [];
    const current = latest(packet, key);
    return [{ key, previous, current, state: progression(previous, current) }];
  });
  if (!checks.length) return null;
  const newer = checks.filter(row => row.state === '新一期').length;
  return <details className="research-details">
    <summary>跟进留档的核查项 · {newer} / {checks.length} 项有新一期</summary>
    <p className="research-note">{claim.text}</p>
    <p className="research-muted">按原核查项引用的指标和口径逐项查找两份证据中的最新观测。新一期只表示日期推进，仍需核对期间是否重叠和判断条件是否满足。</p>
    <DataTable caption="留档核查项的后续观测" labels={['指标', '留档最新值', '当前最新值', '进度']} numericColumns={[1, 2]} stickyFirst>
      {checks.map(({ key, previous, current, state }) => <tr key={key}>
        <th scope="row">{previous.label}<br /><small>{previous.basis}</small></th>
        <td className="table-number"><Link className="text-link" to={historyPath(report.result.id) + '#fact-E' + (report.packet.facts.indexOf(previous) + 1)}>
          {amount(previous)}</Link><br /><small>{period(previous)}</small></td>
        <td className="table-number">{current ? <>
          <a className="text-link" href={'#fact-E' + (packet.facts.indexOf(current) + 1)}>{amount(current)}</a>
          <br /><small>{period(current)}</small>
        </> : '—'}</td>
        <td>{state}</td>
      </tr>)}
    </DataTable>
  </details>;
}
