import type { ReactNode } from 'react';
import { Link } from 'react-router';
import { UtcTime } from '../../shared/display';
import { usd } from '../claude/CostLedger';
import { studyTopic } from '../claude/topics';
import { radarLink, radarPath } from './api';
import type { Dashboard, Mission } from './contract';

export const failureLabels: Record<NonNullable<Mission['failureStage']>, string> = {
  offline: '本机网关未连接',
  structure: '研判格式或必填字段不符合要求',
  prose: '定性研判中含有数字、金额符号或链接',
  citations: '引用与本次证据或跟踪条件不符',
  response: '模型返回内容未通过校验',
  timeout: '模型响应超时',
  gateway: '模型服务未能完成请求',
  budget: '已达到设置的费用上限',
  interrupted: '任务中断，未收到最终结果',
};

interface Task {
  key: string;
  title: string;
  eventId: string;
  status: string;
  detail: ReactNode;
  time?: string | null;
  order: number;
}

function tasks(data: Dashboard, active: Mission[], paused: boolean, localOnly: boolean): Task[] {
  const now = Date.parse(data.now);
  const queue = paused ? '自动化暂停' : data.usage?.gatewayReachable === false ? '等网关恢复'
    : localOnly ? '模型暂停' : '等待研判';
  const rows: Task[] = [];
  const ids = new Set<string>();
  for (const m of active) {
    ids.add(m.eventId);
    const row = { key: m.reportId, eventId: m.eventId, title: m.title };
    if (m.state === 'running') {
      const step = m.progress?.at(-1);
      rows.push({ ...row, status: '正在取证', order: 0,
        detail: step ? studyTopic(step.topic) + (step.outcome === 'pending' ? ' · 查询中' : ' · 已收到工具回执') : '已启动，等待工具请求' });
    } else if (m.state === 'changed') {
      const later = m.reviewAfter && Date.parse(m.reviewAfter) > now;
      rows.push({ ...row, order: 1, status: !paused && !localOnly && data.usage?.gatewayReachable !== false ? later ? '等复核时间' : '等待复核' : queue,
        detail: later ? '最早复核' : m.crossWatch?.receivedAt && !m.crossWatch.consumed ? '第二跟踪条件已触发'
          : m.sourceRequest?.receivedAt ? '申请的资料已到达' : '已发现新一期变化',
        time: later ? m.reviewAfter : null });
    } else {
      const pending = [m.sourceRequest, ...(m.alsoWaiting ?? [])].flatMap(item => item && !item.receivedAt ? [item] : []);
      if (m.crossWatch && !m.crossWatch.consumed) {
        pending.push({ topic: m.crossWatch.topic, sourceName: '第二条件 · ' + studyTopic(m.crossWatch.topic),
          dueAt: m.crossWatch.dueAt, receivedAt: null });
      }
      const first = [...pending.map(r => ({ time: r.dueAt, source: r.sourceName })),
        { time: m.nextCheck, source: m.sourceName || studyTopic(m.watchTopic) }]
        .sort((a, b) => (a.time || '~').localeCompare(b.time || '~'))[0];
      const at = first.time;
      const source = first.source + (pending.length > 1 ? ' · 共 ' + pending.length + ' 项待补' : '');
      rows.push({ ...row, order: 3, status: paused ? '已暂停' : '等新数据',
        detail: source + (paused || !at ? '' : Date.parse(at) > now ? ' · 最早可查' : ' · 已到可查时间'),
        time: !paused && at && Date.parse(at) > now ? at : null });
    }
  }
  for (const e of data.events) {
    if (ids.has(e.id) || e.closedAt || Date.parse(e.validUntil) <= now || e.lead.level !== 'priority') continue;
    const row = { key: e.id, eventId: e.id, title: e.lead.title };
    if (['pending', 'offline', 'cooldown', 'quota', 'budget', 'disabled'].includes(e.modelState)) {
      rows.push({ ...row, status: e.modelState === 'cooldown' ? '同类冷却' : queue,
        order: 2, detail: '仍符合条件时可启动 · 预警到期', time: e.validUntil });
    } else if (e.modelState === 'failed') {
      const failed = data.missions.find(m => m.eventId === e.id && m.state === 'failed');
      const track = data.tracking?.items.find(t => t.id === e.id);
      const waiting = track?.steps.find(s => s.state === 'waiting');
      rows.push({ ...row, order: 4, status: '研判失败', detail: <>
        {failed ? failureLabels[failed.failureStage ?? 'response'] + ' · ' + usd(failed.estimatedUsd) : '无有效报告'}
        {waiting && <Link className="signal-link" to={radarPath + '?view=review&track=' + e.id}>
          本地继续核查 · {waiting.question}</Link>}
      </> });
    }
  }
  return rows.sort((a, b) => a.order - b.order || (a.time ?? '').localeCompare(b.time ?? ''));
}

export function AgentPlan({ data, active, paused, localOnly }: {
  data: Dashboard; active: Mission[]; paused: boolean; localOnly: boolean;
}) {
  const plan = tasks(data, active, paused, localOnly);
  if (!plan.length) return null;
  return <section aria-label="研究进度" className="agent-plan">
    <h3>研究进度</h3>
    <ul>{plan.map(row => <li key={row.key} data-failed={row.order === 4}>
      <span>{row.status}</span>
      <Link to={radarLink(row.eventId)} className="signal-link">{row.title}</Link>
      <div>{row.detail}{row.time && <> <UtcTime value={row.time} /></>}</div>
    </li>)}</ul>
    <p>可查时间由数据源更新规则决定。模型只在证据满足条件时启动，失败的同一份证据不自动重投。</p>
  </section>;
}
