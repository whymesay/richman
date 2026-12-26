import { readFile } from 'node:fs/promises';
import { expect, test } from '@playwright/test';
import type { Page } from '@playwright/test';

const path = '/stocks/research/validation';

async function fits(page: Page) {
  await page.evaluate(() => document.fonts.ready);
  const broken = await page.locator('html,.oos,.oos-card,.oos-controls,.oos-list,.oos-returns,.oos-split,.oos-kpis')
    .evaluateAll(nodes => nodes.filter(n => n.clientWidth && n.scrollWidth - n.clientWidth > 1)
      .map(n => [n.className, n.scrollWidth - n.clientWidth]));
  expect(broken).toEqual([]);
}

test('从综合判断进入固定样本外结果，切换独立样本和组合日期', async ({ page }) => {
  const writes: string[] = [];
  page.on('request', r => { if (r.method() === 'POST') writes.push(r.url()); });
  await page.goto('/stocks?view=judgment');
  await page.getByRole('link', { name: /样本外检验/ }).click();
  await expect(page).toHaveURL(path);
  await expect(page.getByRole('heading', { name: '20 日方向检验' })).toBeVisible();
  await expect(page.getByText(/真实数据归档/)).toBeVisible();
  const label = page.locator('.oos-kpis').first();
  const before = await label.innerText();
  await page.getByRole('link', { name: '预留公司' }).click();
  await expect(page).toHaveURL(path + '?group=unseen');
  await expect(label).not.toHaveText(before);
  await page.getByRole('link', { name: '已移出指数的公司' }).click();
  await expect(label).toBeVisible();
  await page.getByRole('link', { name: '全部样本外' }).click();
  const range = page.getByRole('slider', { name: '查看组合到期日' });
  await range.press('Home');
  await expect(range).toHaveAttribute('aria-valuetext', /^2022/);
  await range.press('End');
  await expect(range).toHaveAttribute('aria-valuetext', /^2026/);
  await page.getByText('查看取样、训练与数据缺口').click();
  await expect(page.getByText('2019 开发回放')).toBeVisible();
  expect(writes.filter(s => /judgment|sync|prices/.test(s))).toEqual([]);
  await fits(page);
});

test('看空记录按变更、未命中与年份筛选，导出与显示口径一致', async ({ page }) => {
  await page.goto(path + '?tab=bears');
  const table = page.locator('.oos-bears');
  await expect(table).toBeVisible();
  await page.getByLabel('哪一方看空').selectOption('added');
  await page.getByLabel('判断年份').selectOption('2022');
  // The frozen trial issued no short in 2022. Do not silently fall back to another year.
  await expect(page.getByText(/没有符合条件的记录/)).toBeVisible();
  await page.getByLabel('判断年份').selectOption('2024');
  await page.getByLabel('后续结果').selectOption('miss');
  await expect(page).toHaveURL(/result=miss/);
  await expect(table).toBeVisible();
  const download = page.waitForEvent('download');
  await page.getByRole('button', { name: /导出 .* 条 CSV/ }).click();
  const file = await download;
  const data = (await readFile(await file.path(), 'utf8')).trim().split(/\r?\n/);
  expect(data.length).toBeGreaterThan(1);
  for (const row of data.slice(1)) {
    const cols = row.split(',');
    expect(cols[1]).toMatch(/^2024-/);
    expect(cols[4]).not.toBe('看空');
    expect(cols[5]).toBe('看空');
    expect(Number(cols[7])).toBeGreaterThanOrEqual(0);
    expect(cols[10]).toMatch(/^https:\/\/www\.sec\.gov\/Archives\/edgar/);
  }
  await page.getByRole('searchbox', { name: '按股票或公司搜索' }).fill('NOMATCHINGCOMPANY');
  await expect(page.getByText(/没有符合条件的记录/)).toBeVisible();
  await page.getByRole('button', { name: '清空筛选' }).click();
  await expect(table).toBeVisible();
  await fits(page);
});

test('检验与实验股票列表在窄屏保留依据、筛选和申报链接', async ({ page }) => {
  for (const width of [320, 390, 768, 1024, 1440]) {
    await page.setViewportSize({ width, height: 900 });
    await page.goto(path);
    await expect(page.locator('.oos-kpis')).toBeVisible();
    await fits(page);
    await page.getByRole('link', { name: '股票样本' }).click();
    await expect(page.locator('.oos-stocks')).toBeVisible();
    await page.getByText('财报、估值与分数来源').first().click();
    await expect(page.locator('.oos-stocks details[open] a')).toHaveAttribute('href', /^https:\/\/www\.sec\.gov\//);
    await fits(page);
    await page.getByRole('link', { name: '看空复盘' }).click();
    await expect(page.locator('.oos-bears')).toBeVisible();
    await fits(page);
  }
});

test('做空净回报、成本、原规则看空与方向相反可以独立复核', async ({ page }) => {
  await page.goto(path);
  await page.getByRole('link', { name: /最大单笔亏损/ }).click();
  await expect(page.locator('.oos-bears')).toContainText('-40.88%');
  await page.getByRole('button', { name: '清空筛选' }).click();
  await page.getByLabel('后续结果').selectOption('costs');
  await expect(page.locator('.oos-bears tbody tr')).toHaveCount(3);
  await expect(page.locator('.oos-bears tbody')).toContainText('成本');
  await page.getByRole('link', { name: '股票样本' }).click();
  await page.getByRole('button', { name: '原规则看空 17' }).click();
  await expect(page.getByText('筛选到 17 家公司')).toBeVisible();
  await page.getByRole('button', { name: '多空相反 13' }).click();
  await expect(page.locator('.oos-stocks tbody tr')).toHaveCount(13);
  await expect(page.getByText(/归档时尚未到期/)).toBeVisible();
  await page.getByRole('button', { name: '实验看空 0' }).click();
  await expect(page.getByText(/没有符合条件的记录/)).toBeVisible();
});

test('中盘股复核隔离主样本、保留方法选择和申报凭据', async ({ page }) => {
  await page.goto(path);
  await page.getByRole('link', { name: '查看中盘股复核 →' }).click();
  await expect(page).toHaveURL(path + '?tab=external');
  await expect(page.getByRole('heading', { name: '换一批公司，固定看空次数' })).toBeVisible();
  await expect(page.getByRole('button', { name: '导出 471 家覆盖清单' })).toBeVisible();
  await expect(page.locator('.oos-transfer-cases tbody tr').first().getByRole('link')).toHaveAttribute('href', /^https:\/\/www\.sec\.gov\//);
  await page.getByLabel('中盘股看空方法').selectOption('fixed');
  await page.getByLabel('中盘股后续结果').selectOption('miss');
  await expect(page).toHaveURL(/method=fixed&result=miss/);
  await page.reload();
  await expect(page.getByLabel('中盘股看空方法')).toHaveValue('fixed');
  await expect(page.locator('.oos-transfer-cases')).toBeVisible();
  for (const width of [320, 390, 900, 1440]) {
    await page.setViewportSize({ width, height: 900 });
    await fits(page);
  }
});

test('从多空分歧股票查看所有同类样本，不混入本股历史', async ({ page }) => {
  await page.goto(path + '?tab=pool&kind=opposite');
  await page.getByRole('link', { name: /全池同类判断中下跌 179 \/ 424/ }).first().click();
  await expect(page.getByLabel('哪一方看空')).toHaveValue('oldVsBull');
  await expect(page.getByRole('button', { name: '导出 424 条 CSV' })).toBeVisible();
  await expect(page.locator('.oos-bears tbody tr').first()).toContainText('看空');
  await expect(page.locator('.oos-bears tbody tr').first()).toContainText('看多');
});
