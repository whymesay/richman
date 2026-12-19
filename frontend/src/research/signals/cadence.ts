import type { GridReplay, Policy } from './contract';

export const intervals = [3, 4, 6, 8, 12] as const;

// A phase is an integer UTC hour modulo the polling interval. A long episode
// counts once, even when multiple observations fall inside its bounds.
export function coverage(replay: GridReplay, hours: Policy['gridHours']) {
  const hits = Array<number>(hours).fill(0);
  let totalWait = 0;
  for (const event of replay.episodes) {
    const start = Date.parse(event.startAt) / 3_600_000;
    for (let phase = 0; phase < hours; phase++) {
      const lag = (phase - start % hours + hours) % hours;
      if (lag >= event.hours) continue;
      hits[phase]++;
      totalWait += lag;
    }
  }
  const n = hits.reduce((sum, value) => sum + value, 0);
  return {
    requests: 24 / hours, minimum: Math.min(...hits), maximum: Math.max(...hits),
    meanWait: n ? totalWait / n : null,
  };
}

// Use the first 6-hour confirmation in the same contiguous episode.
// A simultaneous trigger offers no advance warning, even if the peak came later.
export function leadHours(event: GridReplay['episodes'][number]) {
  if (!event.sustainedAt) return null;
  const delta = (Date.parse(event.sustainedAt) - Date.parse(event.startAt)) / 3_600_000;
  return Number.isInteger(delta) && delta >= 0 && delta < event.hours ? delta : null;
}

export function earlyStudy(replay: GridReplay, hours: Policy['gridHours'], delay: number) {
  const hits = Array<number>(hours).fill(0);
  const lead: number[] = [];
  let direct = 0;
  let normal = 0;
  let continued = 0;
  let reversed = 0;
  for (const event of replay.episodes) {
    if (event.nextDay === 'normal') normal++;
    if (event.nextDay === 'continued') continued++;
    if (event.nextDay === 'reversed') reversed++;
    const window = leadHours(event);
    if (window === 0) direct++;
    if (window == null || window === 0) continue;
    lead.push(window);
    // A sample must arrive strictly before the confirmation *observation*.
    // Hold the source delay constant and vary the UTC hour of the first poll.
    const release = Date.parse(event.startAt) / 3_600_000 + delay;
    for (let phase = 0; phase < hours; phase++) {
      const wait = (phase - release % hours + hours) % hours;
      if (delay + wait < window) hits[phase]++;
    }
  }
  lead.sort((a, b) => a - b);
  const middle = Math.floor(lead.length / 2);
  const median = lead.length ? (lead[middle] + lead[Math.floor((lead.length - 1) / 2)]) / 2 : null;
  return {
    direct, upgraded: lead.length, median,
    unconfirmed: replay.episodes.length - lead.length - direct,
    minimum: Math.min(...hits), maximum: Math.max(...hits),
    normal, continued, reversed, paired: normal + continued + reversed,
  };
}

// Full-day scenario before manual use and monthly limits. The server's
// remainingRequests stays authoritative for actual requests today.
export function dailyCapacity(policy: Pick<Policy, 'dailyRequests' | 'gridHours'>, sharedLimit?: number) {
  const reserve = sharedLimit != null && sharedLimit >= 12 ? 2 : 0;
  const effective = Math.min(policy.dailyRequests, sharedLimit == null ? policy.dailyRequests : Math.max(0, sharedLimit - reserve));
  return { effective, reserve };
}
