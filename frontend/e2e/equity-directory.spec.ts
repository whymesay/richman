import { expect, test } from '@playwright/test';
import type { Page } from '@playwright/test';
import type { Instrument } from '../src/stocks/contract';

const directory = '**/api/v1/instruments/directory';
const stock: Instrument = {
  id: 'XNYS:TSM', symbol: 'TSM', name: 'Taiwan Semiconductor Manufacturing Company Ltd.',
  mic: 'XNYS', currency: 'USD', timezone: 'America/New_York', assetClass: 'equity', base: null, quote: null,
};
const fund = { ...stock, id: 'ARCX:TSME', symbol: 'TSME', mic: 'ARCX', name: 'Small-Mid Cap Example ETF' };
const selected = { instrumentId: stock.id, name: stock.name };
const result = { source: 'nasdaq_trader', asOf: '2026-12-11T23:02:00Z', matches: [stock, fund] };

async function provideCatalog(page: Page) {
  const writes: Record<string, unknown>[] = [];
  const reads: string[] = [];
  await page.route('**/api/v1/instruments', async route => {
    const response = await route.fetch();
    const data = await response.json();
    if (writes.length) data.push(stock);
    await route.fulfill({ response, json: data });
  });
  await page.route(directory + '?*', route => {
    reads.push(new URL(route.request().url()).search);
    return route.fulfill({ json: result });
  });
  await page.route(directory, route => {
    writes.push(route.request().postDataJSON());
    return route.fulfill({ json: stock });
  });
  return { reads, writes };
}

test('resolves Chinese aliases exactly and only saves after explicit selection', async ({ page }) => {
  const { reads, writes } = await provideCatalog(page);
  await page.route('**/api/v1/instruments/XNYS%3ATSM/overview', async route => {
    const data = await (await page.request.get('/api/v1/instruments/XNAS%3AMU/overview')).json();
    await route.fulfill({ json: { ...data, instrument: stock } });
  });
  await page.route('**/api/v1/instruments/XNYS%3ATSM/quote', route => route.fulfill({ body: 'null', contentType: 'application/json' }));
  await page.routeWebSocket('**/api/v1/live/instruments/XNYS%3ATSM', () => {});
  await page.goto('/stocks/XNAS%3AAAPL');
  await expect(page.getByRole('button', { name: /选择标的 AAPL/ })).toBeVisible();
  await page.getByRole('button', { name: '快速跳转' }).click();
  const jump = page.getByRole('dialog', { name: '快速跳转' });
  const input = jump.getByRole('searchbox');
  await input.fill('台积电');
  const add = jump.getByRole('button', { name: /添加并查看 TSM ·/ });
  await expect(add).toBeVisible();
  await expect(jump.getByRole('button', { name: /添加并查看/ })).toHaveCount(1);
  expect(reads).toEqual(['?q=TSM']);
  await input.press('Enter');
  await expect(add).toBeFocused();
  expect(writes).toEqual([]);
  await add.press('Enter');
  await expect(page).toHaveURL('/stocks/XNYS%3ATSM');
  await expect(page.getByRole('button', { name: /选择标的 TSM/ })).toBeVisible();
  expect(writes).toEqual([selected]);
  await page.getByRole('button', { name: '快速跳转' }).click();
  await input.fill('tsm');
  await expect(jump.getByRole('button', { name: /TSM Taiwan Semiconductor/ })).toBeVisible();
  await expect(jump.getByRole('button', { name: /添加并查看/ })).toHaveCount(0);
});

test('uses a new listing in the holding draft without persisting amounts or losing typed values', async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 844 });
  const { writes } = await provideCatalog(page);
  const portfolioWrites: string[] = [];
  page.on('request', request => {
    if (request.method() !== 'GET' && request.url().includes('/api/v1/research/portfolio')) portfolioWrites.push(request.url());
  });
  await page.goto('/portfolio');
  const editor = page.getByRole('region', { name: '录入或编辑持仓' });
  await editor.getByLabel('持有数量').fill('2.5');
  await editor.getByLabel('单位成本').fill('210.4');
  await editor.getByRole('button', { name: '查找标的' }).click();
  const dialog = page.getByRole('dialog', { name: '选择标的' });
  await dialog.getByRole('combobox').fill('TSM');
  await expect(dialog.getByRole('button', { name: /添加并选用/ })).toHaveCount(2);
  await dialog.getByRole('button', { name: /添加并选用 TSM ·/ }).click();
  await expect(dialog).toBeHidden();
  await expect(editor.getByRole('combobox', { name: '标的', exact: true })).toHaveValue('XNYS:TSM');
  await expect(editor.getByText(/526.00 USD/)).toBeVisible();
  await expect(editor.getByLabel('持有数量')).toHaveValue('2.5');
  expect(writes).toEqual([selected]);
  expect(portfolioWrites).toEqual([]);
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBeTruthy();
});

test('keeps a saved symbol available to retry when the first attempt to follow has no fresh data', async ({ page }) => {
  const { writes } = await provideCatalog(page);
  const attempts: unknown[] = [];
  await page.route('**/api/v1/research/settings/watchlist', route => {
    attempts.push(route.request().postDataJSON());
    return route.fulfill({ status: 503, json: { detail: 'market_source_unavailable' } });
  });
  await page.goto('/watchlist');
  const main = page.getByRole('main');
  await main.getByRole('button', { name: '添加关注' }).click();
  await main.getByRole('searchbox', { name: '搜索标的' }).fill('TSM');
  await main.getByRole('button', { name: /添加并关注 TSM ·/ }).click();
  const retry = main.getByRole('button', { name: '验证并添加 TSM', exact: true });
  await expect(retry).toBeEnabled();
  await retry.click();
  await expect.poll(() => attempts.length).toBe(2);
  expect(attempts).toEqual([{ instrumentId: stock.id }, { instrumentId: stock.id }]);
  expect(writes).toEqual([selected]);
});

test('rejects a changed listing and keeps local search usable after a failed directory request', async ({ page }) => {
  let online = false;
  await page.route(directory + '?*', route => online ? route.fulfill({ json: result }) : route.fulfill({ status: 503 }));
  await page.route(directory, route => route.fulfill({ status: 409, json: { detail: 'instrument_listing_changed' } }));
  await page.goto('/macro');
  await page.getByRole('button', { name: '快速跳转' }).click();
  const dialog = page.getByRole('dialog', { name: '快速跳转' });
  const input = dialog.getByRole('searchbox');
  await input.fill('TSM');
  await expect(dialog.getByRole('status')).toContainText('美股目录暂不可用');
  online = true;
  await dialog.getByRole('button', { name: '重试' }).click();
  await dialog.getByRole('button', { name: /添加并查看 TSM ·/ }).click();
  await expect(dialog.getByRole('alert')).toContainText('标的的信息已变化');
  await input.fill('苹果');
  await expect(dialog.getByRole('button', { name: /AAPL Apple/ })).toBeVisible();
  await expect(dialog.getByRole('region', { name: '更多美股与 ETF' })).toHaveCount(0);
  await expect(page).toHaveURL('/macro');
});
