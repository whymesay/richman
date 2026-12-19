import { Link } from 'react-router';
import { historyPath } from '../claude/api';
import type { Lead } from './contract';

export function StudyLinks({ links }: { links: NonNullable<Lead['linkedResearch']> }) {
  return <div className="signal-note">
    <b>从两份研究继续查证</b>
    <div className="signal-meta">
      <Link className="signal-link" to={historyPath(links.marketReport)}>半导体相对表现 ↗</Link>
      <Link className="signal-link" to={historyPath(links.reserveReport)}>准备金与隔夜融资 ↗</Link>
    </div>
    <p>取两份报告的原始指标和同期利差，与美国财政部收益率对照。指数和收益率按交易日配对，准备金按周三对比。复用的指标只算一份证据。</p>
  </div>;
}
