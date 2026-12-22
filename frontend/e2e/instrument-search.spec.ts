import { expect, test } from '@playwright/test';
import type { ArticleDetail, ArticlePage } from '../src/research/contract';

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

test('快速跳转直达时段、归档和常用设置，不触发研究任务或修改设置', async ({ page }) => {
  const writes: string[] = [];
  page.on('request', req => { if (req.method() !== 'GET' && req.url().includes('/api/')) writes.push(req.url()); });
  await page.goto('/macro');
  const dialog = page.getByRole('dialog', { name: '快速跳转' });
  const search = dialog.getByRole('searchbox');
  for (const [term, path] of [
    ['盘前', '/?view=market&period=premarket'], ['盘中', '/?view=market&period=intraday'],
    ['盘后', '/?view=market&period=close'], ['周报', '/?view=market&period=weekly'],
    ['新闻归档', '/intelligence/news'], ['功能开关', '/settings?section=features'],
    ['新闻与披露', '/settings?section=news'], ['问答历史', '/workspace/history'],
  ]) {
    await page.keyboard.press('Control+k');
    await search.fill(term);
    await search.press('Enter');
    await expect(page).toHaveURL(path);
    await expect(dialog).toBeHidden();
  }
  expect(writes).toEqual([]);
});

test('手机快速跳转的正文搜索只查询本机，支持重试、换词、历史版本和切回页面', async ({ page }) => {
  await page.setViewportSize({ width: 360, height: 760 });
  const article: ArticleDetail = { id: '7'.repeat(64), version: '7', current: false, versions: ['9', '7'],
    author: '', summary: '', sources: ['rss:filings'], state: 'ready', attempts: 1, issue: null, nextAttemptAt: null, prioritized: false,
    publisher: '财报摘录', title: '总部扩建', publishedAt: '2026-12-21T13:50:25Z', capturedAt: '2026-12-21T13:50:29Z',
    url: 'https://example.test/updates', body: '计划中的产能增加', origin: 'page', instruments: ['XNAS:MU'] };
  let fail = true;
  let release = () => {};
  const pending = new Promise<void>(done => { release = done; });
  const queries: string[] = [];
  const lookups: string[] = [];
  page.on('request', req => { if (req.url().includes('/instruments/directory')) lookups.push(req.url()); });
  await page.route('**/api/v1/research/news**', async route => {
    const url = new URL(route.request().url());
    const term = url.searchParams.get('q') ?? '';
    if (url.pathname.endsWith(article.id)) return route.fulfill({ json: article });
    queries.push(term);
    if (term === 'old') await pending;
    if (term === 'chip' && fail) {
      fail = false;
      return route.fulfill({ status: 503 });
    }
    const items = term === 'chip' ? [article] : term === 'old' ? [{ ...article, title: '上一轮结果' }] : [];
    const response: ArticlePage = { enabled: false, aihotEnabled: false, items, requests: 0, dailyLimit: 100, hasMore: false,
      stats: { withBody: 1, versions: 2, blockedHosts: 0, virtualDns: 0, counts: { ready: 1, pending: 0, retry: 0, fetching: 0, failed: 0 } } };
    return route.fulfill({ json: response });
  });
  await page.goto('/macro');
  await page.keyboard.press('Control+k');
  const dialog = page.getByRole('dialog', { name: '快速跳转' });
  await dialog.getByRole('button', { name: '新闻正文' }).click();
  const search = dialog.getByRole('searchbox', { name: '搜索新闻正文' });
  await expect(search).toBeFocused();
  await search.fill('QXZ');
  await expect(dialog.getByText('没有匹配的本地新闻。')).toBeVisible();
  await search.fill('old');
  await expect.poll(() => queries.includes('old')).toBe(true);
  await search.fill('chip');
  await dialog.getByRole('button', { name: /重新检索/ }).click();
  const result = dialog.getByRole('button', { name: /总部扩建/ });
  await expect(result).toContainText('历史版本 7');
  release();
  await expect(dialog.getByText('上一轮结果')).toHaveCount(0);
  await expect(dialog.evaluate(el => el.scrollWidth <= el.clientWidth)).resolves.toBe(true);
  await search.press('ArrowDown');
  await page.keyboard.press('ArrowDown');
  await expect(result).toBeFocused();
  await result.press('Enter');
  await expect(page).toHaveURL('/intelligence/news?q=chip&id=' + article.id + '&version=7');
  await expect(page.getByText(article.body)).toBeVisible();
  await page.getByRole('link', { name: '返回结果' }).click();
  await expect(page.getByLabel('全文检索')).toHaveValue('chip');
  await page.keyboard.press('Control+k');
  await expect(dialog.getByRole('button', { name: '页面与标的' })).toHaveAttribute('aria-pressed', 'true');
  await dialog.getByRole('button', { name: '新闻正文' }).click();
  await search.fill('半导体 & 利率');
  await search.press('Enter');
  await expect(page).toHaveURL('/intelligence/news?' + new URLSearchParams({ q: '半导体 & 利率' }));
  expect(lookups).toEqual([]);
});

test('快捷跳转只标出当前子页面、时段或设置分区', async ({ page }) => {
  for (const [route, label] of [
    ['/?period=premarket&view=market', '盘前准备'],
    ['/workspace/radar?view=feeds', 'AIHOT 采集状态'],
    ['/intelligence/news?q=entry', '新闻档案'],
    ['/settings?section=features', '功能开关'],
  ]) {
    await page.goto(route);
    await page.getByRole('button', { name: '快速跳转' }).click();
    const dialog = page.getByRole('dialog', { name: '快速跳转' });
    await expect(dialog.locator('[aria-current=page]')).toHaveText(label);
    await page.keyboard.press('Escape');
  }
});

test('快速跳转支持热力图和本地多标的对比，无实时报价时隐藏分时捷径', async ({ page }) => {
  const lookups: string[] = [];
  page.on('request', req => {
    if (req.url().includes('/instruments/directory') || req.method() !== 'GET') lookups.push(req.url());
  });
  await page.goto('/macro');
  const dialog = page.getByRole('dialog', { name: '快速跳转' });
  const input = dialog.getByRole('searchbox');
  await page.keyboard.press('Control+k');
  await input.fill('QQQ 盘前');
  await expect(dialog.getByText('没有匹配的页面或标的')).toBeVisible();
  await expect(dialog.getByRole('heading', { name: '直达行情' })).toHaveCount(0);
  await input.fill('英伟达 AAPL SPY');
  await expect(dialog.getByRole('button', { name: '日线对比 · NVDA / AAPL / SPY' })).toBeVisible();
  await input.press('Enter');
  await expect(page).toHaveURL('/stocks?compare=XNAS%3ANVDA%2CXNAS%3AAAPL%2CARCX%3ASPY');
  await expect(page.getByRole('slider', { name: '查看共同日期的涨跌幅' })).toBeVisible();
  await page.keyboard.press('Control+k');
  await input.fill('加密热力图');
  await input.press('Enter');
  await expect(page).toHaveURL('/crypto?view=heat');
  await expect(page.getByRole('list', { name: '加密货币行情热力图' })).toBeVisible();
  expect(lookups).toEqual([]);
});
