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

test('queries AlphaPilot on demand and exports raw history without changing market feeds', async ({ page }) => {
  await page.setViewportSize({ width: 360, height: 750 });
  const queries: string[] = [];
  await page.route('**/api/v1/research/settings', async route => {
    const response = await route.fetch();
    await route.fulfill({ response, json: { ...await response.json(), dataMode: 'live' } });
  });
  await page.route('**/api/v1/research/alphapilot/daily?*', async route => {
    const params = new URL(route.request().url()).searchParams;
    queries.push(params.toString());
    await route.fulfill({ json: {
      market: 'crypto', symbol: 'BTC', source: 'alphapilot', basis: 'perpetual', year: 2025,
      bars: [{ sessionDate: '2025-06-03', open: 11, high: 12, low: 10, close: 11.5, volume: null }],
    } });
  });
  await page.goto('/sources');
  await page.getByRole('combobox', { name: '市场', exact: true }).selectOption('crypto');
  await page.getByRole('combobox', { name: '年份', exact: true }).selectOption('2025');
  expect(queries).toEqual([]);
  await page.getByRole('button', { name: '查询日线' }).click();
  await expect(page.getByText('BTC · 美元永续合约 · UTC 日')).toBeVisible();
  expect(queries).toEqual(['market=crypto&symbol=BTC&year=2025']);
  await expect(page.getByRole('table', { name: 'BTC 历史日线' })).toContainText('11.5');
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true);
  const pending = page.waitForEvent('download');
  await page.getByRole('button', { name: '导出 CSV' }).click();
  const download = await pending;
  expect(download.suggestedFilename()).toBe('richman-alphapilot-crypto-BTC-2025-perpetual.csv');
  const stream = await download.createReadStream();
  expect((await stream.toArray()).join('')).toContain('alphapilot,crypto,BTC,perpetual,2025-06-03,11,12,10,11.5,');
});

test('keeps the index date when opening a filing and exports all available facts', async ({ page }) => {
  await page.setViewportSize({ width: 360, height: 780 });
  const day = '2025-06-03';
  await page.route('**/api/v1/research/settings', async route => {
    const response = await route.fetch();
    await route.fulfill({ response, json: { ...await response.json(), dataMode: 'live' } });
  });
  await page.route('**/api/v1/research/alphapilot/index-members?*', async route => {
    expect(new URL(route.request().url()).searchParams.toString()).toBe('index=nasdaq100&asOf=' + day);
    await route.fulfill({ json: {
      source: 'alphapilot', index: 'nasdaq100', asOf: day, coverageStart: '2016-01-04',
      members: [{ symbol: 'NVDA', since: '2016-01-04' }, { symbol: 'AMD', since: '2020-02-04' }],
    } });
  });
  await page.route('**/api/v1/research/alphapilot/financials?*', async route => {
    expect(new URL(route.request().url()).searchParams.toString()).toBe('symbol=NVDA&year=2025&asOf=' + day);
    await route.fulfill({ json: {
      source: 'alphapilot', symbol: 'NVDA', year: 2025, asOf: day + 'T23:59:59Z',
      filings: [{ cik: '0001045810', form: '10-Q', accession: '0001045810-25-000001', availableAt: '2025-05-28T21:10:00Z',
        facts: [
          { item: 'revenue', start: '2025-01-27', end: '2025-04-27', value: 123, unit: 'USD', span: 'Q' },
          { item: 'cash', start: null, end: '2025-04-27', value: 25, unit: 'USD', span: 'I' },
          { item: 'operating_cash_flow', start: '2025-01-27', end: '2025-04-27', value: -12, unit: 'USD', span: 'Q' },
        ] }],
    } });
  });
  await page.goto('/sources');
  await expect(page.getByRole('combobox', { name: '市场', exact: true }).locator('option')).toHaveCount(2);
  await page.getByRole('button', { name: '指数成分' }).click();
  await page.getByLabel('美股指数').selectOption('nasdaq100');
  await page.getByLabel('成分日期').fill(day);
  await page.getByRole('button', { name: '查询成分' }).click();
  await page.getByRole('searchbox', { name: '筛选成分代码' }).pressSequentially('nvd');
  await expect(page.getByRole('searchbox', { name: '筛选成分代码' })).toHaveValue('nvd');
  await expect(page.getByRole('link', { name: '查看 AMD 财报' })).toHaveCount(0);
  const indexDownload = page.waitForEvent('download');
  await page.getByRole('button', { name: '导出 1 条 CSV' }).click();
  const indexCsv = (await (await indexDownload).createReadStream().then(s => s.toArray())).join('');
  expect(indexCsv).toContain('alphapilot,nasdaq100,2025-06-03,NVDA,2016-01-04');
  expect(indexCsv).not.toContain('AMD');
  await page.getByRole('link', { name: '查看 NVDA 财报' }).click();
  const table = page.getByRole('table', { name: 'NVDA 财务报表' });
  await expect(table).toContainText('营业收入');
  await expect(table).toContainText('时点');
  await page.getByRole('combobox', { name: '报表', exact: true }).selectOption('现金流量表');
  await expect(table).toContainText('经营现金流');
  await expect(table).not.toContainText('营业收入');
  const factsDownload = page.waitForEvent('download');
  await page.getByRole('button', { name: /导出 CSV（全部/ }).click();
  const csv = (await (await factsDownload).createReadStream().then(s => s.toArray())).join('');
  expect(csv).toContain('revenue,2025-01-27,2025-04-27,Q,123,USD');
  expect(csv).toContain('cash,,2025-04-27,I,25,USD');
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true);
});
