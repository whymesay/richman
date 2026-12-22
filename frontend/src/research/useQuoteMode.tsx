import { usePageRefresh } from '../shared/pageRefresh';
import { Notice } from '../shared/surfaces';
import { readQuoteMode } from './api';

type Mode = Awaited<ReturnType<typeof readQuoteMode>> | null;

// A failed check cannot switch a verified live view into demo mode. On an
// unconfirmed first load, keep the saved data visible without starting a stream.
export function useQuoteMode(initial: Mode, enabled = true) {
  const check = usePageRefresh(initial, (_, signal) => readQuoteMode(signal),
    data => !enabled ? 0 : data ? 60_000 : 10_000);
  const notice = enabled && (!check.data || check.failed) && (
    <Notice tone="warning" announce="polite" className="page-refresh-notice">
      <span>{check.data ? '行情设置刷新失败，沿用上次确认的模式。' : '暂时无法确认行情设置，仅显示已保存的数据。'}</span>
      <button type="button" className="text-link" disabled={check.retrying || check.paused} onClick={check.retry}>
        {check.retrying ? '正在重试…' : '重新读取行情设置'}
      </button>
    </Notice>
  );
  return { live: enabled && check.data?.dataMode === 'live', notice };
}
