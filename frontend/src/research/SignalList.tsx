import { Link, useSearchParams } from 'react-router';
import { FixtureBadge } from '../shared/display';
import { StatePanel } from '../shared/states';
import { comparisonLimit, comparisonPath } from './comparison';
import type { Mark, Report, Signal } from './contract';
import { isDailyMarket } from './DashboardQuote';
import { markDestination, radarPath } from './marketLinks';
import { ArchiveLink, EvidenceLinks, labelSymbol } from './ui';

const kinds: Record<string, string> = {
  price: '量价异动', volume: '成交量', relative: '相对强弱', divergence: '跨市场背离', probability: '隐含概率',
  thesis: '投资逻辑', event: '事件线索', derivative: '衍生品', arbitrage: '盘口价差',
};

function RelatedMarkets({ signal, marks, reportId }: {
  signal: Signal; marks: Map<string, Mark>; reportId: string;
}) {
  const related = [...new Set(signal.instruments)].flatMap(id => {
    const mark = marks.get(id);
    const path = mark && markDestination(mark);
    return mark && path ? [{ mark, path }] : [];
  });
  if (!related.length) return null;
  const daily = related.map(item => item.mark).filter(isDailyMarket);
  const canCompare = daily.length >= 2 && daily.length <= comparisonLimit &&
    daily.every(mark => mark.unit === daily[0].unit && (mark.source === 'demo') === (daily[0].source === 'demo'));
  return <div className="research-meta signal-markets">
    {related.map(({ mark, path }) => <Link className="text-link" key={mark.id} to={path}>
      {mark.name} {isDailyMarket(mark) ? '行情' : '详情'} ↗
    </Link>)}
    {canCompare && <Link className="text-link" to={comparisonPath(reportId, daily.map(mark => mark.id))}>
      对比本期走势 ↗
    </Link>}
  </div>;
}

export function SignalList({ signals, report, preview = false }: {
  signals: Signal[]; report: Report; preview?: boolean;
}) {
  const { evidence, id: reportId } = report;
  const fixtures = new Set(evidence.filter(item => item.source === 'demo').map(item => item.id));
  const marks = new Map(report.marks.map(mark => [mark.id, mark]));
  return <ul className="research-list">{signals.map(signal => (
    <li key={signal.id} className="research-list-item">
      <div className="research-row-title">
        <h3>{preview
          ? <Link className="dash-asset-link" to={radarPath(reportId, signal.id)}>{signal.title} ↗</Link>
          : signal.title}</h3>
        <div className="research-meta"><span className="research-tag">{kinds[signal.kind] ?? signal.kind}</span>
          {signal.evidenceIds.some(id => fixtures.has(id)) && <FixtureBadge />}</div>
      </div>
      <p className="source-text">{signal.detail}<EvidenceLinks ids={signal.evidenceIds} evidence={evidence} reportId={reportId} /></p>
      {!preview && <>
        {signal.kind === 'event' && <ArchiveLink evidence={evidence.filter(row => signal.evidenceIds.includes(row.id))} />}
        <RelatedMarkets signal={signal} marks={marks} reportId={reportId} />
      </>}
    </li>
  ))}</ul>;
}

export function SignalExplorer({ report }: { report: Report }) {
  const [query, setQuery] = useSearchParams();
  const kind = query.get('kind') ?? '';
  const instrument = query.get('instrument') ?? '';
  const selected = query.get('signal');
  const names = new Map(report.marks.map(mark => [mark.id, mark.name]));
  const ids = new Set(report.signals.flatMap(signal => signal.instruments));
  if (instrument) ids.add(instrument);
  const signals = report.signals.filter(signal =>
    (selected === null || signal.id === selected) &&
    (!kind || signal.kind === kind) &&
    (!instrument || signal.instruments.includes(instrument)));
  const filtered = selected !== null || !!kind || !!instrument;

  function filter(key?: 'kind' | 'instrument', value?: string) {
    const next = new URLSearchParams(query);
    next.delete('signal');
    if (!key) {
      next.delete('kind');
      next.delete('instrument');
    } else if (value) next.set(key, value);
    else next.delete(key);
    setQuery(next, { preventScrollReset: true });
  }

  return <>
    <div className="research-filter-row signal-filters">
      <label className="research-field"><span>信号类型</span><select value={kind}
        onChange={event => filter('kind', event.target.value)}>
        <option value="">全部信号</option>
        {Object.entries(kinds).map(([id, label]) => <option value={id} key={id}>{label}</option>)}
        {kind && !Object.hasOwn(kinds, kind) && <option value={kind}>{kind}</option>}
      </select></label>
      <label className="research-field"><span>关联标的</span><select value={instrument}
        onChange={event => filter('instrument', event.target.value)}>
        <option value="">全部标的</option>
        {[...ids].map(id => <option value={id} key={id}>{names.get(id) ?? labelSymbol(id)}</option>)}
      </select></label>
    </div>
    <div className="research-meta signal-count">
      <span role="status">{selected !== null && signals.length ? '已定位信号 · ' : ''}{signals.length} / {report.signals.length} 条信号</span>
      {filtered && <button type="button" className="text-link" onClick={() => filter()}>查看全部信号</button>}
    </div>
    <div className="research-feed">
      {signals.length ? <SignalList signals={signals} report={report} /> :
        <StatePanel layout="compact" title={selected !== null ? '本期没有这条信号' :
          instrument ? '该标的暂无匹配信号' : kind ? '该类别暂无匹配信号' : '本轮暂无规则信号'} />}
    </div>
  </>;
}
