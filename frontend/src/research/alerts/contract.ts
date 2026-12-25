export type AlertKind = 'quote' | 'price' | 'volume' | 'earnings' | 'macro' | 'probability' | 'probability_move' | 'large_trade' | 'wallet_consensus';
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
  minWallets?: number | null;
  wallet?: string | null;
  side?: 'BUY' | 'SELL' | null;
  windowMinutes?: 5 | 15 | 60 | null;
  daysBefore: number | null;
}
export interface AlertRule extends AlertDraft {
  id: string;
  enabled: boolean;
  conditionLabel: string;
  createdAt: string;
  monitorSince: string | null;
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
  conditionId: string | null;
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

export interface MarketPushConfig {
  enabled: boolean;
  publicKey: string | null;
}
export interface DeviceRegistration {
  registered: boolean;
  failed: boolean;
  keepSubscription: boolean;
}
