import { expect, test } from '@playwright/test';

test('retains the theme on reload and preserves navigation in the collapsed sidebar', async ({ page }) => {
  await page.goto('/');
  const nav = page.getByRole('navigation', { name: '终端导航' });
  const main = page.getByRole('main');
  await expect(main.getByRole('heading', { name: '市场总览' })).toBeVisible();
  const initialWidth = (await main.boundingBox())!.width;
  await page.getByRole('button', { name: '收起侧栏' }).click();
  await expect(page.getByRole('button', { name: '展开侧栏' })).toHaveAttribute('aria-expanded', 'false');
  expect((await main.boundingBox())!.width).toBeGreaterThan(initialWidth);
  await nav.getByRole('link', { name: '个人持仓' }).click();
  await expect(main.getByRole('heading', { name: '个人持仓' })).toBeFocused();
  await page.getByRole('button', { name: '切换至浅色模式' }).click();
  await page.reload();
  await expect(page.locator('html')).toHaveCSS('color-scheme', 'light');
  await expect(page.getByRole('button', { name: '展开侧栏' })).toHaveAttribute('aria-expanded', 'false');
  await page.getByRole('button', { name: '切换至深色模式' }).click();
  await expect(page.locator('html')).toHaveCSS('color-scheme', 'dark');
});

test('inspects archived prices by date and switches instruments without replacing the report', async ({ page }) => {
  const requests: string[] = [];
  await page.route('**/api/v1/research/screener*', async route => {
    requests.push(route.request().url());
    if (requests.length === 1) return route.fulfill({ status: 503, json: {} });
    await route.continue();
  });
  await page.goto('/?period=weekly');
  const highlights = page.getByRole('list', { name: '主要市场观察' });
  const citation = highlights.getByRole('link', { name: '证据 1 · QQQ 收盘价' });
  await expect(citation).toBeVisible();
  const report = new URL((await citation.getAttribute('href'))!, page.url()).searchParams.get('reportId');
  expect(report).toBeTruthy();
  const trend = page.getByRole('region', { name: '行情走势' });
  await trend.getByRole('button', { name: '重新加载走势' }).click();
  const slider = trend.getByRole('slider', { name: '查看 QQQ 每日收盘价' });
  await trend.getByRole('button', { name: '5日', exact: true }).click();
  await expect(slider).toHaveAttribute('aria-valuemax', '5');
  await slider.press('Home');
  await expect(slider).toHaveAttribute('aria-valuenow', '0');
  await expect(slider).toHaveAttribute('aria-valuetext', /较期初 0\.00%/);
  await slider.press('ArrowRight');
  await expect(slider).toHaveAttribute('aria-valuenow', '1');
  await slider.press('Enter');
  await slider.hover({ position: { x: 0, y: 10 } });
  await expect(slider).toHaveAttribute('aria-valuenow', '1');
  await expect(slider).toHaveAttribute('aria-valuetext', /已固定/);
  await slider.press('Escape');
  await expect(slider).toHaveAttribute('aria-valuenow', '5');
  await trend.getByRole('combobox', { name: '走势标的' }).selectOption('CRYPTO:BTC-USD');
  await expect(trend.getByRole('slider', { name: '查看 BTC/USD 每日收盘价' })).toHaveAttribute('aria-valuenow', '5');
  await expect(trend.getByRole('link', { name: '查看日 K' })).toHaveAttribute('href', '/crypto/CRYPTO%3ABTC-USD');
  await expect(page).toHaveURL('/?period=weekly&chart=line&days=5&instrument=CRYPTO%3ABTC-USD');
  expect(requests.map(url => new URL(url).searchParams.get('reportId'))).toEqual([report, report]);
});

test('sorts market moves without changing the underlying report or asset links', async ({ page }) => {
  await page.goto('/?period=weekly');
  const moves = page.getByRole('region', { name: '市场涨跌' });
  const links = moves.getByRole('link');
  await expect(links.first()).toBeVisible();
  const original = await links.evaluateAll(rows => rows.map(row => row.getAttribute('href')));
  expect(original.length).toBeGreaterThan(1);
  await moves.getByRole('button', { name: '按涨跌幅升序排列' }).click();
  await expect(links.first()).toHaveAttribute('href', original.at(-1)!);
  await moves.getByRole('button', { name: '按涨跌幅降序排列' }).click();
  expect(await links.evaluateAll(rows => rows.map(row => row.getAttribute('href')))).toEqual(original);
  await expect(page).toHaveURL('/?period=weekly');
});

test.describe('touch overview', () => {
  test.use({ viewport: { width: 390, height: 844 }, isMobile: true, hasTouch: true });

  test('keeps the plot in the first viewport and releases a pinned price', async ({ page }) => {
    await page.goto('/?period=weekly');
    const plot = page.getByRole('slider', { name: '查看 QQQ 每日收盘价' });
    await expect(plot).toBeInViewport({ ratio: 0.95 });
    await plot.tap();
    await expect(plot).toHaveAttribute('aria-valuetext', /已固定/);
    await page.getByRole('button', { name: '取消固定，返回最新收盘价' }).tap();
    await expect(plot).toHaveAttribute('aria-valuenow', (await plot.getAttribute('aria-valuemax'))!);
    await expect(plot).not.toHaveAttribute('aria-valuetext', /已固定/);
  });
});

test('keeps two quote cards readable on a narrow screen without a probability market', async ({ page }) => {
  await page.setViewportSize({ width: 320, height: 740 });
  await page.route('**/api/v1/research/overview*', async route => {
    const response = await route.fetch();
    const report = await response.json();
    report.marks = report.marks.filter((mark: { id: string }) => ['XNAS:QQQ', 'CRYPTO:BTC-USD'].includes(mark.id));
    await route.fulfill({ response, json: report });
  });
  await page.goto('/?period=weekly');
  const cards = page.getByRole('list', { name: '主要市场观察' }).getByRole('listitem');
  await expect(cards).toHaveCount(2);
  await expect(page.getByRole('slider', { name: '查看 QQQ 每日收盘价' })).toBeVisible();
  const first = (await cards.first().boundingBox())!;
  const second = (await cards.last().boundingBox())!;
  expect(second.y).toBeGreaterThanOrEqual(first.y + first.height);
  expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(320);
});

test('keeps shortcuts available without a report and expands the daily chart on desktop', async ({ page }) => {
  await page.goto('/?period=premarket');
  await expect(page.getByRole('heading', { name: '暂无盘前报告' })).toBeVisible();
  const shortcuts = page.getByRole('navigation', { name: '常用研究工具' });
  await expect(shortcuts.getByRole('link', { name: '研究历史' })).toHaveAttribute('href', '/history');
  await page.getByRole('link', { name: '查看最新报告' }).click();
  const cards = page.getByRole('list', { name: '主要市场观察' });
  await cards.getByRole('link', { name: 'QQQ', exact: true }).click();
  const chart = page.getByRole('group', { name: '日 K 交互图表' });
  await expect(chart).toBeVisible();
  const width = (await chart.boundingBox())!.width;
  const expand = page.getByRole('button', { name: '宽屏图表' });
  await expand.click();
  await expect(expand).toHaveAttribute('aria-pressed', 'true');
  await expect.poll(async () => (await chart.boundingBox())!.width).toBeGreaterThan(width);
  await page.getByRole('button', { name: '切换至浅色模式' }).click();
  await expect(chart).toBeVisible();
  await expand.click();
  await expect.poll(async () => (await chart.boundingBox())!.width).toBeCloseTo(width, 0);
});

test('keeps the primary navigation visible on a laptop and reveals the contents of a newly opened group', async ({ page }) => {
  await page.setViewportSize({ width: 1366, height: 768 });
  await page.goto('/');
  const nav = page.getByRole('navigation', { name: '终端导航' });
  const scroll = page.locator('.terminal-index-scroll');
  await expect(nav.getByRole('link', { name: '月度收支' })).toBeVisible();
  for (const height of [960, 900, 800, 768, 720]) {
    await page.setViewportSize({ width: 1366, height });
    await expect.poll(() => scroll.evaluate(node => node.scrollHeight - node.clientHeight)).toBe(0);
  }
  const tools = nav.getByRole('button', { name: '更多研究工具' });
  await tools.click();
  await expect(nav.getByRole('link', { name: '研究历史' })).toBeInViewport({ ratio: 1 });
  await tools.click();
  const settings = nav.getByRole('button', { name: '数据与设置' });
  await settings.click();
  await expect(nav.getByRole('link', { name: '系统设置' })).toBeInViewport({ ratio: 1 });
  await nav.getByRole('link', { name: '数据源管理' }).click();
  await expect(page).toHaveURL(/\/sources$/);
  await expect(nav.getByRole('link', { name: '数据源管理' })).toBeInViewport({ ratio: 1 });
  expect(await page.evaluate(() => window.scrollY)).toBe(0);
});
