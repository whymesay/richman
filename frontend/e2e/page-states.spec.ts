import { expect, test } from '@playwright/test';

const marketsApi = '**/api/v1/prediction-markets';

test('shows a skeleton during slow navigation and then renders the empty result', async ({ page }) => {
  await page.emulateMedia({ reducedMotion: 'reduce' });
  let release = () => {};
  const responseReady = new Promise<void>((resolve) => { release = resolve; });
  await page.route(marketsApi, async (route) => {
    await responseReady;
    await route.fulfill({ json: [] });
  });
  await page.goto('/macro');
  const main = page.getByRole('main');
  const overview = main.getByRole('heading', { name: '宏观经济', exact: true });
  await expect(overview).toBeVisible();
  try {
    await page.getByRole('navigation', { name: '终端导航' }).getByRole('link', { name: 'Polymarket' }).click();
    await expect(main.getByRole('status')).toHaveText('正在加载预测市场…');
    const dividerIsVisible = await page.locator('.terminal-bar').evaluate((header) => {
      const { left, width, bottom } = header.getBoundingClientRect();
      return document.elementFromPoint(left + width / 2, bottom - 1) === header;
    });
    expect(dividerIsVisible).toBe(true);
    await expect(overview).toBeHidden();
    const skeleton = main.locator('.ui-skeleton');
    await expect(skeleton).toBeVisible();
    await expect(skeleton).toHaveAttribute('aria-hidden', 'true');
    expect(await skeleton.evaluate((element) => element.getAnimations({ subtree: true }).length)).toBe(0);
  } finally {
    release();
  }
  await expect(main.getByRole('heading', { name: '暂无二元市场' })).toBeVisible();
  await expect(main.getByText('正在加载预测市场…')).toHaveCount(0);
});

test('keeps retry focus after a failed retry and restores the page after success', async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 844 });
  let attempts = 0;
  let release = () => {};
  const responseReady = new Promise<void>((resolve) => { release = resolve; });
  await page.route(marketsApi, async (route) => {
    attempts += 1;
    if (attempts === 2) await responseReady;
    if (attempts <= 2) await route.fulfill({ status: 503, json: { detail: 'prediction_markets_unavailable' } });
    else await route.fulfill({ json: [] });
  });
  await page.goto('/prediction-markets');
  const errorHeading = page.getByRole('heading', { name: '无法加载市场列表' });
  const retry = page.getByRole('button', { name: '重试', exact: true });
  await expect(errorHeading).toBeVisible();
  try {
    await retry.click();
    const pending = page.getByRole('button', { name: '正在重试…' });
    await expect(pending).toBeDisabled();
    await expect(pending).toHaveAttribute('aria-busy', 'true');
    await pending.press('Enter');
  } finally {
    release();
  }
  await expect(errorHeading).toBeVisible();
  await expect(retry).toBeFocused();
  await retry.press('Enter');
  await expect(page.getByRole('heading', { name: 'Polymarket 预测市场' })).toBeFocused();
  await expect(page.getByRole('heading', { name: '暂无二元市场' })).toBeVisible();
  expect(attempts).toBe(3);
});

for (const [chunk, path, heading] of [
  ['StocksPage', '/stocks/XNAS%3AAAPL', 'AAPL'],
  ['WatchlistPage', '/watchlist?q=QQQ', '自选看板'],
  ['MarketList', '/prediction-markets', 'Polymarket 预测市场'],
]) {
  test(`版本更新后 ${chunk} 的旧文件失效时可在原网址恢复，不自动重载`, async ({ page }) => {
    let missing = true;
    let documents = 0;
    page.on('request', request => { if (request.resourceType() === 'document') documents += 1; });
    await page.route(`**/assets/${chunk}-*.js`, route => {
      return missing ? route.fulfill({ status: 404, body: '' }) : route.continue();
    });
    await page.goto(path);
    const failure = page.getByRole('heading', { name: '页面文件未能加载' });
    await expect(failure).toBeVisible();
    await expect(page.getByRole('navigation', { name: '终端导航' })).toBeVisible();
    expect(documents).toBe(1);
    missing = false;
    const before = page.url();
    await page.getByRole('button', { name: '重新加载此页' }).click();
    await expect(page.getByRole('heading', { name: heading, exact: true }).first()).toBeVisible();
    await expect(page).toHaveURL(before);
    expect(documents).toBe(2);
  });
}
