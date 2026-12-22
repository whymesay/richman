export type ArticleReference = { id: string; version: string };

export function newsArchivePath(reference?: ArticleReference, filters: { instrument?: string; q?: string } = {}) {
  const query = new URLSearchParams();
  if (filters.instrument) query.set('instrument', filters.instrument);
  if (filters.q) query.set('q', filters.q);
  if (reference) {
    query.set('id', reference.id);
    query.set('version', reference.version);
  }
  return query.size ? `/intelligence/news?${query}` : '/intelligence/news';
}
