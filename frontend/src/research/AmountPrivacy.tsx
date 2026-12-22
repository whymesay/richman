import { useSyncExternalStore } from 'react';
import { Eye, EyeOff } from 'lucide-react';
import { browserFlag } from '../shared/preferences';

const amounts = browserFlag('richman.dashboard.hideAmounts', false);

export function useHiddenAmounts() {
  return useSyncExternalStore(amounts.subscribe, amounts.snapshot);
}

export function AmountPrivacy({ scope }: { scope: string }) {
  const masked = useHiddenAmounts();
  const label = `${masked ? '显示' : '隐藏'}${scope}金额`;
  return <button type="button" className="icon-control" aria-label={label} title={label} onClick={() => {
    amounts.set(!masked);
  }}>
    {masked ? <EyeOff size={16} aria-hidden="true" /> : <Eye size={16} aria-hidden="true" />}
  </button>;
}
