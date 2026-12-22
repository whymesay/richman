import { expect, test } from '@playwright/test';
import type { Monitor } from '../src/research/contract';

const api = '**/api/v1/research/monitors';
const original: Monitor = {
  id: 'sys-intraday', name: '盘中市场巡检', period: 'intraday', trigger: 'interval', intervalMinutes: 240,
  revision: 1, enabled: true, notify: false, conditionId: null, probabilityOutcome: 'Yes', thresholdPp: 8,
  instruments: ['XNAS:QQQ'], prompt: null, thesisId: null, nextRunAt: '2026-12-02T00:38:00Z', nextRetryAt: null,
  retryCount: 0, lastError: null, lastRunAt: null, lastSuccessAt: null,
};

test('仅盘中计划可先预览，取消不改旧任务，明确保存后按新间隔显示', async ({ page }) => {
  await page.setViewportSize({ width: 360, height: 780 });
  let task = original;
  let saves = 0;
  await page.route(api, route => route.fulfill({ json: [task] }));
  await page.route(api + '/sys-intraday', route => {
    saves++;
    expect(route.request().method()).toBe('PUT');
    task = { ...task, ...route.request().postDataJSON() };
    return route.fulfill({ json: task });
  });
  await page.goto('/agents');
  await expect(page.getByText('固定间隔 · 全天 · 每 240 分钟')).toBeVisible();
  const open = page.getByRole('button', { name: '预览仅盘中执行' });
  await open.click();
  const schedule = page.getByRole('region', { name: '执行时间预览' });
  await expect(page.getByLabel('任务名称', { exact: true })).toBeFocused();
  await expect(page.getByLabel('触发方式')).toHaveValue('intraday');
  await expect(schedule).toContainText('从美股开盘起');
  await expect(schedule.getByRole('listitem')).toHaveCount(3);
  await expect(schedule.getByRole('listitem').first()).toContainText('ET');
  await expect(schedule.getByRole('listitem').first()).toContainText('UTC');
  await page.getByRole('button', { name: '取消草稿' }).click();
  expect(saves).toBe(0);
  await open.click();
  const interval = page.getByLabel('检查间隔（分钟）');
  await interval.fill('600');
  await expect(schedule).toContainText('15 至 390');
  await page.getByRole('button', { name: '保存任务' }).click();
  expect(saves).toBe(0);
  await interval.fill('45');
  await expect(schedule.getByRole('listitem')).toHaveCount(3);
  await expect.poll(() => page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(360);
  await page.getByRole('button', { name: '保存任务' }).click();
  await expect(page.getByText('美股盘中 · 每 45 分钟')).toBeVisible();
  await expect(open).toHaveCount(0);
  expect(saves).toBe(1);
  expect(task).toMatchObject({ trigger: 'intraday', period: 'intraday', revision: 1, notify: false, instruments: ['XNAS:QQQ'] });
});

test('时段和报告类型联动，预览失败可重试，保留人工填写和暂停偏好', async ({ page }) => {
  let failure = true;
  await page.route(api + '/schedule?*', route => {
    if (failure) return route.fulfill({ status: 503, json: {} });
    return route.fallback();
  });
  await page.goto('/agents');
  await page.getByRole('button', { name: '手动设置' }).click();
  await page.getByLabel('任务名称', { exact: true }).fill('开收盘验证');
  const schedule = page.getByRole('region', { name: '执行时间预览' });
  const trigger = page.getByLabel('触发方式');
  const period = page.getByLabel('报告类型');
  await trigger.selectOption('premarket');
  await expect(period).toHaveValue('premarket');
  await expect(schedule).toContainText('开盘前 30 分钟');
  await expect(schedule).toContainText('暂时无法预览');
  failure = false;
  await schedule.getByRole('button', { name: '重试预览' }).click();
  await expect(schedule.getByRole('listitem')).toHaveCount(3);
  await trigger.selectOption('close');
  await expect(period).toHaveValue('close');
  await expect(schedule).toContainText('收盘 20 分钟');
  await trigger.selectOption('intraday');
  await expect(period).toHaveValue('intraday');
  await page.getByLabel('检查间隔（分钟）').fill('35');
  await trigger.selectOption('weekly');
  await expect(period).toHaveValue('weekly');
  await expect(schedule).toContainText('每周最后一个交易日');
  await trigger.selectOption('interval');
  await expect(page.getByLabel('检查间隔（分钟）')).toHaveValue('35');
  await page.getByRole('checkbox', { name: '启用自动执行' }).uncheck();
  await expect(schedule).toContainText('保存后不会自动执行');
  await expect(page.getByLabel('任务名称', { exact: true })).toHaveValue('开收盘验证');
});

test('自然语言中的盘中检查保留间隔，预览与打开草稿都不会发起研究', async ({ page }) => {
  const actions: string[] = [];
  page.on('request', request => {
    if (request.method() === 'POST') actions.push(new URL(request.url()).pathname);
  });
  await page.goto('/agents');
  await page.getByLabel('希望系统追踪什么？').fill('美股盘中每 2 小时跟踪 MU');
  await page.getByRole('button', { name: '生成任务配置' }).click();
  await expect(page.getByLabel('触发方式')).toHaveValue('intraday');
  await expect(page.getByLabel('检查间隔（分钟）')).toHaveValue('120');
  await expect(page.getByRole('region', { name: '执行时间预览' }).getByRole('listitem')).toHaveCount(3);
  expect(actions).toEqual(['/api/v1/research/monitors/plan']);
});
