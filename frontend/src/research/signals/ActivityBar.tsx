import { Link } from 'react-router';
import { studyLink } from './api';
import { studyTopic } from '../claude/topics';
import { tools, sourceState } from '../claude/AgentEvidence';
import { Clock3 } from 'lucide-react';
import { UtcTime } from '../../shared/display';
import type { Dashboard, ScanActivity } from './contract';

const sources: Record<string, string> = {
  ok: '采集成功', unchanged: '无变化', limited: '限流', failed: '采集失败', regressed: '未接纳旧数据',
  skipped: '未发起请求', superseded: '已有更新',
};
const models: Record<string, string> = {
  ready: '已生成研判', failed: '研判失败', cached: '复用原研判', pending: '研判排队中', disabled: '模型未启用',
  offline: '网关未连接，已排队', budget: '预算不足', quota: '今日次数已用完', invalid: '证据待核对',
};
const issues: Record<string, string> = { refresh: '采集异常', screen: '筛选异常', desktop: '系统通知异常' };

export function overdue(d: Dashboard) {
  return d.enabled && !d.policy.paused && !d.running && !!d.nextScan
    && Date.parse(d.now) - Date.parse(d.nextScan) > 90_000;
}

function Upcoming({ log }: { log: ScanActivity }) {
  switch (log.nextReason) {
    case 'paused': return <>已暂停自动化</>;
    case 'running': return <>正在检查到期任务</>;
    case 'cache': return <>仅使用本地缓存 · 自动采集额度为零</>;
    case 'limit': return <>可用额度已用完或预留，下一次核对额度 <UtcTime value={log.eligibleAt} /></>;
    case 'tomorrow': return <>今天暂无可安排的下载，下一次核对额度 <UtcTime value={log.eligibleAt} /></>;
    case 'ready': return <>已到期 · {log.nextSource}，等待本地扫描</>;
    case 'waiting': return <>下次可采集 · {log.nextSource} · <UtcTime value={log.eligibleAt} seconds /></>;
  }
}

export function ActivityBar({ data, log }: { data: Dashboard; log: ScanActivity }) {
  const late = overdue(data);
  const current = data.running && data.missions?.find(row => row.state === 'running' && row.mode === 'automatic');
  const step = current && current.progress?.at(-1);
  return <>
    {current && <div className="signal-progress" role="status">
      <Link to={studyLink(current.eventId)}>Agent 查证中 · {current.title} →</Link>
      {step ? <span>第 {current.progress.length} 步 · {tools[step.tool]} · {studyTopic(step.topic)} · {
        step.outcome === 'pending' ? '查询中' : sourceState[step.outcome]}
        {step.observations > 0 && ' · ' + step.observations + ' 项观测'}</span> : <span>已启动，等待首次取证</span>}
      <span>最近动作 <UtcTime value={step ? step.at : current.startedAt} seconds /></span>
    </div>}
    <details className="signal-activity" data-late={late}>
      <summary>
        <span><Clock3 size={14} aria-hidden />
          {late ? '扫描已延迟，请检查本机服务' : data.lastScan ? <>上次扫描 <UtcTime value={data.lastScan} seconds /></> : '等待首次扫描'}
        </span>
        <span><Upcoming log={log} /></span>
        <strong>运行记录{log.issues > 0 && ' · ' + log.issues + ' 次异常'}</strong>
      </summary>
      <div className="activity-content">
        <p>最近 1 小时扫描 {log.lastHour} 次，最近 24 小时已记录 {log.scans} 次。
          {log.since && <>首条记录 <UtcTime value={log.since} seconds />。</>}
          {data.nextScan && !data.running && !data.policy.paused && !late && <>下次扫描最早 <UtcTime value={data.nextScan} seconds />。</>}
        </p>
        <p>本地扫描约每分钟一次。外部下载受信源时点和额度限制。仅有新重点证据且预算允许时才会发起新研判。下列记录仅列出最近六次采集、研判或异常。</p>
        {log.recent.length ? <ol>{log.recent.map(row => <li key={row.completed}>
          <UtcTime value={row.completed} seconds />
          <span>{[row.source, row.outcome && (sources[row.outcome] ?? '已检查'),
            row.model && (models[row.model] ?? '已检查模型队列'),
            row.issue && (issues[row.issue] ?? '运行异常')].filter(Boolean).join(' · ')}</span>
        </li>)}</ol> : <p>记录期内暂无采集、研判或异常。</p>}
      </div>
    </details>
  </>;
}
