import { expect, test } from '@playwright/test';

test('filters and sorts archived daylines, then opens the cited snapshot', async ({ page }) => {
  await page.goto('/screener');
  const main = page.getByRole('main');
  const table = main.getByRole('table', { name: '归档日线指标' });
  const search = main.getByRole('searchbox', { name: '搜索标的' });
  const asset = main.getByRole('combobox', { name: '资产类别' });
  const relative = table.getByRole('columnheader', { name: /20 期相对收益/ });
  const qqq = table.getByRole('row', { name: /QQQ/ });
  const symbols = table.getByRole('rowheader').getByRole('link');
  await expect(main.getByRole('heading', { name: '标的筛选' })).toBeVisible();
  await expect(relative).toHaveAttribute('aria-sort', 'descending');

  await asset.selectOption('equity');
  await expect(page).toHaveURL(/asset=equity/);
  await expect(table.getByRole('link', { name: 'ETH/USD', exact: true })).toHaveCount(0);
  const descendingOrder = await symbols.allTextContents();
  expect(descendingOrder.indexOf('QQQ')).toBeLessThan(descendingOrder.indexOf('SPY'));
  await relative.getByRole('button').click();
  await expect(relative).toHaveAttribute('aria-sort', 'ascending');
  const ascendingOrder = await symbols.allTextContents();
  expect(ascendingOrder.indexOf('QQQ')).toBeLessThan(ascendingOrder.indexOf('SPY'));

  await search.fill('XNAS:QQQ');
  await expect(page).toHaveURL(/q=XNAS%3AQQQ/);
  await expect(symbols).toHaveCount(1);
  await expect(qqq.getByText('本地样例')).toBeVisible();
  await expect(qqq.getByRole('link', { name: 'QQQ' })).toHaveAttribute('href', '/stocks/XNAS%3AQQQ');
  const reportPath = await main.getByRole('link', { name: '查看原报告' }).getAttribute('href');
  expect(reportPath).toMatch(/^\/history\//);
  await qqq.getByRole('link', { name: '证据 1' }).click();
  await expect(main.getByRole('heading', { name: '研究证据' })).toBeVisible();
  await expect(main.getByRole('link', { name: '查看原报告' })).toHaveAttribute('href', reportPath!);
  await page.goBack();
  await expect(search).toHaveValue('XNAS:QQQ');
  await expect(symbols).toHaveCount(1);
});

test('keeps keyboard focus visible beside the pinned symbol column', async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 844 });
  await page.goto('/screener');
  const viewport = page.getByRole('region', { name: '归档日线指标' });
  await expect(viewport).toHaveAttribute('data-overflow', 'start');
  const headers = viewport.getByRole('button', { name: /^按.+排序$/ });
  await expect(headers).toHaveCount(8);
  const buttons = await headers.all();
  await viewport.focus();

  const tabOrder = [
    ...buttons.map((button) => ({ button, key: 'Tab' })),
    ...buttons.slice(0, -1).reverse().map((button) => ({ button, key: 'Shift+Tab' })),
  ];
  for (const { button, key } of tabOrder) {
    await page.keyboard.press(key);
    await expect(button).toBeFocused();
    await expect.poll(() => button.evaluate((element) => {
      const { left, right } = element.getBoundingClientRect();
      const pinned = element.closest('tr')!.firstElementChild!.getBoundingClientRect();
      const frame = element.closest('.ui-table-viewport')!.getBoundingClientRect();
      return left >= pinned.right && right <= frame.right;
    })).toBe(true);
  }
});

test('combines filters without refetching and keeps unavailable values distinct from negative ones', async ({ page, request }) => {
  const data = await (await request.get('/api/v1/research/screener')).json();
  const row = data.rows[0];
  data.rows = [
    { ...row, symbol: 'A', instrumentId: 'XNAS:A', assetClass: 'equity', status: 'fresh', aboveSma50: true, relative20Pp: 2, return1Pct: 3 },
    { ...row, symbol: 'B', instrumentId: 'XNAS:B', assetClass: 'equity', status: 'stale', aboveSma50: false, relative20Pp: -1, return1Pct: -1 },
    { ...row, symbol: 'C', instrumentId: 'XNAS:C', assetClass: 'equity', status: 'unavailable', aboveSma50: null, relative20Pp: null, return1Pct: null },
    { ...row, symbol: 'D', instrumentId: 'XNAS:D', assetClass: 'equity', status: 'fresh', aboveSma50: false, relative20Pp: 0, return1Pct: 0 },
  ];
  let reads = 0;
  await page.route('**/api/v1/research/screener', (route) => {
    reads++;
    return route.fulfill({ json: data });
  });
  await page.goto('/screener?sort=rsi14&direction=asc');
  const table = page.getByRole('table', { name: '归档日线指标' });
  const symbols = table.getByRole('rowheader').getByRole('link');
  const status = page.getByRole('combobox', { name: '数据时效' });
  const trend = page.getByRole('combobox', { name: 'SMA50 趋势' });
  const relative = page.getByRole('combobox', { name: '20 期相对收益' });
  await expect(page.getByText('缺失 1', { exact: true })).toBeVisible();
  await expect(table.getByRole('rowheader', { name: /已过期/ })).toContainText('B');
  await expect(table.getByRole('rowheader', { name: /暂不可用/ })).toContainText('C');
  await trend.selectOption('below');
  await expect(symbols).toHaveText(['B', 'D']);
  await relative.selectOption('behind');
  await expect(symbols).toHaveText(['B']);
  await status.selectOption('fresh');
  await expect(page.getByRole('heading', { name: '没有匹配的标的' })).toBeVisible();
  await status.selectOption('stale');
  await expect(page).toHaveURL(/trend=below&relative=behind&status=stale/);
  expect(reads).toBe(1);
  await page.reload();
  await expect(symbols).toHaveText(['B']);
  await page.getByRole('button', { name: '清除筛选' }).click();
  await expect(symbols).toHaveCount(4);
  await expect(page).toHaveURL(/screener\?sort=rsi14&direction=asc$/);
  await relative.selectOption('flat');
  await expect(symbols).toHaveText(['D']);
  await relative.selectOption('missing');
  await expect(symbols).toHaveText(['C']);
  expect(reads).toBe(2);
});

test('returns to the same citation in a horizontally scrolled mobile table', async ({ page, request }) => {
  const snapshot = await (await request.get('/api/v1/research/screener')).json();
  await page.route('**/api/v1/research/screener', (route) => route.fulfill({ json: snapshot }));
  await page.setViewportSize({ width: 390, height: 640 });
  await page.goto('/screener');
  const viewport = page.getByRole('region', { name: '归档日线指标' });
  const citation = viewport.getByRole('row').last().getByRole('link', { name: '证据 1' });
  await citation.scrollIntoViewIfNeeded();
  const before = await viewport.evaluate((element) => [window.scrollY, element.scrollLeft]);
  expect(before[0]).toBeGreaterThan(0);
  expect(before[1]).toBeGreaterThan(0);
  await citation.click();
  await expect(page.getByRole('heading', { name: '研究证据' })).toBeVisible();
  await page.goBack();
  await expect(citation).toBeFocused();
  await expect(citation).toBeInViewport();
  await expect.poll(() => viewport.evaluate((element) => element.scrollLeft)).toBe(before[1]);
  expect(await page.evaluate(() => window.scrollY)).toBeGreaterThan(0);
});

test('keeps fast keyboard input and supports Chinese instrument names across reloads', async ({ page }) => {
  await page.goto('/screener');
  const search = page.getByRole('searchbox', { name: '搜索标的' });
  const symbols = page.getByRole('rowheader').getByRole('link');
  await search.pressSequentially('BTC/USD');
  await expect(search).toHaveValue('BTC/USD');
  await expect(symbols).toHaveText(['BTC/USD']);
  await search.fill('美光');
  await expect(symbols).toHaveText(['MU']);
  await page.reload();
  await expect(search).toHaveValue('美光');
  await expect(symbols).toHaveText(['MU']);
});
