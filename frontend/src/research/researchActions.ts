import type { CounterEvidenceDecision, CounterEvidenceRef, Evidence, ReportClaimRef } from './contract';

export const dispositionLabel: Record<CounterEvidenceDecision['disposition'], string> = {
  confirmed: '确认影响', dismissed: '暂不采纳', deferred: '稍后复核',
};

export const reportTasksPath = (id: string) => `/agents?topicReport=${encodeURIComponent(id)}#agent-topics`;
export const reportPath = (id: string) => `/history/${encodeURIComponent(id)}`;
export const thesisPath = (id: string) => `/thesis?${new URLSearchParams({ id })}`;
export const predictionPath = (id: string) => `/lab/predictions/${encodeURIComponent(id)}`;
export const marketMonitorDraftPath = (conditionId: string) => `/agents?${new URLSearchParams({ conditionId })}`;
export const correlationPath = (left: string, right: string) => `/workspace?${new URLSearchParams({ left, right })}`;

export function correlationDraft(query: URLSearchParams) {
  function symbol(id: string) {
    const pair = /^CRYPTO:([A-Z0-9]{1,12})-(USDT?)$/.exec(id);
    if (pair) return `${pair[1]}/${pair[2]}`;
    return /^[A-Z]{4}:([A-Z0-9.-]{1,16})$/.exec(id)?.[1];
  }
  const left = symbol(query.get('left') ?? '');
  const right = symbol(query.get('right') ?? '');
  return left && right && left !== right ? `${left} 和 ${right} 最近 30 天的日收益相关性如何？` : '';
}

export function claimAnchor(section: ReportClaimRef['section'], claimIndex: number) {
  return `claim-${section}-${claimIndex}`;
}

export function claimPath({ reportId, section, claimIndex }: ReportClaimRef) {
  return `${reportPath(reportId)}#${claimAnchor(section, claimIndex)}`;
}

export function claimDraftPath(path: '/agents' | '/lab', { reportId, section, claimIndex }: ReportClaimRef) {
  return `${path}?${new URLSearchParams({ reportId, section, claim: String(claimIndex) })}`;
}

export function eventDraftPath(eventId: string, reportId?: string, thesisId?: string) {
  const query = new URLSearchParams({ event: eventId });
  if (reportId) query.set('reportId', reportId);
  if (thesisId) query.set('id', thesisId);
  return `/thesis?${query}`;
}

export function counterEvidenceDraftPath(thesisId: string, { reportId, hypothesisIndex, matchIndex }: CounterEvidenceRef,
  disposition: CounterEvidenceDecision['disposition']) {
  const query = new URLSearchParams({ id: thesisId, reportId, hypothesis: String(hypothesisIndex), match: String(matchIndex), disposition });
  return `/thesis?${query}`;
}

export function citedInstruments(items: Evidence[], ids: string[]) {
  const refs = new Set(ids);
  return [...new Set(items.filter((item) => refs.has(item.id)).flatMap((item) => item.instruments))];
}
