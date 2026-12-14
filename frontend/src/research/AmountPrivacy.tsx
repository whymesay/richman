import { useSyncExternalStore } from 'react';
import { Eye, EyeOff } from 'lucide-react';
import { readPreference, remember } from '../shared/preferences';

const key = 'richman.dashboard.hideAmounts';
const changes = new EventTarget();
let hidden = readPreference(key) === 'true';

function subscribe(notify: () => void) {
  const current = readPreference(key);
  if (current !== null) hidden = current === 'true';
  function sync(event: StorageEvent) {
    if (event.key === null || event.key === key) {
      hidden = readPreference(key) === 'true';
      notify();
    }
  }
  window.addEventListener('storage', sync);
  changes.addEventListener('change', notify);
  return () => {
    window.removeEventListener('storage', sync);
    changes.removeEventListener('change', notify);
  };
}

export function useHiddenAmounts() {
  return useSyncExternalStore(subscribe, () => hidden);
}

export function AmountPrivacy({ scope }: { scope: string }) {
  const masked = useHiddenAmounts();
  const label = `${masked ? '显示' : '隐藏'}${scope}金额`;
  return <button type="button" className="icon-control" aria-label={label} title={label} onClick={() => {
    hidden = !hidden;
    remember(key, String(hidden));
    changes.dispatchEvent(new Event('change'));
  }}>
    {masked ? <EyeOff size={16} aria-hidden="true" /> : <Eye size={16} aria-hidden="true" />}
  </button>;
}
