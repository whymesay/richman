import { useEffect, useRef, useState } from 'react';
import type { ReactNode } from 'react';
import { Plus, RotateCw } from 'lucide-react';
import { AssetIcon, instrumentNames } from '../shared/AssetIcon';
import { addDirectoryInstrument, searchDirectory } from './api';
import type { DirectoryResults, Instrument } from './contract';
import { instrumentMatch } from './instrumentSearch';
import './directory.css';

// Keep just-added symbols usable even before a loader refresh or a successful quote check.
export function useInstrumentCatalog(loaded: Instrument[]) {
  const [added, setAdded] = useState<Instrument[]>([]);
  function include(item: Instrument) {
    if (!loaded.some(row => row.id === item.id)) {
      setAdded(items => items.some(row => row.id === item.id) ? items : [...items, item]);
    }
  }
  const items = loaded.concat(added.filter(item => !loaded.some(row => row.id === item.id)));
  return [items, include] as const;
}

function queryFor(value: string, items: Instrument[]) {
  const term = value.trim().replace(/\s+/g, ' ');
  if (!term || items.some(item => instrumentMatch(item, term) === 'exact' || item.name.toLowerCase() === term.toLowerCase())) return '';
  if (/^[A-Za-z][A-Za-z0-9 .&':-]{0,79}$/.test(term)) return term;
  if (term.length < 2) return '';
  const matches = Object.entries(instrumentNames).filter(([symbol, name]) => !symbol.includes('/') && name.includes(term));
  return matches.length === 1 && !items.some(item => item.symbol === matches[0][0]) ? matches[0][0] : '';
}

interface LookupProps {
  value: string;
  items: Instrument[];
  onAdded: (item: Instrument) => void;
  action?: string;
  empty?: ReactNode;
  disabled?: boolean;
}

export function DirectoryLookup(props: LookupProps) {
  const query = queryFor(props.value, props.items);
  if (!query) return props.empty;
  return <ListingResults key={query} {...props} query={query} />;
}

function ListingResults({ value, query, onAdded, action = '添加并查看', empty, disabled }: LookupProps & { query: string }) {
  const [results, setResults] = useState<DirectoryResults | null>();
  const [pending, setPending] = useState<string>();
  const [problem, setProblem] = useState('');
  const [attempt, setAttempt] = useState(0);
  const write = useRef<AbortController | undefined>(undefined);
  useEffect(() => {
    const request = new AbortController();
    const timer = window.setTimeout(() => {
      searchDirectory(query, request.signal).then(data => {
        if (!request.signal.aborted) setResults(data);
      }).catch(() => {
        if (!request.signal.aborted) setResults(null);
      });
    }, 280);
    return () => {
      window.clearTimeout(timer);
      request.abort();
      write.current?.abort();
    };
  }, [query, attempt]);

  async function choose(item: Instrument) {
    if (pending || disabled) return;
    const request = new AbortController();
    write.current = request;
    setPending(item.id);
    setProblem('');
    try {
      const saved = await addDirectoryInstrument(item, request.signal);
      if (request.signal.aborted) return;
      if (saved.id !== item.id || saved.name !== item.name || saved.symbol !== item.symbol) {
        setProblem('目录信息已变化，请重新查找。');
        return;
      }
      onAdded(saved);
    } catch (error) {
      if (!request.signal.aborted) setProblem(error instanceof Response && [404, 409].includes(error.status)
        ? '这个标的的信息已变化，请重新查找。' : '暂时无法添加，请稍后重试。');
    } finally {
      if (!request.signal.aborted) setPending(undefined);
    }
  }

  function retry() {
    setResults(undefined);
    setProblem('');
    setAttempt(n => n + 1);
  }
  if (results === undefined) return <p role="status" className="directory-status">正在匹配美股与 ETF…</p>;
  if (results === null) return <p role="status" className="directory-status">美股目录暂不可用，本地标的仍可搜索。
    <button type="button" className="text-link" onClick={retry}><RotateCw size={13} aria-hidden="true" />重试</button>
  </p>;
  if (results.source === 'none') return empty;
  const matches = /[\u3400-\u9fff]/.test(value) ? results.matches.filter(item => item.symbol === query) : results.matches;
  if (!matches.length) return empty ? <p role="status" className="directory-status">没有匹配的标的。可输入股票代码或英文名称。</p> : null;
  return <section className="directory-lookup" aria-label="更多美股与 ETF">
    <div className="directory-source">
      <strong>更多美股与 ETF</strong>
      <small>Nasdaq Trader {results.asOf && <time dateTime={results.asOf}>{results.asOf.slice(0, 10)}</time>}</small>
    </div>
    {problem && <p role="alert" className="directory-status">{problem}
      <button className="text-link" type="button" onClick={retry}>重新查找</button>
    </p>}
    {matches.map(item => <button className="directory-option" key={item.id} type="button"
      onClick={() => void choose(item)} disabled={!!pending || disabled} aria-busy={pending === item.id}
      aria-label={`${action} ${item.symbol} · ${item.name} · ${item.mic}`}>
      <AssetIcon symbol={item.symbol} size={31} />
      <span className="directory-name"><span><strong>{item.symbol}</strong> {instrumentNames[item.symbol]}
        <small>{item.mic}</small></span><small>{item.name}</small></span>
      <span className="directory-action">
        <Plus size={14} aria-hidden="true" />{pending === item.id ? '添加中…' : action}
      </span>
    </button>)}
    <p className="directory-note">添加后保存在本地标的目录。可用行情取决于已启用的数据源。</p>
  </section>;
}
