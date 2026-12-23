import { redirect } from 'react-router';
import type { ActionFunctionArgs } from 'react-router';
import { agentTaskPath, researchApi, taskAnswerPath, workspacePath, writeResearch } from '../api';
import type { AgentAutomationPolicy, AgentAutomationStatus, AgentProbeResult, AgentTaskResult, WorkspaceResult } from '../contract';

export const agentTaskEventsPath = (id: string) => `${researchApi}${agentTaskPath(id)}/events`;

export const cancelAgentTask = (id: string, signal?: AbortSignal) =>
  writeResearch<AgentTaskResult>(`${agentTaskPath(id)}/cancel`, undefined, 'POST', signal);

export async function retryAgentTask(id: string, adminToken = '', signal?: AbortSignal): Promise<AgentTaskResult> {
  const task = await writeResearch<AgentTaskResult>(`${agentTaskPath(id)}/retry`, undefined, 'POST', signal, false, adminToken);
  if (task.id !== id || task.status !== 'queued') throw new Error('agent_retry_failed');
  return task;
}

export const updateAgentAutomation = (policy: AgentAutomationPolicy, token: string, signal: AbortSignal) =>
  writeResearch<AgentAutomationStatus>('/agent/automation', policy, 'PUT', signal, true, token);
export const probeAgent = ({ policy, provider, model, reviewModel }: AgentAutomationStatus, token: string, signal: AbortSignal) =>
  writeResearch<AgentProbeResult>('/agent/probe', { policy, provider, model, reviewModel }, 'POST', signal, true, token);

export async function submitWorkspace({ request }: ActionFunctionArgs) {
  const form = await request.formData();
  const question = form.get('question');
  if (form.get('mode') === 'agent') {
    try {
      const priority = form.get('priority');
      const priorityValue = typeof priority === 'string' && priority.trim() ? Number(priority) : NaN;
      const task = await writeResearch<AgentTaskResult>('/agent/tasks', {
        question,
        ...(Number.isInteger(priorityValue) && priorityValue >= 0 && priorityValue <= 100 ? { priority: priorityValue } : {}),
        ...(form.get('template') === 'cross_asset' ? { template: 'cross_asset' } : {}),
      }, 'POST', request.signal);
      if (typeof task.id !== 'string' || !task.id.trim()) throw new Error('agent_task_missing_id');
      return redirect(taskAnswerPath(task.id));
    } catch (error) {
      return { problem: error instanceof Error && error.message === 'agent_unavailable'
        ? '请先配置兼容研究模型或可用的 Claude ACP 适配器。' : '未能确认任务是否已创建。请先查看自主分析队列，避免重复提交。' };
    }
  }
  try {
    const answer = await writeResearch<WorkspaceResult>(workspacePath, { question }, 'POST', request.signal);
    return redirect(`${workspacePath}/${encodeURIComponent(answer.id)}`);
  } catch (error) {
    return { problem: error instanceof Error && error.message === 'invalid_workspace_date_range'
      ? '请核对问题中的日期。信息截止日最晚为美东日期的昨天，日期区间的开始日期须早于或等于结束日期。'
      : '问答生成或保存失败，请重试。' };
  }
}
