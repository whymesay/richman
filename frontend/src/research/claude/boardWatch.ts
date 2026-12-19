import { useEffect, useState } from 'react';
import type { BoardTopic } from './contract';

const key = 'richman.public-board.watch.v1';
type Marks = Map<string, { version: string | null; checked: number }>;

function read(): Marks {
  const data: unknown = JSON.parse(localStorage.getItem(key) ?? '{}');
  if (!data || typeof data !== 'object' || Array.isArray(data)) return new Map();
  const marks: Marks = new Map();
  for (const [name, entry] of Object.entries(data)) {
    const { version, checked } = entry !== null && typeof entry === 'object'
      ? entry : { version: entry, checked: 0 };
    if (/^[a-zA-Z]{1,24}(?:\.(?:cash|balance))?$/.test(name)
      && Number.isSafeInteger(checked) && checked >= 0
      && (version === null || typeof version === 'string' && /^[a-f0-9]{64}$/.test(version))) {
      marks.set(name, { version, checked });
    }
  }
  return marks;
}

function initial() {
  try { return { marks: read(), saved: true }; }
  catch { return { marks: new Map() as Marks, saved: false }; }
}

export function useBoardWatch(asOf: string) {
  const checked = Date.parse(asOf);
  const [{ marks, saved }, update] = useState(initial);
  useEffect(() => {
    function sync(event: StorageEvent) {
      if (event.key === key || event.key === null) update(initial());
    }
    window.addEventListener('storage', sync);
    return () => window.removeEventListener('storage', sync);
  }, []);

  function save(row: BoardTopic, remove = false) {
    let next = new Map(marks);
    if (saved) {
      try { next = read(); } catch { /* Keep temporary choices when storage is unavailable. */ }
    }
    if (remove) next.delete(row.id);
    else if ((next.get(row.id)?.checked ?? 0) > checked) {
      update({ marks: next, saved });
      return;
    } else next.set(row.id, { version: row.evidenceVersion, checked });
    try {
      if (next.size) localStorage.setItem(key, JSON.stringify(Object.fromEntries(next)));
      else localStorage.removeItem(key);
      update({ marks: next, saved: true });
    } catch { update({ marks: next, saved: false }); }
  }
  function status(row: BoardTopic) {
    const mark = marks.get(row.id);
    if (!mark || mark.version === row.evidenceVersion) return null;
    if (mark.checked > checked) return '页面较旧，请重读归档';
    if (!row.evidenceVersion) return '暂缺可比证据';
    return mark.version === null ? '已有可用证据' : '关注后证据有变';
  }
  return { marks, saved, save, status, canMark: (row: BoardTopic) => (marks.get(row.id)?.checked ?? 0) <= checked };
}
