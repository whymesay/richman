import { expect, test } from '@playwright/test';

test('keeps demo inputs locked and provides direct optional configuration links', async ({ page }) => {
  await page.goto('/sources');
  const routes = page.getByRole('region', { name: '数据源优先级' });
  await expect(routes).toContainText('样例模式');
  await expect(routes.getByRole('button', { name: /调整.*优先级/ })).toHaveCount(0);
  const optional = page.getByRole('region', { name: '可选 API' });
  await optional.getByRole('link', { name: /Alpha Vantage/ }).click();
  await expect(page).toHaveURL(/settings\?provider=alpha_vantage#api-credentials/);
  await expect(page.getByRole('combobox', { name: '供应商', exact: true })).toHaveValue('alpha_vantage');
  await expect(page.getByLabel('API Key', { exact: true })).toHaveValue('');
  const guide = page.getByRole('region', { name: 'Alpha Vantage 接入说明' });
  await expect(guide).toContainText('请勿输入真实密钥');
  await expect(guide).toContainText('美股复权日线需 Premium');
  await expect(guide.getByRole('link', { name: '官方说明' })).toHaveAttribute('href', 'https://www.alphavantage.co/documentation/#dailyadj');
});

test('shows effective provider order, clears switch drafts and never saves on selection', async ({ page }) => {
  await page.setViewportSize({ width: 320, height: 750 });
  const writes: string[] = [];
  page.on('request', request => {
    if (request.method() !== 'GET') writes.push(request.url());
  });
  await page.route('**/api/v1/research/settings', async route => {
    const response = await route.fetch();
    const settings = await response.json();
    settings.dataMode = 'live';
    settings.feedRoutes.equity = ['yfinance', 'alpaca', 'massive'];
    settings.feedChoices.equity = [...settings.feedRoutes.equity, 'finnhub'];
    await route.fulfill({ response, json: settings });
  });
  await page.goto('/settings?provider=alpaca#api-credentials');
  const select = page.getByRole('combobox', { name: '供应商', exact: true });
  const guide = page.getByRole('region', { name: 'Alpaca 接入说明' });
  await expect(guide).toContainText('有免费档');
  await expect(guide).toContainText('美股日线 · 第 2 顺位');
  await page.getByLabel('API Key ID', { exact: true }).fill('draft-fixture-key');
  await page.getByLabel('API Secret', { exact: true }).fill('draft-fixture-secret');
  await select.selectOption('finnhub');
  const finnhub = page.getByRole('region', { name: 'Finnhub 接入说明' });
  await expect(finnhub).toContainText('尚未加入调用顺序');
  await expect(page.getByLabel('API Key', { exact: true })).toHaveValue('');
  await select.selectOption('alpaca');
  await expect(page.getByLabel('API Key ID', { exact: true })).toHaveValue('');
  await expect(page.getByLabel('API Secret', { exact: true })).toHaveValue('');
  expect(writes).toEqual([]);
  expect(page.url()).not.toContain('draft-fixture');
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true);
});

test('changes the source order, restores defaults, and sends only source identifiers', async ({ page }) => {
  const changes: unknown[] = [];
  const defaults = ['yfinance', 'alpaca', 'massive'];
  let selected: string[] | null = null;
  await page.route('**/api/v1/research/settings', async route => {
    const response = await route.fetch();
    const settings = await response.json();
    settings.dataMode = 'live';
    settings.feedRoutes.equity = selected ?? defaults;
    settings.feedChoices.equity = [...defaults, 'alpha_vantage'];
    settings.feedOverrides = selected ? ['equity'] : [];
    await route.fulfill({ response, json: settings });
  });
  await page.route('**/api/v1/research/settings/feeds/equity', async route => {
    expect(route.request().method()).toBe('PUT');
    const body = route.request().postDataJSON();
    changes.push(body);
    selected = body.vendors;
    await route.fulfill({ status: 204 });
  });
  await page.goto('/sources');
  const edit = page.getByRole('button', { name: '调整美股日线优先级' });
  const dialog = page.getByRole('dialog', { name: '调整美股日线优先级' });
  const save = dialog.getByRole('button', { name: '保存顺序' });
  await edit.click();
  await dialog.getByRole('button', { name: '上移 Alpaca' }).click();
  await expect(dialog.getByRole('button', { name: '上移 Alpaca' })).toBeDisabled();
  await dialog.getByRole('button', { name: '移出 Yahoo Finance' }).click();
  await expect(save).toBeDisabled();
  await dialog.getByRole('button', { name: '只用公开来源' }).click();
  await expect(save).toBeEnabled();
  await save.click();
  await expect(dialog).toHaveCount(0);
  await edit.click();
  await dialog.getByRole('button', { name: '恢复默认' }).click();
  await expect(dialog).toHaveCount(0);
  expect(changes).toEqual([{ vendors: ['yfinance'], previous: null }, { vendors: null, previous: ['yfinance'] }]);
});
