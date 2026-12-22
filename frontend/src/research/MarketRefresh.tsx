import { useEffect, useState } from 'react';
import { Check, RefreshCw } from 'lucide-react';
import type { Refresh } from '../shared/pageRefresh';
import { useQuoteChecks } from './DashboardQuote';

export function MarketRefresh({ refresh, action, subject, className = 'secondary-button', iconOnly, disabled }: {
  refresh: Refresh; action: string; subject: string; className?: string; iconOnly?: boolean; disabled?: boolean;
}) {
  const checks = useQuoteChecks();
  const [checking, setChecking] = useState(false);
  const [result, setResult] = useState<{ failed: number; message: string }>();
  const busy = checking || refresh.retrying;
  useEffect(() => {
    if (!result) return;
    const timer = window.setTimeout(() => setResult(undefined), 6000);
    return () => window.clearTimeout(timer);
  }, [result]);

  async function check() {
    if (busy || disabled || refresh.paused) return;
    setResult(undefined);
    setChecking(true);
    // The archive and its visible feeds can recover independently. Never launch a report here.
    const [archive, ...prices] = await Promise.all([refresh.retry(), ...checks.map(read => read())]);
    const failed = prices.filter(result => result === 'failed').length;
    const empty = prices.filter(result => result === 'empty').length;
    if (archive || failed) setResult({ failed, message: failed ? failed + ' 项行情查询失败，保留可用数据。'
      : prices.length ? `已核对${subject}，已查询 ${prices.length} 项行情。` + (empty ? `${empty} 项暂无新报价。` : '')
        : `已重新读取${subject}。` });
    setChecking(false);
  }

  const Icon = result && !result.failed ? Check : RefreshCw;
  return <>
    <button type="button" className={className} disabled={busy || disabled || refresh.paused}
      aria-label={action} aria-busy={busy} title={result?.message ??
        (checks.length ? `重新读取${subject}与最新报价，不生成研究报告` : `重新读取${subject}`)}
      onClick={() => void check()}>
      <Icon size={15} aria-hidden="true" />{!iconOnly && (busy ? '正在核对…' : action)}
    </button>
    {result && <span className={result.failed ? 'market-refresh-error' : 'sr-only'} role="status">{result.message}</span>}
  </>;
}
