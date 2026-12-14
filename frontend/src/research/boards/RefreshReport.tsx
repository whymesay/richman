import { RefreshCw } from 'lucide-react';
import { Feedback, useResearchAction } from '../ui';
import { refreshReport } from './api';

export function RefreshReport({ initial, compact }: { initial: boolean; compact?: boolean }) {
  const task = useResearchAction();
  return <>
    <button className={compact ? 'text-link' : 'research-primary'} type="button" disabled={task.busy} aria-busy={task.busy}
      onClick={() => void task.execute(async () => {
        await refreshReport();
        await task.refresh();
      }, '盘中报告已更新。')}>
      {!task.busy && <RefreshCw size={15} aria-hidden="true" />}{task.busy ? '正在研究…' : compact ? '更新研究与估值' : initial ? '生成盘中研究' : '更新盘中研究'}
    </button>
    <Feedback {...task} />
  </>;
}
