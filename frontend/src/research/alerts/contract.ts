export type AlertKind = 'quote' | 'price' | 'volume' | 'earnings' | 'macro' | 'probability';
export type AlertStatus = 'closed' | 'pending' | 'waiting' | 'matched' | 'unavailable' | 'stale';
export interface AlertDraft {
  name: string;
  kind: AlertKind;
  instrumentId: string | null;
  seriesId: string | null;
  conditionId: string | null;
  outcome: string | null;
  comparison: 'gte' | 'lte' | null;
  threshold: number | null;
  daysBefore: number | null;
}
export interface AlertRule extends AlertDraft {
  id: string;
  enabled: boolean;
  conditionLabel: string;
  createdAt: string;
  lastCheckedAt: string | null;
  lastTriggeredAt: string | null;
  lastStatus: AlertStatus;
  lastSource: string | null;
  lastObservation: string | null;
  lastQuoteAt: string | null;
}
export interface AlertHit {
  id: string;
  ruleId: string;
  name: string;
  kind: AlertKind;
  conditionLabel: string;
  triggeredAt: string;
  source: string;
  observation: string;
  reportId: string | null;
  evidenceId: string | null;
  instrumentId: string | null;
  earningsDate: string | null;
}
export interface AlertCenter {
  rules: AlertRule[];
  history: AlertHit[];
  nextCursor: string | null;
  automatic: boolean;
  quoteAlertsEnabled: boolean;
  macroSeries: Record<string, string>;
}

export interface QuoteCheck {
  checked: number;
  triggered: number;
  unchanged: number;
  closed: number;
  unavailable: number;
}
