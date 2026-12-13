import { RefreshCw } from 'lucide-react';
import { Feedback, useResearchAction } from '../ui';
import { refreshReport } from './api';

export function RefreshReport({ initial }: { initial: boolean }) {
  const task = useResearchAction();
  return <>
    <button className="research-primary" type="button" disabled={task.busy} aria-busy={task.busy}
      onClick={() => void task.execute(async () => {
        await refreshReport();
        await task.refresh();
      }, '盘中报告已更新。')}>
      {!task.busy && <RefreshCw size={15} aria-hidden="true" />}{task.busy ? '正在研究…' : initial ? '生成盘中研究' : '更新盘中研究'}
    </button>
    <Feedback {...task} />
  </>;
}
