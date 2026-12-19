import assert from 'node:assert/strict';
import { after, test } from 'node:test';
import { fileURLToPath } from 'node:url';
import { createServer } from 'vite';

const server = await createServer({
  root: fileURLToPath(new URL('../', import.meta.url)),
  server: { middlewareMode: true, hmr: false, watch: null, ws: false },
  optimizeDeps: { noDiscovery: true },
});
after(() => server.close());
const { syncPlans } = await server.ssrLoadModule('/src/research/claude/syncPlans.ts');

function source(provider, topicIds, maxRequests = 1, availability = 'ready') {
  return { provider, topicIds, minRequests: 1, maxRequests, refreshId: provider, availability };
}

test('keeps combinations with additional coverage, counts shared sources once, excludes ineligible actions', () => {
  const sources = [
    source('treasury', ['curve', 'realRates', 'macroBrief']),
    source('tips', ['realRates', 'macroBrief']),
    source('fred', ['inflation', 'macroBrief']),
    source('nvidia_ir', ['NVDA', 'NVDA.cash', 'NVDA.balance'], 2),
    source('etf', ['etf'], 1, 'cooldown'),
    source('sec', ['AAPL']), { ...source('fomc', ['policy']), refreshId: null },
  ];
  const plans = syncPlans(sources, 8);
  assert.deepEqual(plans.map(p => [p.maxRequests, p.ids.length]), [[1, 1], [2, 3], [3, 4], [4, 5], [5, 7]]);
  assert.deepEqual(plans[1].selected.map(s => s.provider), ['nvidia_ir']);
  assert.deepEqual(plans.at(-1).ids, ['curve', 'realRates', 'macroBrief', 'inflation', 'NVDA', 'NVDA.cash', 'NVDA.balance']);
  assert.deepEqual(syncPlans(sources, 2), plans.slice(0, 2));
  for (const limit of [null, 0, -1]) assert.deepEqual(syncPlans(sources, limit), []);
  assert.deepEqual(syncPlans([...sources, sources[0]], 5), []);
  assert.deepEqual(syncPlans([source('a', ['x']), source('b', ['x'])], 1), []);
  assert.deepEqual(syncPlans([source('a', ['x']), source('b', ['x'])], 2)[0].ids, ['x']);
});

test('matches an independent enumeration of topic subsets for overlapping origins and fallback costs', () => {
  let seed = 9;
  const random = () => (seed = (seed * 16807) % 2147483647) / 2147483647;
  for (let i = 0; i < 90; i++) {
    const ids = Array.from({ length: 8 }, (_, j) => 'topic' + j);
    const sources = Array.from({ length: 7 }, (_, j) =>
      source('origin' + j, ids.filter(() => random() < .35), random() < .6 ? 1 : 2));
    const required = ids.map(id => sources.filter(s => s.topicIds.includes(id))).filter(t => t.length);
    const optimal = new Map();
    function subsets(n, chosen, count) {
      if (n < required.length) {
        subsets(n + 1, chosen, count);
        subsets(n + 1, new Set([...chosen, ...required[n]]), count + 1);
        return;
      }
      const cost = [...chosen].reduce((v, s) => v + s.maxRequests, 0);
      optimal.set(cost, Math.max(count, optimal.get(cost) ?? 0));
    }
    subsets(0, new Set(), 0);
    const plans = syncPlans(sources, 14);
    let best = 0;
    for (let budget = 1; budget <= 14; budget++) {
      best = Math.max(best, optimal.get(budget) ?? 0);
      const plan = plans.filter(p => p.maxRequests <= budget).at(-1);
      assert.equal(plan?.ids.length ?? 0, best);
      if (plan) {
        assert.equal(plan.selected.reduce((v, s) => v + s.maxRequests, 0), plan.maxRequests);
        for (const id of plan.ids) assert(sources.filter(s => s.topicIds.includes(id)).every(s => plan.selected.includes(s)));
      }
    }
  }
});
