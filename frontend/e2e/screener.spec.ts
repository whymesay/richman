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

test('最新报价改变筛选排序与涨跌家数，切回收盘或指定历史报告后停止订阅', async ({ page }) => {
  const data = await (await page.request.get('/api/v1/research/screener')).json();
  data.rows = data.rows.filter((row: { symbol: string }) => ['QQQ', 'SPY'].includes(row.symbol));
  for (const row of data.rows) {
    row.source = 'yfinance';
    row.sessionDate = '2026-11-30';
    row.closeHistory.at(-1).close = row.symbol === 'QQQ' ? 100 : 90;
    row.return1Pct = row.symbol === 'QQQ' ? -1 : 2;
    row.return5Pct = 7.25;
  }
  await page.clock.install({ time: new Date('2026-12-01T15:00:00Z') });
  const streams = new Map<string, import('@playwright/test').WebSocketRoute>();
  const closed: string[] = [];
  let reads = 0;
  await page.route('**/api/v1/research/settings', route => route.fulfill({ json: { dataMode: 'live' } }));
  await page.route('**/api/v1/research/screener*', route => { reads++; return route.fulfill({ json: data }); });
  await page.route('**/api/v1/research/session', route => route.fulfill({ json: {
    asOf: '2026-12-01T15:00:00Z', isOpen: true, lastClose: '2026-11-30T21:00:00Z', closesAt: '2026-12-01T21:00:00Z',
  } }));
  await page.route('**/api/v1/instruments/*/quote', route => route.fulfill({ contentType: 'application/json', body: 'null' }));
  await page.routeWebSocket('**/api/v1/live/instruments/*', socket => {
    const symbol = decodeURIComponent(socket.url()).split(':').at(-1)!;
    streams.set(symbol, socket);
    socket.onClose(() => closed.push(symbol));
  });
  await page.goto('/screener?asset=equity');
  const main = page.getByRole('main');
  const table = main.getByRole('table');
  const order = table.getByRole('rowheader').getByRole('link');
  await table.getByRole('button', { name: '按日涨跌排序' }).click();
  // Yesterday's price may be displayed, but its return does not count toward today's breadth.
  await expect(main.locator('.board-breadth')).toContainText('缺失 2');
  await table.getByRole('checkbox', { name: '对比 QQQ' }).check();
  await expect.poll(() => streams.size).toBe(2);
  streams.get('QQQ')!.send(JSON.stringify({ source: 'yfinance', asOf: '2026-12-01T15:00:00Z', price: 104, dayChangePct: null }));
  const qqq = table.getByRole('row').filter({ has: page.getByRole('rowheader').getByRole('link', { name: 'QQQ' }) });
  await expect(qqq).toContainText('104.00 USD');
  await expect(qqq).toContainText('+4.00%');
  await expect(qqq).toContainText('+7.25%');
  await expect(order).toHaveText(['QQQ', 'SPY']);
  await expect(main.locator('.board-breadth')).toContainText('涨 1');
  await expect(main.locator('.board-breadth')).toContainText('缺失 1');
  streams.get('SPY')!.send(JSON.stringify({ source: 'yfinance', asOf: '2026-12-01T15:00:01Z', price: 91.8, dayChangePct: 2 }));
  await expect(main.locator('.board-breadth')).toContainText('涨 2');
  await expect(main.locator('.board-breadth')).not.toContainText('缺失');
  const checked: string[] = [];
  await page.route('**/api/v1/instruments/*/quote', route => {
    const id = decodeURIComponent(route.request().url().split('/').at(-2)!);
    checked.push(id);
    return route.fulfill({ json: { source: 'yfinance', asOf: '2026-12-01T15:00:02Z',
      price: id === 'XNAS:QQQ' ? 98.15 : 91.8, dayChangePct: null } });
  });
  await page.getByRole('button', { name: '刷新筛选' }).click();
  await expect(qqq).toContainText('98.15 USD');
  await expect(order).toHaveText(['SPY', 'QQQ']);
  await expect(main.locator('.board-breadth')).toContainText('跌 1');
  await expect(page.getByText('已核对筛选结果，已查询 2 项行情。')).toHaveCount(1);
  expect(checked.sort()).toEqual(['ARCX:SPY', 'XNAS:QQQ']);
  await main.getByRole('button', { name: '收盘价', exact: true }).click();
  await expect(page).toHaveURL(/prices=close/);
  await expect.poll(() => closed.length).toBe(2);
  await expect(order).toHaveText(['SPY', 'QQQ']);
  await expect(qqq).toContainText('100.00 USD');
  await expect(qqq).not.toContainText('104.00');
  await expect(table.getByRole('checkbox', { name: '对比 QQQ' })).toBeChecked();
  await expect(main.locator('.board-breadth')).toContainText('涨 1');
  await page.getByRole('button', { name: '刷新筛选' }).click();
  await expect(page.getByText('已重新读取筛选结果。')).toHaveCount(1);
  expect(reads).toBe(3);
  expect(checked).toHaveLength(2);
  streams.clear();
  await page.goto('/screener?reportId=' + encodeURIComponent(data.reportId));
  await expect(main.getByRole('button', { name: '查看最新筛选' })).toBeVisible();
  await expect(main.getByRole('group', { name: '价格口径' })).toHaveCount(0);
  await expect(qqq).toContainText('100.00 USD');
  expect(streams.size).toBe(0);
});

test('筛选手动刷新、定时刷新均保留筛选和对比选择，忽略旧报告，固定报告不轮询', async ({ page }) => {
  const original = await (await page.request.get('/api/v1/research/screener')).json();
  const current = structuredClone(original);
  current.reportCreatedAt = '2026-12-18T20:00:00Z';
  const qqq = current.rows.find((row: { symbol: string }) => row.symbol === 'QQQ');
  qqq.return5Pct = 6.36;
  let reads = 0;
  let failing = false;
  await page.clock.install();
  await page.route('**/api/v1/research/screener*', route => {
    reads++;
    const archived = new URL(route.request().url()).searchParams.has('reportId');
    if (archived) return route.fulfill({ json: original });
    return failing ? route.fulfill({ status: 503 }) : route.fulfill({ json: current });
  });
  await page.goto('/screener?q=QQQ');
  const row = page.getByRole('table').getByRole('row').filter({ hasText: 'QQQ' });
  const compare = row.getByRole('checkbox', { name: '对比 QQQ' });
  await expect(row).toContainText('+6.36%');
  await compare.check();
  failing = true;
  await page.getByRole('button', { name: '刷新筛选' }).click();
  await expect(page.getByText(/标的筛选刷新失败/)).toBeVisible();
  await expect(compare).toBeChecked();
  await expect(row).toContainText('+6.36%');
  failing = false;
  current.reportCreatedAt = '2026-12-16T19:00:00Z';
  qqq.return5Pct = -7.05;
  await page.getByRole('button', { name: '重新读取', exact: true }).click();
  await expect(page.getByRole('button', { name: '重新读取', exact: true })).toBeEnabled();
  await expect(row).toContainText('+6.36%');
  current.reportCreatedAt = '2026-12-21T15:05:00Z';
  qqq.return5Pct = 9.16;
  await page.clock.fastForward(61_000);
  await expect(row).toContainText('+9.16%');
  await expect(compare).toBeChecked();
  await expect(page.getByText(/标的筛选刷新失败/)).toHaveCount(0);
  await expect(page.getByRole('searchbox', { name: '搜索标的' })).toHaveValue('QQQ');
  await page.goto('/screener?reportId=' + original.reportId);
  await expect(page.getByRole('button', { name: '查看最新筛选' })).toBeVisible();
  const saved = reads;
  await page.clock.fastForward(121_000);
  await page.evaluate(() => window.dispatchEvent(new Event('online')));
  await expect(row).not.toContainText('+9.16%');
  expect(reads).toBe(saved);
});

test('ranks archived AlphaPilot scores, filters overlapping indexes and links to the exact evidence', async ({ page }) => {
  const data = await (await page.request.get('/api/v1/research/screener')).json();
  const stocks = data.rows.filter((row: { assetClass: string }) => row.assetClass === 'equity');
  for (const [i, row] of stocks.slice(0, 2).entries()) {
    row.source = 'yfinance';
    row.selection = { score: i ? 62 : 80, evidenceId: 'filing-' + i, asOf: '2026-12-01',
      membersOf: i ? ['道指'] : ['标普500', '道指'], checkedIndexes: ['标普500', '道指'] };
  }
  await page.route('**/api/v1/research/screener*', route => route.fulfill({ json: data }));
  await page.goto('/screener?asset=equity&sort=selection');
  const table = page.getByRole('main').getByRole('table');
  const rows = table.getByRole('rowheader');
  await expect(rows.first()).toContainText(stocks[0].symbol);
  await table.getByRole('button', { name: '按选股分排序' }).click();
  await expect(rows.first()).toContainText(stocks[1].symbol);
  await page.getByRole('combobox', { name: '指数成分' }).selectOption({ label: '标普500' });
  await expect(rows).toHaveCount(1);
  await expect(page).toHaveURL(url => url.searchParams.get('index') === '标普500');
  await expect(table.getByRole('link', { name: /选股依据/ })).toHaveAttribute('href',
    '/history/evidence/filing-0?reportId=' + data.reportId);
  await page.reload();
  await expect(rows).toHaveCount(1);
});
