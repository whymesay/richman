import { readPreference } from '../shared/preferences';

export const views = { market: '市场总览', wealth: '财务总览', portfolio: '持仓总览' };
export type Priority = keyof typeof views;
export const priorityKey = 'richman.dashboard.priority';

export function viewPriority(value: string | null): Priority | undefined {
  return value && Object.hasOwn(views, value) ? value as Priority : undefined;
}

export function savedPriority(): Priority {
  return viewPriority(readPreference(priorityKey)) ?? 'market';
}
