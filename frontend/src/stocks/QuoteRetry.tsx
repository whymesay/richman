import { useState } from 'react';
import { RefreshCw } from 'lucide-react';
import type { CheckQuote, QuoteCheck } from './useInstrumentQuote';
import './quote-retry.css';

export function QuoteRetry({ symbol, retry }: { symbol: string; retry: CheckQuote }) {
  const [state, setState] = useState<'idle' | 'checking' | QuoteCheck>('idle');
  const busy = state === 'checking';
  return <span className="quote-retry">
    <button type="button" className="text-link" disabled={busy} aria-busy={busy} aria-label={`重试 ${symbol} 报价`}
      onClick={async () => {
        setState('checking');
        setState(await retry());
      }}>
      <RefreshCw size={13} aria-hidden="true" />{busy ? '查询中' : '重试报价'}
    </button>
    <span role="status">{state === 'failed' ? '查询失败' : state === 'empty' ? '暂无新报价' : state === 'received' ? '已收到报价' : ''}</span>
  </span>;
}
