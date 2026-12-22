import { useEffect, useState } from 'react';
import { Link } from 'react-router';
import { UtcTime } from '../shared/display';
import { previewSchedule } from './api';
import type { MonitorSchedule, Trigger } from './contract';

const et = new Intl.DateTimeFormat('zh-CN', {
  timeZone: 'America/New_York', month: '2-digit', day: '2-digit', hour: '2-digit', minute: '2-digit', hourCycle: 'h23',
});
const note = {
  premarket: '开盘前 30 分钟执行。错过盘前窗口会自动跳过。',
  intraday: '从美股开盘起按间隔检查。遇提前收盘即停止，休市日顺延。',
  close: '美股收盘 20 分钟后执行，等待当天日线发布。',
  weekly: '每周最后一个交易日收盘 25 分钟后执行。',
  interval: '全天按间隔执行，含休市日。只关注美股交易时段可选「美股盘中」。',
  signal: '全天按间隔检查，有新研究信号时生成报告。',
};

export function MonitorPreview({ trigger, minutes, enabled }: {
  trigger: Exclude<Trigger, 'probability'>; minutes: number; enabled: boolean;
}) {
  const [attempt, retry] = useState(0);
  const [schedule, setSchedule] = useState<MonitorSchedule | null>();
  const limit = trigger === 'intraday' ? 390 : 10080;
  const valid = Number.isInteger(minutes) && minutes >= 15 && minutes <= limit;
  useEffect(() => {
    if (!valid) return;
    const request = new AbortController();
    const timer = window.setTimeout(() => {
      previewSchedule(trigger, minutes, AbortSignal.any([request.signal, AbortSignal.timeout(6000)]))
        .then(result => { if (!request.signal.aborted) setSchedule(result); })
        .catch(() => { if (!request.signal.aborted) setSchedule(null); });
    }, 180);
    return () => { request.abort(); window.clearTimeout(timer); };
  }, [attempt, trigger, minutes, valid]);

  return <section aria-label="执行时间预览" className="monitor-preview">
    <p>{note[trigger]}</p>
    {!valid ? <p role="status">检查间隔应为 15 至 {limit} 的整数。</p>
      : schedule === null ? <p role="status">暂时无法预览执行时间。
        <button type="button" className="text-link" onClick={() => { setSchedule(undefined); retry(n => n + 1); }}>重试预览</button></p>
      : !schedule ? <p role="status">正在核对执行时间…</p>
      : <>
        <div>按当前时间试算 · 未来三次检查</div>
        <ol>{schedule.upcoming.map(stamp => <li key={stamp}>
          <time dateTime={stamp}>{et.format(new Date(stamp))} ET</time><UtcTime value={stamp} />
        </li>)}</ol>
        {!enabled ? <p>此任务已暂停，保存后不会自动执行。</p> : !schedule.automatic &&
          <p>后台调度已暂停。可在<Link className="text-link" to="/settings?section=features">系统设置 · 功能开关</Link>开启后台自动研究。</p>}
      </>}
  </section>;
}
