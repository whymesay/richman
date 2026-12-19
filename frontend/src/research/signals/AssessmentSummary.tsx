import { UtcTime } from '../../shared/display';
import type { AssessmentSummary } from './contract';

export const assessmentLabels = {
  challenged: '出现反证', conflict: '证据方向不一', supported: '有支持证据', pending: '仍待验证',
};

export function ReviewSummary({ value }: { value: AssessmentSummary }) {
  const caution = value.challenging > 0;
  return <section className="signal-assessment" data-caution={caution}>
    <div className="signal-split">
      <h3>{assessmentLabels[value.status]}</h3>
      <span className="signal-meta">支持 {value.supporting} · 反证 {value.challenging} · 待定 {value.undecided}</span>
    </div>
    <p>{value.evidence}</p>
    <div className="signal-meta">{value.headline} · <UtcTime value={value.updatedAt} /></div>
    <p><b>{caution ? '先核对失效条件' : '下一步'}</b>　{value.nextCheck}</p>
    <small className="signal-caption">汇总模型判断与后续核查，可能引用同一来源。条数不代表胜率。</small>
  </section>;
}
