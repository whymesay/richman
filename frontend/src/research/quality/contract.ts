export interface QualityDetail {
  reportId: string;
  createdAt: string;
  scope: 'snapshot' | 'news' | 'feed' | 'prediction' | 'derivative' | 'archive';
  target: string | null;
  status: 'fresh' | 'stale' | 'empty' | 'unavailable';
  elapsedMs: number | null;
  reason: 'timeout' | 'io_error' | 'invalid_value' | 'upstream_unavailable' | 'configuration' | 'unknown' | null;
}

export interface ProviderQuality {
  source: string;
  mode: 'demo' | 'live' | 'unknown';
  total: number;
  fresh: number;
  stale: number;
  empty: number;
  unavailable: number;
  successRate: number;
  timedCount: number;
  meanMs: number | null;
  p95Ms: number | null;
  lastFailure: QualityDetail | null;
  recent: QualityDetail[];
}

export interface QualityReport {
  days: number;
  startAt: string;
  endAt: string;
  reportCount: number;
  legacyCount: number;
  excludedCount: number;
  providers: ProviderQuality[];
}
