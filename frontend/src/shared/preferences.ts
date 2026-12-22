export function readPreference(key: string) {
  try { return localStorage.getItem(key); } catch { return null; }
}

export function remember(key: string, value: string) {
  try { localStorage.setItem(key, value); } catch { /* In-memory preferences remain available. */ }
}

/** Synchronize local controls across mounted views and other tabs, even when storage is blocked here. */
export function browserFlag(key: string, fallback: boolean, onChange?: (value: boolean) => void) {
  const listeners = new Set<() => void>();
  const read = () => readPreference(key) === String(!fallback) ? !fallback : fallback;
  let value = read();
  let memoryOnly = false;
  function update(next: boolean) {
    if (next === value) return;
    value = next;
    onChange?.(value);
    for (const listener of listeners) listener();
  }
  function sync(event: StorageEvent) {
    if (event.key !== null && event.key !== key) return;
    memoryOnly = false;
    update(read());
  }
  function subscribe(listener: () => void) {
    if (!listeners.size) {
      if (!memoryOnly) update(read());
      window.addEventListener('storage', sync);
    }
    listeners.add(listener);
    return () => {
      listeners.delete(listener);
      if (!listeners.size) window.removeEventListener('storage', sync);
    };
  }
  function set(next: boolean) {
    remember(key, String(next));
    memoryOnly = readPreference(key) !== String(next);
    update(next);
  }
  return { subscribe, snapshot: () => value, set };
}
