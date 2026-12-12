import { expect, test } from '@playwright/test';
import type { QualityReport } from '../src/research/quality/contract';

test('switches quality windows and opens the original report with archived demo observations', async ({ page }) => {
  await page.goto('/quality');
  await expect(page.getByRole('heading', { level: 1, name: '数据质量' })).toBeVisible();
  const groups = page.getByRole('group', { name: '统计窗口' });
  await expect(groups.getByRole('button', { name: '7 天' })).toHaveAttribute('aria-pressed', 'true');
  const next = page.waitForResponse((response) => response.url().endsWith('/research/quality?days=30') && response.ok());
  await groups.getByRole('button', { name: '30 天' }).click();
  const view: QualityReport = await (await next).json();
  await expect(page).toHaveURL(/quality\?days=30$/);
  expect(view.days).toBe(30);
  const sample = view.providers.find((row) => row.mode === 'demo')!;
  expect(sample.timedCount).toBeGreaterThan(0);
  await expect(page.getByRole('heading', { name: '离线样例' })).toBeVisible();
  const history = page.getByRole('table', { name: '内置行情与新闻最近观测' });
  await expect(history).toBeVisible();
  const citation = history.getByRole('link', { name: '查看报告' }).first();
  await expect(citation).toHaveAttribute('href', `/history/${sample.recent[0].reportId}`);
  await page.setViewportSize({ width: 390, height: 844 });
  await expect.poll(() => page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true);
  await citation.click();
  await expect(page).toHaveURL(new RegExp('/history/' + sample.recent[0].reportId + '$'));
});

test('separates legacy untimed failures from successful observations and recovers an empty window', async ({ page }) => {
  const stamp = '2026-12-07T16:00:00Z';
  const failure = { reportId: 'r1', createdAt: stamp, scope: 'archive', target: null, status: 'unavailable',
    elapsedMs: null, reason: 'unknown' } as const;
  const example: QualityReport = {
    days: 7, startAt: stamp, endAt: '2026-12-14T16:00:00Z', reportCount: 1, legacyCount: 1, excludedCount: 2,
    providers: [{ source: 'fred', mode: 'live', total: 4, fresh: 2, stale: 1, empty: 0, unavailable: 1,
      successRate: .5, timedCount: 0, meanMs: null, p95Ms: null, lastFailure: failure, recent: [failure] }],
  };
  await page.route('**/api/v1/research/quality?*', (route) => {
    const empty = new URL(route.request().url()).searchParams.get('days') === '1';
    return route.fulfill({ json: empty ? { ...example, days: 1, legacyCount: 0, reportCount: 0, providers: [] } : example });
  });
  await page.goto('/quality?days=1');
  await expect(page.getByText('当前窗口暂无来源观测')).toBeVisible();
  await page.getByRole('button', { name: '7 天' }).click();
  await expect(page.getByText('窗口中有 1 份旧报告', { exact: false })).toBeVisible();
  const row = page.locator('.quality-source summary');
  await expect(row).toContainText('50.00%');
  await expect(row).toContainText('未记录具体原因');
  await expect(row).toContainText('未计时');
  await expect(page.getByRole('link', { name: '查看最近失败报告' })).toHaveAttribute('href', '/history/r1');
});
