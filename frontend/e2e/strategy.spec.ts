import { expect, test } from '@playwright/test';

test('compares strategy NAV with buy and hold and keeps the holdout separate', async ({ page }) => {
  await page.goto('/lab#historical-replay');
  const replay = page.getByRole('region', { name: '历史回放' });
  await replay.getByRole('combobox', { name: '标的', exact: true }).selectOption('XNAS:AAPL');
  await replay.getByLabel('样本内截止日（含当天）').fill('2026-06-01');
  await replay.getByLabel('回放费用（每边基点）').fill('3');
  await replay.getByRole('button', { name: '运行回测' }).click();
  const result = replay.getByRole('region', { name: '策略回测结果' });
  await expect(result.getByText(/样本内截至 2026-06-01/)).toBeVisible();
  const stats = result.getByRole('table', { name: '策略分段表现' });
  // Recomputed from the seeded demo closes, including fees on both entry and exit.
  await expect(stats.getByRole('row', { name: /^全期/ }).getByRole('cell').first()).toHaveText('40');
  await expect(stats.getByRole('row', { name: /^样本外/ }).getByRole('cell').first()).toHaveText('18');
  await expect(result.getByText(/18 笔依赖事后重建/)).toBeVisible();
  const curve = result.getByRole('slider', { name: '查看逐日策略与基准净值' });
  await expect(curve.locator('polyline')).toHaveCount(2);
  await expect(curve).toHaveAttribute('aria-valuetext', /2026-11-30.*策略净值 0.9532.*基准净值 1.2836/);
  await result.getByRole('button', { name: '样本外', exact: true }).click();
  await curve.press('Home');
  await expect(curve).toHaveAttribute('aria-valuetext', /2026-06-02.*策略净值 1.0000.*基准净值 0.9997/);
  await curve.press('ArrowRight');
  await expect(curve).toHaveAttribute('aria-valuetext', /2026-06-03/);
  await result.getByText('逐日净值与入场信号', { exact: true }).first().click();
  await expect(result.getByRole('table', { name: '逐日净值与入场信号' }).getByRole('rowheader').first()).toHaveText('2026-06-02');
  await replay.getByRole('combobox', { name: '策略信号范围' }).selectOption('true');
  await expect(result).toHaveCount(0);
  await replay.getByRole('button', { name: '运行回测' }).click();
  await expect(result.getByText(/缺少可在入场前确认的时点归档信号/)).toBeVisible();
  await expect(curve).toHaveCount(0);
  await expect(replay.getByRole('table', { name: '按信号归档口径统计' }).getByRole('row', { name: /^回溯/ })).toContainText('120');
});
