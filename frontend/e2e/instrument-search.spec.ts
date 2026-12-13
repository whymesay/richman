import { expect, test } from '@playwright/test';

test('retains an open search when the initial page finishes loading', async ({ page }) => {
  let release!: () => void;
  const ready = new Promise<void>((resolve) => { release = resolve; });
  await page.route('**/api/v1/research/macro*', async (route) => {
    await ready;
    await route.continue();
  });
  await page.goto('/macro');
  await page.getByRole('button', { name: '快速跳转' }).click();
  const jump = page.getByRole('dialog', { name: '快速跳转' });
  const input = jump.getByRole('searchbox');
  await input.fill('AAPL');
  await expect(jump.getByRole('button', { name: /AAPL Apple/ })).toBeVisible();
  release();
  await expect(page).toHaveTitle('宏观经济 · richman');
  await expect(input).toBeFocused();
  await expect(input).toHaveValue('AAPL');
});

test('opens exact instruments from anywhere, then follows a crypto indicator citation', async ({ page }) => {
  await page.goto('/screener');
  const main = page.getByRole('main');
  const search = main.getByRole('searchbox', { name: '搜索标的' });
  await search.fill('eth_usd');
  await expect(main.getByRole('rowheader').getByRole('link')).toHaveText(['ETH/USD']);
  await search.fill('btc usd');
  await expect(main.getByRole('rowheader').getByRole('link')).toHaveText(['BTC/USD']);
  await page.keyboard.press('Control+k');
  const jump = page.getByRole('dialog', { name: '快速跳转' });
  const input = jump.getByRole('searchbox');
  await input.fill('xnas:aapl');
  await expect(jump.getByRole('button', { name: /AAPL Apple/ })).toBeVisible();
  await input.press('Enter');
  await expect(page).toHaveURL('/stocks/XNAS%3AAAPL');
  await expect(page).toHaveTitle('AAPL · 行情研究 · richman');
  await page.getByRole('button', { name: /选择标的/ }).click();
  const picker = page.getByRole('combobox', { name: '搜索标的' });
  await picker.fill('XNAS:MU');
  await picker.press('Enter');
  await expect(page).toHaveURL('/stocks/XNAS%3AMU');

  await page.setViewportSize({ width: 390, height: 844 });
  await page.getByRole('button', { name: '快速跳转' }).click();
  await input.fill('BTCUSD');
  await expect(jump.getByRole('button', { name: /BTC\/USDT/ })).toBeVisible();
  await input.press('Enter');
  await expect(page).toHaveURL('/crypto/CRYPTO%3ABTC-USD');
  await expect(jump).toBeHidden();
  await expect(page).toHaveTitle('BTC/USD · 加密货币 · richman');
  await expect(main.getByText('相对成交量', { exact: true })).toBeVisible();
  await expect(main.getByText('1.00×', { exact: true })).toBeVisible();
  await main.getByRole('button', { name: '生成解读', exact: true }).click();
  const citation = main.getByRole('button', { name: /^RSI\(14\) · / });
  await citation.click();
  await expect(main.locator('#stock-indicator-rsi14')).toBeFocused();
  await main.getByRole('button', { name: /返回引用/ }).click();
  await expect(citation).toBeFocused();
  await main.getByRole('button', { name: '查看数据表' }).click();
  const table = main.getByRole('table', { name: /各交易日的日 K/ });
  await expect(table.getByRole('columnheader', { name: 'ATR(14)' })).toBeVisible();
});

test('keeps page search usable when the catalog fails and retries on reopen', async ({ page }) => {
  let attempts = 0;
  await page.route('**/api/v1/instruments', (route) => ++attempts === 1 ? route.fulfill({ status: 503 }) : route.continue());
  await page.goto('/macro');
  const trigger = page.getByRole('button', { name: '快速跳转' });
  const jump = page.getByRole('dialog', { name: '快速跳转' });
  const input = jump.getByRole('searchbox');
  await trigger.click();
  await input.fill('持仓');
  await expect(jump.getByRole('status')).toContainText('标的目录暂不可用');
  await expect(jump.getByRole('button', { name: '个人持仓' })).toBeVisible();
  await input.press('Escape');
  await trigger.click();
  await input.fill('NVIDIA');
  await expect(jump.getByRole('button', { name: /NVDA/ })).toBeVisible();
  expect(attempts).toBe(2);
});
