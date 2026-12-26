import { memo, useEffect, useState } from 'react';
import type { ReactNode } from 'react';
import { ChevronDown, Flag } from 'lucide-react';
import { useSearchParams } from 'react-router';
import { readCompanyQuality } from '../research/company/api';
import { supportsCompany } from '../research/company/contract';
import type { CompanyQuality } from '../research/company/contract';
import { OperatingBridge } from '../research/company/OperatingBridge';
import { cashDivergence, directionMatch, focusQuality, qualityLabel } from '../research/company/quality';
import { formatChange } from '../shared/price';
import { confirmedSignal } from './closeWindow';
import { FilingPerformance } from './FilingPerformance';
import { HistoricalReview, useReviewSelection } from './DirectionReview';
import { SignalBadge, useOpinions } from './EquitySignal';
import { OpinionEditor } from './OpinionEditor';
import { Judgment } from './Judgment';
import { points, TrendEvidence } from './TrendEvidence';
import type { EquityOutlook, Overview } from './contract';
import './stock-outlook.css';

type Panel = 'trend' | 'quality' | 'review' | 'opinion' | 'judgment';

function useQuality(instrument: string, demo: boolean, enabled: boolean, session?: string) {
  const [quality, setQuality] = useState<CompanyQuality | null>();
  const [attempt, setAttempt] = useState(0);
  useEffect(() => {
    if (!enabled) return;
    const active = new AbortController();
    readCompanyQuality(instrument, AbortSignal.any([active.signal, AbortSignal.timeout(12_000)]))
      .then(result => {
        if (!active.signal.aborted) setQuality(result.demo === demo ? result : null);
      })
      .catch(() => { if (!active.signal.aborted) setQuality(null); });
    return () => active.abort();
  }, [enabled, attempt, instrument, demo, session]);
  return { quality, retry() { setQuality(undefined); setAttempt(n => n + 1); } };
}

function missing(outlook: EquityOutlook | null) {
  if (outlook?.status === 'stale') return '日线已过期，暂停判断';
  if (outlook?.status === 'insufficient') return `仅 ${outlook.sessions} 根连续日线，需 50 根`;
  return '暂无可核对的完整日线';
}

function ReadProblem({ label, retry }: { label: string; retry: () => void }) {
  return <div className="eq-line" role="status">{label}暂不可用
    <button className="text-link" type="button" onClick={retry}>重新读取</button>
  </div>;
}

// Keep editing state independent of crosshair movement and quote updates.
export const StockOutlook = memo(function StockOutlook({ overview, onInspect }: {
  overview: Overview; onInspect: (date: string, source: HTMLButtonElement) => void;
}) {
  const { outlook, instrument, marketMeta } = overview;
  const demo = marketMeta.source === 'demo';
  const company = supportsCompany(instrument.id) && instrument.currency === 'USD';
  const [query] = useSearchParams();
  const [panel, show] = useState<Panel | null>(() => {
    const study = query.get('study');
    return study === 'trend' || study === 'review' || study === 'opinion' ||
      (company && (study === 'quality' || study === 'judgment')) ? study : null;
  });
  const signal = confirmedSignal(overview);
  const { quality, retry } = useQuality(instrument.id, demo, company, signal?.sessionDate);
  const opinions = useOpinions(true, instrument.id);
  const book = opinions.book?.demo === demo ? opinions.book : null;
  const current = book?.entries[0];
  const selection = useReviewSelection(overview, signal?.direction);
  const relative = signal && outlook?.relative;
  const movement = signal && formatChange((signal.close - signal.referenceClose) * 100 / signal.referenceClose);
  const rolling = query.get('basis') === 'ttm' && quality?.current?.period !== 'annual';
  const focus = quality && focusQuality(quality, rolling);
  const bridge = focus?.bridge;
  const match = directionMatch(signal, focus);
  const conflict = match === 'opposed';
  const divergence = cashDivergence(bridge);
  const personal = current?.direction;
  const compared = personal && signal && signal.direction !== 'neutral'
    ? personal === signal.direction ? '与趋势一致' : '与趋势相反' : '已保存个人观点';
  function toggle(key: Panel, title: string, primary: ReactNode, caption: ReactNode) {
    return <button type="button" className="eq-toggle" data-section={key} id={'eq-' + key + '-title'}
      aria-expanded={panel === key} aria-controls={'eq-' + key} onClick={() => show(panel === key ? null : key)}>
      <span className="eq-heading">
        <span>{title}</span>{primary}<ChevronDown size={14} aria-hidden />
      </span>
      <span className="eq-caption">{caption}</span>
    </button>;
  }
  const missingReason = marketMeta.status === 'stale' ? '日线已过期，暂停判断' : missing(outlook);
  const disabled = <p>{missingReason}。需至少 50 根连续、完整的美股日线。仍可单独记录个人观点。</p>;
  return <section className="stock-outlook" aria-label="多空研究">
    {company && <Judgment key={overview.snapshotId} overview={overview} open={panel === 'judgment'} onInspect={onInspect}
      toggle={() => show(panel === 'judgment' ? null : 'judgment')} reloadQuality={retry} />}
    <div className="eq-overview" data-company={company}>
      {toggle('trend', '20 日趋势', <SignalBadge direction={signal?.direction} />,
        signal ? <><span>20 日 {movement}</span>{relative && <span>较 SPY {points(relative.excess20Pp)}</span>}
          <span className="eq-more">查看依据</span></> : missingReason)}
      {company && toggle('quality', rolling ? '近一年财报' : '财报拆解',
        focus && <strong data-conflict={conflict || !!divergence}>{qualityLabel(focus)}</strong>,
        divergence ?? (bridge ? <><span>收入 {formatChange(bridge.growthPct)}</span>
          {bridge.marginChangePp != null && <span>利润率 {points(bridge.marginChangePp)}</span>}</> :
          quality === undefined ? '读取报表…' : quality?.current?.end ?? '核对可比财报'))}
      {toggle('review', '历史检验', null, selection.caption)}
      {toggle('opinion', '我的观点', personal ? <SignalBadge direction={personal} /> : <Flag size={14} aria-hidden />,
        personal ? compared : opinions.book === undefined ? '读取标记…' : !book ? '标记暂不可用' : book.readOnly ? '只读' : '标记看多 / 看空')}
    </div>
    <div className="eq-panel" id="eq-trend" hidden={panel !== 'trend'} aria-labelledby="eq-trend-title">
      {panel === 'trend' && (outlook && signal ? <TrendEvidence signal={signal} outlook={outlook} onInspect={onInspect}
        source={marketMeta.source} instrument={instrument.id} currency={instrument.currency} /> : disabled)}
    </div>
    {company && <div className="eq-panel" id="eq-quality" hidden={panel !== 'quality'} aria-labelledby="eq-quality-title">
      {panel === 'quality' && (quality ? <>
        {conflict && <p className="eq-caution">财报与价格趋势方向相反，请核对披露时间和两期利润变化。</p>}
        {match === 'pending' && <p className="eq-caution">等待 {focus?.comparisonAfter} 之后的完整收盘价，再核对价格与经营方向。</p>}
        <FilingPerformance quality={quality} overview={overview} rolling={rolling} onInspect={onInspect} />
        <OperatingBridge quality={quality} compact rollingFirst={rolling} />
      </> : quality === undefined ? '正在读取财报…' : <ReadProblem label="财报" retry={retry} />)}
    </div>}
    <div className="eq-panel" id="eq-review" hidden={panel !== 'review'} aria-labelledby="eq-review-title">
      {panel === 'review' && (outlook && signal
        ? <HistoricalReview key={overview.snapshotId} overview={overview} selection={selection} onInspect={onInspect} />
        : disabled)}
    </div>
    <div className="eq-panel" id="eq-opinion" hidden={panel !== 'opinion'} aria-labelledby="eq-opinion-title">
      {book ? <OpinionEditor overview={overview} signal={signal} onInspect={onInspect}
        book={book} saved={opinions.saved} update={opinions.update} />
        : opinions.book === undefined ? '正在读取观点…' : <ReadProblem label="个人观点" retry={opinions.retry} />}
    </div>
  </section>;
});
