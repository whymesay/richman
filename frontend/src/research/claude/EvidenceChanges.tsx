import { useState } from 'react';
import { Link, useSearchParams } from 'react-router';
import { UtcTime } from '../../shared/display';
import { DataTable, Panel } from '../ui';
import { historyPath, path } from './api';
import type { ArchivedReading, Packet, PublicFact, ResearchPreview } from './contract';
import { FollowUp } from './ClaimEvidence';
import { exportEvidence } from './exportReading';

const number = new Intl.NumberFormat('zh-CN', { maximumFractionDigits: 8 });
const value = (fact?: PublicFact) => fact ? number.format(fact.value) + ' ' + fact.unit : '—';

function byPeriod(facts: PublicFact[]) {
  return new Map(facts.map((fact, i) => {
    const key = JSON.stringify([fact.source, fact.label, fact.start, fact.date, fact.unit, fact.basis]);
    return [key, { fact, ref: 'E' + (i + 1) }];
  }));
}

export function EvidenceChanges({ packet, prior, sync, selected }: {
  selected: boolean;
  packet: Packet; prior: ArchivedReading | null; sync: ResearchPreview['previousSync'];
}) {
  const [query] = useSearchParams();
  const reset = new URLSearchParams(query);
  reset.delete('compare');
  const [compareReading, setCompareReading] = useState(selected);
  const reading = prior?.packet.focus === packet.focus && prior.packet.subject === packet.subject ? prior : null;
  const report = !sync || compareReading ? reading : null;
  const previous = report?.packet.facts ?? sync?.facts;
  if (!previous) return null;
  const current = byPeriod(packet.facts);
  const old = byPeriod(previous);
  if (current.size !== packet.facts.length || old.size !== previous.length) return null;
  const changes = Array.from(new Set([...current.keys(), ...old.keys()])).flatMap(key => {
    const before = old.get(key);
    const after = current.get(key);
    const type = !before ? '本次新增' : !after ? '本次未列' :
      before.fact.value !== after.fact.value ? '同期间数值变化' :
      before.fact.url !== after.fact.url || before.fact.filed !== after.fact.filed ? '来源更新' : '';
    return type ? [{ key, before, after, type, fact: (after ?? before)!.fact }] : [];
  });
  return <div id="claude-comparison"><Panel title={report ? (selected ? '与指定研判对照' : '与上次研判对照') : '与上一版数据对照'} action={report ?
    <Link className="text-link" to={historyPath(report.result.id)}>{selected ? '打开指定留档' : '打开上次留档'}</Link> :
    <button type="button" className="button-quiet" onClick={() => exportEvidence({ ...packet, facts: previous }, true)}>
      导出上一版 CSV
    </button>}>
    <div className="research-meta">
      {report ? <><UtcTime value={report.result.createdAt} /> · {report.result.model}</> :
        sync && <>采集于 <UtcTime value={sync.fetchedAt} /> · 本地比对</>}
      {selected && <Link className="text-link" to={path + '?' + reset}>恢复默认对照</Link>}
      {reading && sync && <button type="button" className="button-quiet" onClick={() => setCompareReading(!report)}>
        {report ? '对照上一版数据' : selected ? '对照指定研判' : '对照上次研判'}
      </button>}
    </div>
    {report && <FollowUp packet={packet} report={report} />}
    {changes.length ? <>
      <p className="research-note">同期间数值变化 {changes.filter(row => row.type === '同期间数值变化').length} 项 ·
        新增 {changes.filter(row => !row.before).length} 项 · 未列 {changes.filter(row => !row.after).length} 项 ·
        来源更新 {changes.filter(row => row.type === '来源更新').length} 项</p>
      <details className="research-details">
        <summary>核对 {changes.length} 项变化</summary>
        <p className="research-muted">按来源、指标、单位、起止日期和口径匹配。观测窗口滚动时分列新增和未列，不据此判断历史数据被修订。</p>
        <DataTable caption={report ? '两次研判证据变化' : '两版公开数据变化'} labels={['指标与期间', '变化', '上次', '本次']} numericColumns={[2, 3]} stickyFirst>
          {changes.map(({ key, type, fact, before, after }) => <tr key={key}>
            <th scope="row">{fact.label}<br /><small>{fact.start && fact.start + ' 至 '}{fact.date} · {fact.basis}</small></th>
            <td>{type}</td>
            <td className="table-number">{before && report ?
              <Link className="text-link" to={historyPath(report.result.id) + '#fact-' + before.ref}>{value(before.fact)}</Link> : value(before?.fact)}</td>
            <td className="table-number">{after ?
              <a className="text-link" href={'#fact-' + after.ref}>{value(after.fact)}</a> : '—'}</td>
          </tr>)}
        </DataTable>
      </details>
    </> : <p className="research-note">公开数值、观测期间和来源均未变化。</p>}
  </Panel></div>;
}
