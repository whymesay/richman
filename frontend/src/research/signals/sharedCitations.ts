import type { PublicFact } from '../claude/contract';
import type { Dashboard, RadarEvent } from './contract';

function key(f: PublicFact) {
  return JSON.stringify([f.source, f.label, f.basis, f.unit, f.start, f.date, f.filed, f.value, f.url]);
}

function cited(event: RadarEvent, now: string) {
  const result = event.result;
  const packet = event.lead.packet;
  const facts = new Map<string, { fact: PublicFact; ref: string }>();
  if (!result || !packet || packet.demo || event.closedAt || !(Date.parse(event.openedAt) <= Date.parse(now)
      && Date.parse(now) < Date.parse(event.validUntil) && Date.parse(result.createdAt) <= Date.parse(now))) return facts;
  const agent = result.agent;
  const refs = new Set([...Object.values(result.reading).flatMap(r => r.refs), ...agent?.comparison.refs ?? []]);
  const excluded = new Set(agent?.steps.filter(s => ['sensitivity', 'precedents'].includes(s.tool)).flatMap(s => s.refs));
  for (const ref of refs) {
    if (!/^[EX][1-9]\d*$/.test(ref) || excluded.has(ref)) continue;
    const fact = ref.startsWith('E') ? packet.facts[Number(ref.slice(1)) - 1]
      : agent?.evidence.find(e => e.ref === ref)?.fact;
    if (!fact || fact.date > now.slice(0, 10) || (fact.filed && fact.filed > now.slice(0, 10))) continue;
    const id = key(fact);
    if (!facts.has(id) || agent?.watchRef === ref) facts.set(id, { fact, ref });
  }
  return facts;
}

export function sharedCitations(data: Dashboard, event: RadarEvent, pathKey: string) {
  if (data.demo) return [];
  const local = cited(event, data.now);
  if (!local.size) return [];
  const events = new Map(data.events.map(e => [e.id, e]));
  return (data.paths ?? []).filter(p => p.key !== pathKey).flatMap(path => path.events.flatMap(id => {
    const other = events.get(id);
    if (!other || id === event.id || other.result?.id === event.result?.id) return [];
    const overlap = [...cited(other, data.now)].flatMap(([id, row]) => {
      const match = local.get(id);
      return match ? [{ ...match, otherRef: row.ref }] : [];
    });
    return overlap.length ? [{ path, other, overlap }] : [];
  })).sort((a, b) => b.overlap.length - a.overlap.length);
}
