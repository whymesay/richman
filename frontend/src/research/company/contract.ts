import type { Instrument } from '../../stocks/contract';
import type { EarningsCalendar, FinancialEvent, Reading, Thesis } from '../contract';

interface Sourced { url: string | null }
export interface Profile extends Sourced {
  kind: 'profile'; industry: string; business: string; advantage: string; risk: string;
}
export interface Rationale extends Sourced {
  kind: 'rationale'; title: string; indicator: string; invalidation: string; note: string; due: string;
  status: 'watch' | 'supported' | 'challenged' | 'invalidated';
}
export interface Commitment extends Sourced {
  kind: 'commitment'; title: string; speaker: string; issued: string; due: string; target: string;
  status: 'pending' | 'met' | 'partial' | 'missed' | 'withdrawn'; result: string | null; resultUrl: string | null;
}
export interface Milestone extends Sourced {
  kind: 'event'; title: string; day: string; category: 'product' | 'strategy' | 'regulation' | 'management' | 'earnings' | 'other';
  impact: string; direction: 'positive' | 'negative' | 'uncertain';
}
export interface Relation extends Sourced {
  kind: 'link'; relation: 'peer' | 'supplier' | 'customer'; target: string;
  segment: string; mechanism: string; signal: string;
}
export interface Valuation extends Sourced {
  kind: 'valuation'; title: string; asOf: string; eps: number; price: number; years: number; discount: number;
  cases: { growth: number; multiple: number }[]; note: string;
}
export interface Statement extends Sourced {
  kind: 'statement'; period: 'quarter' | 'annual'; end: string; filed: string; reference: string;
  revenue: number; gross: number | null; operating: number | null; net: number | null; cash: number | null;
  capex: number | null; eps: number | null; assets: number | null; liabilities: number | null;
}
export interface Filing extends Omit<Statement, 'kind'> {
  filedKnown: boolean; revenueBasis: 'operating' | 'reported' | 'total'; source: 'yahoo' | 'sec' | 'issuer' | 'manual' | 'demo'; observed: string | null; start: string | null; baseUrl: string | null;
}
export interface Review { kind: 'review'; conclusion: string; challenge: string; nextCheck: string; due: string }
export interface Citation { id: string; title: string; detail: string; date: string; source: string; url: string | null }
interface Memo { kind: 'memo'; question: string; method: 'rules' | 'local_model'; model: string | null; reading: Reading }
export type Draft = Profile | Rationale | Commitment | Milestone | Relation | Valuation | Statement | Review;
export type Data = Draft | Memo;
export type Entry<T extends Data = Data> = {
  id: string; revision: number; at: string; archived: boolean; data: T; evidence: Citation[];
};
export interface Choice {
  instrument: Instrument; held: boolean; tracked: boolean; due: string | null;
  update: { at: string; text: string; method: 'rules' | 'claude' | 'local_model'; view: 'unknown' | 'challenge' | 'support' } | null;
}
export interface Company {
  agent: AgentState; forecasts: Forecast[];
  demo: boolean; today: string; choices: Choice[]; instrument: Instrument; revision: number; records: Entry[];
  filings: Filing[]; cik: string | null; syncedAt: string | null; events: FinancialEvent[]; moreEvents: boolean;
  earnings: EarningsCalendar; themes: Thesis[]; evidence: Citation[]; context: string; model: string | null;
  peer: Instrument | null; peerFilings: Filing[];
}
export const companyPath = (instrument: string, tab = 'overview') =>
  '/companies?' + new URLSearchParams({ instrument, tab });
export const supportsCompany = (id: string) => !id.startsWith('CRYPTO:') &&
  !['XNAS:QQQ', 'XNAS:SOXX', 'ARCX:SPY', 'XNAS:TLT'].includes(id);

export type Topic = 'event' | 'business' | 'thesis' | 'risk' | 'promise' | 'competition' | 'supply' | 'review' | 'next' | 'valuation';
export interface Study {
  id: string; createdAt: string; reviewOn: string; method: 'demo' | 'claude' | 'local_model' | 'rules';
  model: string | null; previousId: string | null; fingerprint: string; evidence: Citation[]; scenario: Valuation | null;
  assessment: { view: 'support' | 'challenge' | 'unknown'; nextDays: number;
    points: { topic: Topic; text: string; refs: string[]; ticker: string | null }[] };
}
export interface Automation { paused: boolean; dailyCalls: number | null; revision: number }
export interface AgentState {
  settings: Automation; provider: string | null; model: string | null; enabled: boolean; globalPause: boolean;
  tracked: boolean; pinned: boolean; used: number; state: string; issue: string | null; checkedAt: string | null;
  nextAt: string | null; studies: Study[]; materials: Citation[];
}
export interface Forecast {
  source: 'issuer' | 'yahoo' | 'demo'; period: string; dated: string; url: string | null;
  low: number; high: number; actual: number | null; actualEnd: string | null; actualUrl: string | null;
  outcome: 'pending' | 'above' | 'below' | 'within'; differencePct: number | null;
}
