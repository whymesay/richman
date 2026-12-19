// Entrypoint inside the pinned fork. Richman owns the request, validators, quota and retries.
import { readFileSync } from 'node:fs';
import { parseRssDocument } from '../packages/backend/src/sources/rss.ts';
import type { SourceRow } from '../packages/backend/src/sources/types.ts';
import feeds from '../industry/sources.json' with { type: 'json' };

const source = feeds.sources.find(s => s.id === process.argv[2]);
if (!source) throw new Error('unknown financial source');
const feed = readFileSync(0, 'utf8');
if (feed.length > 1_500_000 || /<!(DOCTYPE|ENTITY)/i.test(feed)) throw new Error('unsupported feed');
const row: SourceRow = {
  ...source, kind: 'rss', participation_mode: 'editorial', uses: [],
  enabled: true, cursor: null, fail_count: 0,
};
const parsed = parseRssDocument(row, { url: source.config.feedUrl, text: () => feed },
  { configHash: '', responseUrl: source.config.feedUrl, etag: null, lastModified: null });
const items = parsed.candidates.slice(0, 100).map(c => ({
  title: c.title.slice(0, 420), url: c.url,
  published: c.publishedAt?.toISOString() ?? null,
  updated: c.sourceUpdatedAt?.toISOString() ?? null,
}));
process.stdout.write(JSON.stringify(items));
