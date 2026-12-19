import type { BoardSource } from './contract';

interface Selection {
  minRequests: number;
  maxRequests: number;
  count: number;
  mask: number;
}

// Count a topic once, and only if all its currently selectable sources are
// included. The board has 12 fixed origins, so we can enumerate exact plans.
export function syncPlans(sources: BoardSource[], remaining: number | null) {
  const ready = sources.filter((s): s is BoardSource & { refreshId: string } =>
    s.availability === 'ready' && s.provider !== 'sec' && !!s.refreshId && s.topicIds.length > 0);
  if (!remaining || remaining < 1 || ready.length > 16 || !ready.length
      || new Set(ready.map(s => s.refreshId)).size !== ready.length
      || ready.some(s => !Number.isSafeInteger(s.maxRequests) || !Number.isSafeInteger(s.minRequests)
        || s.minRequests < 1 || s.maxRequests < s.minRequests)) return [];
  const needs = new Map<string, number>();
  ready.forEach((s, i) => {
    for (const id of s.topicIds) needs.set(id, (needs.get(id) ?? 0) | (1 << i));
  });
  const best = new Map<number, Selection>();
  for (let mask = 1; mask < (1 << ready.length); mask++) {
    let minRequests = 0, maxRequests = 0;
    for (let i = 0; i < ready.length; i++) {
      if (mask & (1 << i)) {
        maxRequests += ready[i].maxRequests;
        minRequests += ready[i].minRequests;
      }
    }
    if (maxRequests > remaining) continue;
    let count = 0;
    for (const required of needs.values()) if ((required & mask) === required) count++;
    const old = best.get(maxRequests);
    if (count && (!old || count > old.count || (count === old.count && minRequests < old.minRequests))) {
      best.set(maxRequests, { mask, count, minRequests, maxRequests });
    }
  }
  // Skip plans that spend more without increasing the number of covered topics.
  let previous = 0;
  return [...best.values()].sort((a, b) => a.maxRequests - b.maxRequests).flatMap(option => {
    if (option.count <= previous) return [];
    previous = option.count;
    const selected = ready.filter((_, i) => option.mask & (1 << i));
    const ids = [...needs].flatMap(([id, mask]) => (mask & option.mask) === mask ? [id] : []);
    return [{ selected, ids, minRequests: option.minRequests, maxRequests: option.maxRequests }];
  });
}
