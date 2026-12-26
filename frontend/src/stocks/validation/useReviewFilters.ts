import { useLayoutEffect, useRef } from 'react';
import { useSearchParams } from 'react-router';

const defaults: Record<string, string> = {
  group: 'full', method: 'ranked', which: 'candidate', kind: 'all', result: 'all', page: '1',
};

export function useReviewFilters(tab: 'pool' | 'bears' | 'external' | 'breadth') {
  const [query, setQuery] = useSearchParams();
  // Two fast actions, e.g. clear followed by changing the outcome, can run
  // before a deferred route update commits. Compose against the pending URL.
  const latest = useRef(query);
  useLayoutEffect(() => { latest.current = query; }, [query]);
  function submit(next: URLSearchParams, replace: boolean) {
    latest.current = next;
    setQuery(next, { replace, preventScrollReset: true, flushSync: true });
  }
  function change(key: string, value: string) {
    const next = new URLSearchParams(latest.current);
    if (key !== 'page') next.delete('page');
    if (key === 'q') next.delete('exact');
    if (tab === 'breadth' && key === 'day') next.delete('year');
    if (tab === 'pool' && next.get('group') === 'former') next.delete('group');
    if (value && value !== defaults[key]) next.set(key, value);
    else next.delete(key);
    submit(next, key === 'q');
  }
  function clear() {
    const next = new URLSearchParams({ tab });
    const panel = latest.current.get('panel');
    if (tab === 'breadth' && panel) next.set('panel', panel);
    const view = latest.current.get('view');
    if (tab === 'breadth' && panel === 'replication' && (view === 'cases' || view === 'waiting')) next.set('view', view);
    submit(next, false);
  }
  return { query, change, clear };
}
