import { expect, test } from '@playwright/test';

test('opens CPI from sources and preserves the UTC cutoff without inventing offline data', async ({ page }) => {
  await page.goto('/sources');
  await page.getByRole('button', { name: '同步 CPI 公告' }).click();
  await expect(page.getByText('离线模式下不联网同步。')).toBeVisible();
  await page.getByRole('link', { name: '前往 CPI 回放' }).click();
  await expect(page.getByRole('radio', { name: /CPI 公告/ })).toBeChecked();
  await page.getByLabel('CPI 指标').selectOption('core_yoy');
  await page.getByLabel('观察截止时间').fill('2025-09-11T12:29:59');
  const response = page.waitForResponse('**/api/v1/research/lab/cpi-study');
  await page.getByRole('button', { name: '运行 CPI 公告事件研究' }).click();
  const result = await response;
  expect(result.ok()).toBeTruthy();
  expect(result.request().postDataJSON()).toMatchObject({
    metric: 'core_yoy', mode: 'strict_archive', asOf: '2025-09-11T12:29:59Z',
  });
  const view = page.getByRole('region', { name: 'CPI 公告事件研究结果' });
  await expect(view).toContainText('截至所选时间没有可回放的公告');
  await expect(view).toContainText('2025-09-11 12:29:59 UTC');
  await expect(view).not.toContainText('NaN');
  await page.setViewportSize({ width: 390, height: 844 });
  await page.getByRole('link', { name: '查看各期限结果' }).click();
  await expect(view).toBeInViewport();
  await page.reload();
  await expect(page.getByLabel('CPI 指标')).toHaveValue('core_yoy');
  await expect(page.getByLabel('观察截止时间')).toHaveValue('2025-09-11T12:29:59');
});
