import { expect, test } from '@playwright/test';

test('自选卡片有独立标题，管理入口直接定位到关注标的', async ({ page }) => {
  await page.goto('/watchlist');
  const main = page.getByRole('main');
  const card = main.getByRole('article', { name: 'QQQ', exact: true });
  await expect(card.getByRole('heading', { name: 'QQQ', level: 2 })).toBeVisible();
  await main.getByRole('link', { name: '关注与日历', exact: true }).click();
  await expect(page).toHaveURL('/settings?section=subscriptions');
  await expect(main.getByRole('heading', { name: '关注标的', exact: true })).toBeVisible();
});

test('filters a watchlist, opens linked events and pre-fills the alert editor', async ({ page }) => {
  await page.goto('/watchlist');
  const main = page.getByRole('main');
  const card = main.getByRole('article', { name: 'MU', exact: true });
  await expect(card.getByRole('link', { name: 'MU', exact: true })).toHaveAttribute('href', '/stocks/XNAS%3AMU');
  await expect(card).toContainText('20 日量比');
  await expect(card).toContainText('RSI 14');
  await expect(card.locator('polyline')).toHaveCount(1);
  await main.getByRole('searchbox', { name: '筛选自选标的' }).fill('XNAS:MU');
  await expect(main.getByRole('article')).toHaveCount(1);
  await expect(page).toHaveURL(/q=XNAS%3AMU/);
  await page.reload();
  const event = card.locator('a[href^="/intelligence?"]');
  const title = await event.innerText();
  await event.click();
  await expect(page).toHaveURL(/instrument=XNAS%3AMU#event-/);
  await expect(main.getByRole('heading', { name: title, exact: true }).first()).toBeVisible();
  await page.goBack();
  await card.getByRole('link', { name: '设置提醒' }).click();
  await expect(page.getByLabel('提醒标的')).toHaveValue('XNAS:MU');
  await page.goBack();
  await page.setViewportSize({ width: 390, height: 844 });
  await expect(card).toBeVisible();
  await expect.poll(() => page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true);
});

test('adds and removes a custom watch without changing the default list', async ({ page }) => {
  await page.goto('/watchlist');
  const main = page.getByRole('main');
  await main.getByRole('button', { name: '添加关注' }).click();
  await main.getByRole('searchbox', { name: '搜索标的' }).fill('XNAS:AMD');
  await main.getByRole('button', { name: '验证并添加 AMD' }).click();
  const card = main.getByRole('article', { name: 'AMD', exact: true });
  await expect(card).toBeVisible();
  await page.reload();
  await card.getByRole('button', { name: '移除关注 AMD' }).click();
  await card.getByRole('button', { name: '确认移除' }).click();
  await expect(card).toHaveCount(0);
  await expect(main.getByRole('article', { name: 'MU', exact: true })).toBeVisible();
});

test('shows the daily digest on mobile and follows its report-specific evidence', async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 844 });
  await page.goto('/daily');
  const main = page.getByRole('main');
  for (const name of ['每日研究摘要', '隔夜变化', '隔夜事件', '持仓风险', '今日财报', '待验证判断', '下一步核对']) {
    await expect(main.getByRole('heading', { name, exact: true })).toBeVisible();
  }
  const report = await main.getByRole('link', { name: /原报告/ }).getAttribute('href');
  const table = main.getByRole('table', { name: '最近归档的隔夜变化' });
  const row = table.getByRole('row').filter({ hasText: 'QQQ' });
  await expect(row).toContainText('开盘缺口');
  await expect.poll(() => page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true);
  await row.getByRole('link', { name: /证据 1/ }).click();
  await expect(main.getByRole('link', { name: '查看原报告' })).toHaveAttribute('href', report!);
  await page.goBack();
  await main.getByRole('link', { name: '查看财报日历' }).click();
  await expect(page).toHaveURL(/\/earnings\?start=(\d{4}-\d{2}-\d{2})&end=\1$/);
});

test('checks the daily summary then opens a source and advanced filters on a narrow screen', async ({ page }) => {
  await page.setViewportSize({ width: 360, height: 800 });
  await page.goto('/daily');
  const summary = page.getByRole('region', { name: '隔夜概览' });
  await expect(summary).toContainText('美股开盘缺口');
  await expect(summary).toContainText('加密货币日涨跌');
  await expect(summary.getByRole('link', { name: '全部' })).toHaveAttribute('href', '/macro');
  await page.goto('/intelligence');
  const main = page.getByRole('main');
  await main.getByRole('combobox', { name: '标的', exact: true }).selectOption('XNAS:MU');
  await main.getByRole('button', { name: '应用筛选' }).click();
  await expect(page).toHaveURL(/instrument=XNAS%3AMU/);
  const event = main.locator('.event-entry').first();
  await expect(event.getByRole('link', { name: 'MU', exact: true })).toHaveAttribute('href', '/stocks/XNAS%3AMU');
  await event.getByText('影响逻辑与证据').click();
  await expect(event.getByText('后续验证')).toBeVisible();
  const details = main.getByRole('combobox', { name: '研究任务', exact: true });
  await expect(details).not.toBeVisible();
  await main.getByText('投资主题与研究任务').click();
  await expect(details).toBeVisible();
  await main.getByRole('button', { name: '近 7 天' }).click();
  await expect(main.getByLabel('开始日期', { exact: true })).toHaveValue(/^\d{4}-\d{2}-\d{2}$/);
  await expect(main.getByLabel('结束日期', { exact: true })).toHaveValue(/^\d{4}-\d{2}-\d{2}$/);
  await expect.poll(() => page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true);
});
