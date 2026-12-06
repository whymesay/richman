import { expect, test } from '@playwright/test';

test('generates a demo report and reopens its archived evidence', async ({ page }) => {
  await page.goto('/');
  const main = page.getByRole('main');
  await expect(main.getByRole('heading', { name: '市场总览', exact: true })).toBeVisible();
  await main.getByRole('button', { name: '盘后', exact: true }).click();
  await expect(main.getByRole('heading', { name: '暂无盘后报告' })).toBeVisible();
  await main.getByRole('button', { name: '生成研究', exact: true }).click();

  const headline = main.locator('#research-lead-title');
  await expect(headline).toBeVisible({ timeout: 15_000 });
  await expect(main.getByText('本地规则', { exact: true })).toBeVisible();
  const title = await headline.innerText();
  const citation = main.getByRole('list', { name: '主要市场观察' })
    .getByRole('link', { name: '证据 1 · QQQ 收盘价', exact: true });
  await citation.click();
  await expect(main.getByRole('heading', { name: '研究证据', exact: true })).toBeVisible();
  const evidenceUrl = page.url();
  await expect(page).toHaveURL(/\/history\/evidence\/[^/?]+\?reportId=[^&]+$/);
  const reportId = new URL(evidenceUrl).searchParams.get('reportId');
  const savedReportPath = `/history/${reportId}`;
  await expect(main.getByRole('link', { name: '查看原报告' })).toHaveAttribute('href', savedReportPath);
  await expect(main.getByRole('link', { name: 'QQQ 收盘价', exact: true })).toBeVisible();
  await expect(main.getByText(/^本地样例/)).toBeVisible();

  await main.getByRole('link', { name: '研究历史', exact: true }).click();
  await expect(main.getByRole('heading', { name: '已保存的报告' })).toBeVisible();
  const savedReport = main.getByRole('link', { name: title, exact: true });
  await expect(savedReport).toHaveAttribute('href', savedReportPath);
  await savedReport.click();
  await expect(main.getByRole('heading', { name: '盘后研究记录' })).toBeVisible();
  await expect(headline).toHaveText(title);
  await citation.click();
  await expect(page).toHaveURL(evidenceUrl);
  await expect(main.getByRole('link', { name: 'QQQ 收盘价', exact: true })).toBeVisible();

  await page.goto('/workspace');
  await main.getByLabel('研究问题').fill('MU 和 BTC 最近 30 天的相关性如何？');
  await main.getByRole('button', { name: '开始研究' }).click();
  await expect(page).toHaveURL(/\/workspace\/[a-f0-9]+$/);
  await main.getByRole('link', { name: /证据.*日收益相关性/ }).first().click();
  const drawer = page.getByRole('dialog', { name: '引用证据' });
  const samples = drawer.getByRole('table', { name: '计算使用的逐日收益' });
  await expect(samples.getByRole('columnheader', { name: 'XNAS:MU' })).toBeVisible();
  await expect(samples.getByRole('columnheader', { name: 'CRYPTO:BTC-USD' })).toBeVisible();
  await expect(samples.getByRole('row').nth(1)).toBeVisible();
  await expect(drawer.getByRole('link', { name: /查看完整精度数据/ })).toHaveAttribute('href', /\/api\/v1\/research\/evidence\/[a-f0-9]+$/);
});
