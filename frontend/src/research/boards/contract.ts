import type { AlertRule } from '../alerts/contract';
import type { CalendarRelease, Claim, EarningsCalendar, Evidence, FinancialEvent, Period, Portfolio, Screener } from '../contract';

export interface WatchBoard extends Screener {
  unknownInstruments: string[];
  latestEvents: Record<string, Pick<FinancialEvent, 'id' | 'title' | 'publishedAt' | 'nature'> & { demo: boolean }>;
  conditions: AlertRule[];
  removable: string[];
}

export interface DailyDigest {
  marketDate: string;
  checkedAt: string;
  reportId: string | null;
  reportCreatedAt: string | null;
  reportPeriod: Period | null;
  reportDemo: boolean;
  headline: string | null;
  statusLabel: string | null;
  overnightFrom: string;
  overnightThrough: string;
  moves: {
    instrumentId: string; symbol: string; kind: 'opening_gap' | 'utc_day'; sessionDate: string; previousDate: string;
    previousClose: number; price: number; changePct: number; source: string; stale: boolean;
    currency: string; evidenceId: string | null;
  }[];
  events: FinancialEvent[];
  hasMoreEvents: boolean;
  unavailable: string[];
  positions: Portfolio['analysis'];
  earnings: EarningsCalendar;
  upcomingMacro: CalendarRelease[];
  pendingJudgments: Claim[];
  risks: Claim[];
  nextChecks: Claim[];
  evidence: Evidence[];
}
