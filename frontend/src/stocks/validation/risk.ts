import raw from './data/risk.json?raw';
import type { Group } from './model';

export type ShortSummary = {
  cases: number; profitable: number; rightButNotProfitable: number;
  netMeanPct: number | null; netMedianPct: number | null;
  worst: { symbol: string; date: string; netPct: number } | null;
};
type Band = { min: number; max: number; n: number; days: number; issuers: number; down: number; downPct: number; up: number };
type Description = Record<Group, Record<'candidate' | 'original', ShortSummary>> & {
  modelSha: string; bands: Band[];
};

export const risk: Description = JSON.parse(raw);

export function observedBand(modelId: string, score: number) {
  if (modelId !== risk.modelSha || !(score >= 0 && score <= 1)) return null;
  const min = Math.min(19, Math.floor(score * 20)) * 5;
  return risk.bands.find(row => row.min === min) ?? null;
}
