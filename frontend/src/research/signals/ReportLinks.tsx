import { Link } from 'react-router';
import { historyPath } from '../claude/api';
import type { FollowUp } from './contract';

export function ReportLinks({ pair }: { pair: FollowUp['reportPair'] }) {
  if (!pair) return null;
  return <div className="signal-meta report-pair">
    <Link className="signal-link" to={historyPath(pair.original)}>原机会研报 ↗</Link>
    <Link className="signal-link" to={historyPath(pair.review)}>关联复核研报 ↗</Link>
  </div>;
}
