import { expect, test } from '@playwright/test';
import type { Page, WebSocketRoute } from '@playwright/test';
import type { MarketBoard } from '../src/stocks/contract';
import { formatChange, formatPrice } from '../src/shared/price';

async function fits(page: Page) {
  await page.evaluate(() => document.fonts.ready);
  expect(await page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth)).toBeLessThanOrEqual(1);
  const clipped = await page.locator('.md-map a, .md-table td, .md-table th, .md-tools, .md-filters').evaluateAll(elements =>
    elements.filter(item => item.clientWidth > 0 && item.scrollWidth - item.clientWidth > 1).map(item => item.textContent));
  expect(clipped).toEqual([]);
}

test('美股目录支持分页、按已完成日线排序、中英文搜索与热力图，返回保留筛选', async ({ page }) => {
  const board: MarketBoard = await (await page.request.get('/api/v1/instruments/board?assetClass=equity')).json();
  const rows = [...board.rows].sort((a, b) => Number(board.watched.includes(b.instrumentId)) - Number(board.watched.includes(a.instrumentId)));
  const requests: string[] = [];
  page.on('request', request => { if (request.url().includes('/api/v1/instruments/')) requests.push(request.url()); });
  const streams: string[] = [];
  page.on('websocket', socket => streams.push(socket.url()));
  await page.goto('/stocks');
  await expect(page).toHaveURL('/stocks');
  await expect(page.getByRole('heading', { name: '美股行情', exact: true })).toBeVisible();
  const table = page.getByRole('table', { name: '美股行情列表' });
  await expect(table.getByRole('rowheader')).toHaveCount(12);
  await page.getByRole('button', { name: '下一页' }).click();
  await expect(table.getByRole('rowheader')).toHaveCount(rows.length - 12);
  await expect(table.getByRole('rowheader').first()).toContainText(rows[12].symbol);
  await page.getByRole('button', { name: '上一页' }).click();
  await page.getByRole('button', { name: '近 20 日', exact: true }).click();
  await page.getByRole('button', { name: '本页近 20 日，涨幅优先' }).click();
  const ranked = rows.slice(0, 12).sort((a, b) => b.return20Pct! - a.return20Pct!);
  await expect(table.getByRole('rowheader').first()).toContainText(ranked[0].symbol);
  await page.getByRole('button', { name: '本页近 20 日，跌幅优先' }).click();
  await expect(table.getByRole('rowheader').first()).toContainText(ranked.at(-1)!.symbol);
  const search = page.getByRole('searchbox', { name: '筛选行情' });
  await search.fill('英伟达');
  const nvda = rows.find(row => row.symbol === 'NVDA')!;
  await expect(table.getByRole('rowheader')).toHaveCount(1);
  await expect(table).toContainText(formatChange(nvda.return20Pct));
  await expect(table).toContainText(formatPrice(nvda.closeHistory.at(-1)?.close) + ' USD');
  await page.getByRole('button', { name: '热力图', exact: true }).click();
  const map = page.getByRole('list', { name: '美股行情热力图' });
  await expect(map.getByRole('link')).toHaveCount(1);
  await expect(map).toContainText(formatChange(nvda.return20Pct));
  expect(requests).toHaveLength(1);
  expect(streams).toEqual([]);
  const url = page.url();
  await map.getByRole('link').click();
  await expect(page).toHaveURL('/stocks/XNAS%3ANVDA');
  const back = page.getByRole('link', { name: '返回美股行情' });
  await expect(back).toHaveAttribute('href', new URL(url).pathname + new URL(url).search);
  await back.click();
  await expect(page).toHaveURL(url);
  await expect(map.getByRole('link')).toBeFocused();
  await expect(search).toHaveValue('英伟达');
  await expect(map.getByRole('link')).toHaveCount(1);
  await search.fill('missing symbol');
  await page.getByRole('button', { name: '清除筛选', exact: true }).click();
  await expect(map.getByRole('link')).toHaveCount(12);
  await expect(page.getByRole('button', { name: '近 20 日', exact: true })).toHaveAttribute('aria-pressed', 'true');
});

test('加密目录按计价币和交易对筛选，窄屏保留价格、涨跌和收盘日', async ({ page }) => {
  await page.goto('/crypto');
  const table = page.getByRole('table', { name: '加密货币行情列表' });
  await expect(table.getByRole('rowheader')).toHaveCount(4);
  await page.getByRole('combobox', { name: '计价币' }).selectOption('USDT');
  await expect(table.getByRole('rowheader')).toHaveCount(2);
  await expect(table.getByRole('rowheader').first()).toContainText('USDT');
  await page.getByRole('button', { name: '近 5 日', exact: true }).click();
  for (const width of [1280, 744, 390, 360, 320]) {
    await page.setViewportSize({ width, height: 840 });
    await expect(table.getByRole('columnheader', { name: '近 5 日' })).toBeVisible();
    await expect(table.getByRole('columnheader', { name: '收盘价' })).toBeVisible();
    await expect(table.locator('time').first()).toBeVisible();
    await fits(page);
    await page.getByRole('button', { name: '热力图', exact: true }).click();
    await expect(page.getByRole('list', { name: '加密货币行情热力图' }).getByRole('link')).toHaveCount(2);
    await fits(page);
    await page.getByRole('button', { name: '列表', exact: true }).click();
    await expect(table).toBeVisible();
  }
  await page.getByRole('searchbox', { name: '筛选行情' }).fill('btc_usdt');
  await expect(table.getByRole('rowheader')).toHaveCount(1);
  await table.getByRole('link', { name: 'BTC/USDT 行情详情' }).click();
  await expect(page).toHaveURL('/crypto/CRYPTO%3ABTC-USDT');
  await page.getByRole('link', { name: '返回加密货币行情' }).click();
  await expect(table.getByRole('rowheader')).toHaveCount(1);
  await expect(page.getByRole('searchbox', { name: '筛选行情' })).toHaveValue('btc_usdt');
  await expect(page.getByRole('combobox', { name: '计价币' })).toHaveValue('USDT');
});

test('盘后页内订阅随筛选释放，日涨跌与盘后变动使用各自基准，手动核对仅刷新可见行情', async ({ page }) => {
  const now = '2026-12-01T21:30:00Z';
  const close = '2026-12-01T21:00:00Z';
  await page.clock.setFixedTime(new Date(now));
  const board: MarketBoard = await (await page.request.get('/api/v1/instruments/board?assetClass=equity')).json();
  board.dataMode = 'live';
  board.watched = ['XNAS:QQQ'];
  for (const row of board.rows) Object.assign(row, {
    sessionDate: '2026-12-01', source: 'yfinance', status: 'fresh', return1Pct: 4.17, return5Pct: null, return20Pct: null,
    closeHistory: [{ sessionDate: '2026-11-30', close: 96 }, { sessionDate: '2026-12-01', close: 100 }],
  });
  const reads: string[] = [];
  const writes: string[] = [];
  const streams = new Map<string, WebSocketRoute>();
  await page.route('**/api/v1/research/session', route => route.fulfill({ json: {
    asOf: now, isOpen: false, phase: 'close', extended: 'afterhours', lastClose: close, previousSessionClose: '2026-11-30T21:00:00Z',
    opensAt: '2026-12-01T14:30:00Z', closesAt: close, nextChangeAt: '2026-12-02T01:00:00Z', nextOpen: '2026-12-02T14:30:00Z',
  } }));
  await page.route('**/api/v1/instruments/board?*', route => route.fulfill({ json: board }));
  await page.route('**/api/v1/instruments/*/quote?extended=true', route => {
    reads.push(decodeURIComponent(route.request().url().split('/').at(-2)!));
    return route.fulfill({ body: 'null', contentType: 'application/json' });
  });
  await page.routeWebSocket('**/api/v1/live/instruments/*', socket => {
    const id = decodeURIComponent(socket.url().split('/').at(-1)!);
    streams.set(id, socket);
    socket.onClose(() => { if (streams.get(id) === socket) streams.delete(id); });
  });
  page.on('request', req => {
    if (req.url().includes('/api/') && (req.method() !== 'GET' || /instruments\/[^/]+\/overview/.test(req.url()))) writes.push(req.url());
  });
  await page.goto('/stocks');
  await expect.poll(() => streams.size).toBe(12);
  await expect.poll(() => reads.length).toBe(12);
  const qqq = page.getByRole('row').filter({ hasText: 'QQQ' });
  streams.get('XNAS:QQQ')!.send(JSON.stringify({
    price: 98, dayChangePct: 2.08, session: 'afterhours', asOf: now, source: 'yfinance', kind: 'trade',
  }));
  await expect(qqq).toContainText('98.00 USD');
  await expect(qqq).toContainText('+2.08%');
  await expect(qqq).toContainText('21:30:00 UTC');
  await page.getByRole('button', { name: '盘后变动', exact: true }).click();
  await expect(qqq).toContainText('−2.00%');
  await expect(qqq).toContainText('100.00');
  await expect(qqq).not.toContainText('+2.08%');
  await page.getByRole('button', { name: '仅自选', exact: true }).click();
  await expect.poll(() => [...streams.keys()]).toEqual(['XNAS:QQQ']);
  await expect(qqq.getByRole('link', { name: '查看 QQQ 分时' })).toHaveAttribute('href', '/stocks/XNAS%3AQQQ?chart=afterhours');
  reads.length = 0;
  await page.getByRole('button', { name: '刷新行情', exact: true }).click();
  await expect(page.getByText(/已核对行情目录，已查询 1 项行情/)).toBeAttached();
  expect(reads).toEqual(['XNAS:QQQ']);
  for (const width of [390, 360, 320]) {
    await page.setViewportSize({ width, height: 680 });
    await fits(page);
    expect(await page.locator('.md-tools').evaluate(el => el.clientHeight)).toBeLessThan(77);
    expect(await qqq.evaluate(el => el.clientHeight)).toBeLessThan(83);
  }
  await page.getByRole('button', { name: '热力图', exact: true }).click();
  const card = page.getByRole('list', { name: '美股行情热力图' }).getByRole('link');
  await expect(card).toHaveAttribute('data-level', '2');
  await expect(card).toHaveAttribute('data-direction', 'down');
  await expect(card).toContainText('−2.00%');
  await expect(card).toContainText('98.00 USD');
  await fits(page);
  expect(writes).toEqual([]);
});

test('按需补齐缺失日线最多同时查两项，只重试未完成的标的，拒绝币种不符的数据', async ({ page }) => {
  const board: MarketBoard = await (await page.request.get('/api/v1/instruments/board?assetClass=crypto')).json();
  board.dataMode = 'live';
  const full = board.rows.map(row => ({ ...row, source: 'coinbase', status: 'fresh' }));
  board.rows.forEach((row, index) => {
    Object.assign(row, index === 0 ? full[0] : {
      closeHistory: [], sessionDate: null, status: 'unavailable', source: null, return1Pct: null, return5Pct: null, return20Pct: null,
    });
  });
  const requests: string[] = [];
  let release!: () => void;
  const gate = new Promise<void>(resolve => { release = resolve; });
  let retry = false;
  await page.route('**/api/v1/instruments/board?*', route => route.fulfill({ json: board }));
  await page.route('**/api/v1/instruments/*/quote*', route => route.fulfill({ body: 'null', contentType: 'application/json' }));
  await page.routeWebSocket('**/api/v1/live/instruments/*', () => {});
  await page.route('**/api/v1/instruments/*/daily', async route => {
    const id = decodeURIComponent(route.request().url().split('/').at(-2)!);
    const index = full.findIndex(item => item.instrumentId === id);
    requests.push(id);
    await gate;
    if (!retry && index === 1) return route.fulfill({ status: 503 });
    if (!retry && index === 2) return route.fulfill({ json: { ...full[index], currency: 'CNY' } });
    return route.fulfill({ json: full[index] });
  });
  await page.goto('/crypto?period=twenty');
  await expect(page.getByText('3 项日线不足或待更新')).toBeVisible();
  expect(requests).toEqual([]);
  await page.getByRole('button', { name: '补齐本页日线' }).click();
  await expect.poll(() => requests.length).toBe(2);
  await expect(page.getByRole('button', { name: '停止查询' })).toBeVisible();
  release();
  await expect(page.getByText('仍有 2 项日线不足或待更新')).toBeVisible();
  expect([...requests].sort()).toEqual(full.slice(1).map(row => row.instrumentId).sort());
  await expect(page.locator('.md-table .screener-trend')).toHaveCount(2);
  await expect(page.locator('.md-table')).not.toContainText('CNY');
  retry = true;
  await page.getByRole('button', { name: '重试未完成项' }).click();
  await expect(page.getByText('本页近 20 日行情已齐全')).toBeVisible();
  expect(requests.slice(3).sort()).toEqual(full.slice(1, 3).map(row => row.instrumentId).sort());
  await expect(page.locator('.md-table .screener-trend')).toHaveCount(4);
  await expect(page.locator('.md-table')).toContainText(formatChange(full[1].return20Pct));
});

test('停止补齐或切换筛选后终止剩余日线查询，不接收被取消的响应', async ({ page }) => {
  const board: MarketBoard = await (await page.request.get('/api/v1/instruments/board?assetClass=crypto')).json();
  board.dataMode = 'live';
  const missing = board.rows.map(row => ({ ...row, closeHistory: [], sessionDate: null, source: null,
    status: 'unavailable', return1Pct: null, return5Pct: null, return20Pct: null }));
  let requests = 0;
  let release!: () => void;
  const gate = new Promise<void>(resolve => { release = resolve; });
  await page.route('**/api/v1/instruments/board?*', route => route.fulfill({ json: { ...board, rows: missing } }));
  await page.route('**/api/v1/instruments/*/quote*', route => route.fulfill({ body: 'null', contentType: 'application/json' }));
  await page.routeWebSocket('**/api/v1/live/instruments/*', () => {});
  await page.route('**/api/v1/instruments/*/daily', async route => {
    requests++;
    const id = decodeURIComponent(route.request().url().split('/').at(-2)!);
    await gate;
    await route.fulfill({ json: { ...board.rows.find(row => row.instrumentId === id), source: 'coinbase' } });
  });
  await page.goto('/crypto');
  await page.getByRole('button', { name: '补齐本页日线' }).click();
  await expect.poll(() => requests).toBe(2);
  await page.getByRole('button', { name: '停止查询' }).click();
  await expect(page.getByText('已停止 · 0 / 4')).toBeVisible();
  await page.getByRole('button', { name: '继续查询' }).click();
  await expect.poll(() => requests).toBe(4);
  await page.getByRole('combobox', { name: '计价币' }).selectOption('USDT');
  await expect(page.getByText('2 项日线不足或待更新')).toBeVisible();
  release();
  await page.getByRole('button', { name: '近 20 日', exact: true }).click();
  await expect(page.locator('.md-table .screener-trend')).toHaveCount(0);
  expect(requests).toBe(4);
});

test('行情对比覆盖未加入报告的股票，按共同日比较，保留筛选，切换标的不再加载全目录', async ({ page }) => {
  let boards = 0;
  const research: string[] = [];
  page.on('request', request => {
    if (request.url().includes('/instruments/board?')) boards++;
    if (/research\/(screener|run|overview|evidence)|instruments\/[^/]+\/(daily|overview)/.test(request.url())) research.push(request.url());
  });
  await page.goto('/stocks?q=NVDA&view=heat&period=five');
  const compare = page.getByRole('link', { name: '对比走势', exact: true });
  await expect(compare).toHaveAttribute('href', /compare=XNAS%3ANVDA%2CARCX%3ASPY&range=5/);
  await compare.click();
  const slider = page.getByRole('slider', { name: '查看共同日期的涨跌幅' });
  await expect(slider).toHaveAttribute('aria-valuemax', '5');
  await expect(slider).toHaveAttribute('aria-valuetext', /NVDA.*SPY/);
  await expect(page.getByRole('columnheader', { name: '收盘证据' })).toHaveCount(0);
  const add = page.getByRole('combobox', { name: '添加对比标的' });
  await add.selectOption('XNAS:QQQ');
  await add.selectOption('XNAS:AAPL');
  await expect(add).toHaveCount(0);
  await expect(slider).toHaveAttribute('aria-valuetext', /NVDA.*SPY.*QQQ.*AAPL/);
  const option = page.getByRole('combobox', { name: '对比标的 2' });
  await expect(option.getByRole('option', { name: /NVDA/ })).toHaveCount(0);
  await option.selectOption('XNAS:MSFT');
  await page.getByRole('button', { name: '20 期', exact: true }).click();
  await expect(slider).toHaveAttribute('aria-valuemax', '20');
  await expect(slider).toHaveAttribute('aria-valuetext', /NVDA.*MSFT.*QQQ.*AAPL/);
  await expect(page.getByRole('table', { name: '区间表现' }).getByRole('rowheader')).toHaveCount(4);
  for (const width of [1100, 680, 390, 320]) {
    await page.setViewportSize({ width, height: 750 });
    await fits(page);
  }
  await page.getByRole('button', { name: '移除 QQQ', exact: true }).click();
  await expect(slider).not.toHaveAttribute('aria-valuetext', /QQQ/);
  await page.getByRole('link', { name: '返回热力图' }).click();
  await expect(page).toHaveURL('/stocks?q=NVDA&view=heat&period=five');
  await expect(page.getByRole('list', { name: '美股行情热力图' }).getByRole('link')).toHaveCount(1);
  expect(boards).toBe(1);
  expect(research).toEqual([]);
});

test('加密详情一键与相同计价币对比，返回对比页保持所选标的，失效链接可重新选择', async ({ page }) => {
  await page.goto('/crypto/CRYPTO%3ABTC-USDT');
  const compare = page.getByRole('link', { name: '与 ETH/USDT 对比' });
  await compare.click();
  await expect(page).toHaveURL('/crypto?compare=CRYPTO%3ABTC-USDT%2CCRYPTO%3AETH-USDT');
  const slider = page.getByRole('slider', { name: '查看共同日期的涨跌幅' });
  await expect(slider).toHaveAttribute('aria-valuetext', /BTC\/USDT.*ETH\/USDT/);
  await page.getByRole('table', { name: '区间表现' }).getByRole('link', { name: 'ETH/USDT' }).click();
  await expect(page).toHaveURL('/crypto/CRYPTO%3AETH-USDT');
  await page.getByRole('link', { name: '返回加密货币行情' }).click();
  await expect(slider).toHaveAttribute('aria-valuetext', /BTC\/USDT.*ETH\/USDT/);
  await page.goto('/crypto?compare=XNAS%3AAAPL%2CCRYPTO%3ABTC-USDT');
  await expect(page.getByText('所选标的不适用于此市场')).toBeVisible();
  await page.getByRole('button', { name: '重新选择' }).click();
  await expect(slider).toBeVisible();
});
