import type { EquityOpinion } from '../research/contract';
import type { Overview } from './contract';
import { closeWindow, confirmedSignal } from './closeWindow';

// This describes a path between completed closes, never an execution price,
// profit on a short position, or one of the prediction lab's scored outcomes.
export function reviewOpinion(entry: EquityOpinion, overview: Overview) {
  const { anchor } = entry;
  const { marketMeta, instrument, bars, outlook } = overview;
  if (!anchor || !entry.direction) return null;
  const then = anchor.signal;
  if (entry.instrumentId !== instrument.id || instrument.assetClass !== 'equity' ||
    entry.demo !== (marketMeta.source === 'demo') || marketMeta.source !== anchor.source ||
    instrument.currency !== anchor.currency) return { status: 'source' } as const;
  const now = confirmedSignal(overview);
  if (!now || !outlook) return { status: 'stale' } as const;
  const index = bars.findIndex(bar => bar.sessionDate === then.sessionDate);
  if (index < 0 || index < bars.length - outlook.sessions) return { status: 'missing' } as const;
  if (bars[index].close !== then.close) return { status: 'revised' } as const;
  if (then.sessionDate === now.sessionDate) return { status: 'waiting' } as const;
  const window = closeWindow(overview, index);
  if (!window || bars[index + 1].sessionDate !== then.nextSession) return { status: 'missing' } as const;
  return {
    ...window, status: 'ready', end: now.sessionDate, direction: now.direction,
    aligned: window.pct === 0 ? null : (window.pct > 0) === (entry.direction === 'bullish'),
  } as const;
}
