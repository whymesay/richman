import { expect, test } from '@playwright/test';
import type { Page, WebSocketRoute } from '@playwright/test';
import type { Report } from '../src/research/contract';

const tradingTime = Date.parse('2026-12-02T15:45:00Z');

async function simulatedMarket(page: Page, open: boolean, previousClose = false) {
  const subscribed: string[] = [];
  const instruments: string[] = [];
  const sockets = new Map<string, WebSocketRoute>();
  const closed: string[] = [];
  const now = open ? tradingTime : Date.parse('2026-12-03T03:00:00Z');
  await page.clock.setFixedTime(new Date(now));
  await page.route('**/api/v1/research/session', route => route.fulfill({ json: {
    asOf: new Date(now).toISOString(), isOpen: open, phase: open ? 'intraday' : 'close', extended: null,
    opensAt: '2026-12-02T14:30:00Z', closesAt: '2026-12-02T21:00:00Z', nextOpen: '2026-12-03T14:30:00Z',
    lastClose: open ? '2026-12-01T21:00:00Z' : '2026-12-02T21:00:00Z',
    nextChangeAt: open ? '2026-12-02T21:00:00Z' : '2026-12-03T09:00:00Z',
  } }));
  await page.route('**/api/v1/research/settings', async route => {
    const data = await (await route.fetch()).json();
    await route.fulfill({ json: { ...data, dataMode: 'live' } });
  });
  await page.route('**/api/v1/research/overview*', async route => {
    const data: Report = await (await route.fetch()).json();
    instruments.length = 0;
    for (const mark of data.marks) {
      if (mark.id.endsWith(':intraday')) continue;
      if (mark.category === 'crypto' || (mark.category === 'equity' && open)) instruments.push(mark.id);
      mark.date = new Date(now - 2 * 86_400_000).toISOString().slice(0, 10);
      if (previousClose && mark.id === 'CRYPTO:BTC-USD') {
        mark.date = new Date(now - 86_400_000).toISOString().slice(0, 10);
        mark.value = 60000;
      }
      mark.currentStatus = 'stale';
      mark.asOf = new Date(now - 86_400_000).toISOString();
      if (mark.category === 'equity') mark.source = 'yfinance';
      if (mark.category === 'crypto') mark.source = 'coinbase';
    }
    await route.fulfill({ json: data });
  });
  await page.routeWebSocket('**/api/v1/live/instruments/*', socket => {
    const id = decodeURIComponent(socket.url().split('/').at(-1)!);
    subscribed.push(id);
    sockets.set(id, socket);
    socket.onClose(() => closed.push(id));
  });
  await page.goto('/?period=weekly');
  function send(socket: WebSocketRoute, price: number, age: number, source = 'coinbase', dayChangePct: number | null = null) {
    socket.send(JSON.stringify({ price, source, asOf: new Date(now - age).toISOString(), dayChangePct }));
  }
  return { sockets, closed, subscribed, instruments, send };
}

test('updates the main price with the newest trade, ignores older updates and restores the close on opt-out', async ({ page }) => {
  const { send, sockets, closed } = await simulatedMarket(page, false);
  const cards = page.getByRole('list', { name: '主要市场观察' });
  await expect(cards.locator('.tile-quote').getByText('美股休市')).toHaveCount(2);
  await expect.poll(() => [...sockets.keys()].sort()).toEqual(['CRYPTO:BTC-USD', 'CRYPTO:ETH-USD']);
  const btc = cards.getByRole('listitem').filter({ hasText: 'BTC/USD' });
  const price = btc.locator('.research-tile-price');
  const original = await price.textContent();
  await expect(btc.locator('.tile-quote')).toContainText('收盘');
  const socket = sockets.get('CRYPTO:BTC-USD')!;
  send(socket, 57000, 2 * 86_400_000);
  await expect(btc.locator('.tile-quote')).toContainText('收盘');
  send(socket, 59000.23, 150000);
  await expect(btc).toContainText('已延迟');
  await expect(price).toHaveText('$59,000.23');
  send(socket, 62431.17, 1000);
  send(socket, 11000.56, 5000);
  await expect(price).toHaveText('$62,431.17');
  await expect(btc).not.toContainText('已过期');
  await expect(btc.locator('.tile-quote')).not.toContainText('$');
  await expect(btc.locator('.tile-movement .delta-badge')).toHaveCount(0);
  await expect(btc.locator('.tile-quote time')).toContainText('UTC');
  await expect(btc.locator('.tile-quote')).toContainText('最新');
  send(socket, 62432.19, 800, 'coinbase_rest');
  await expect(btc.locator('.tile-quote')).toContainText('定时');
  await expect(price).toHaveText('$62,432.19');
  await expect(btc.locator('.tile-quote')).not.toContainText('最新');
  send(socket, 62432.25, 500);
  await expect(btc.locator('.tile-quote')).toContainText('最新');
  await expect(price).toHaveText('$62,432.25');
  const config = page.getByRole('button', { name: '自定义看板' });
  await config.click();
  const toggle = page.getByRole('switch', { name: '显示最新报价' });
  await expect(toggle).toBeChecked();
  await toggle.click();
  await page.getByRole('button', { name: /保存选择/ }).click();
  await expect(cards.locator('.tile-quote')).toHaveCount(0);
  await expect(price).toHaveText(original!);
  await expect(page.locator('.dash-moves')).toContainText('周累计');
  await expect(page.locator('.dash-moves')).not.toContainText('62,432.25');
  await expect(page.locator('.dash-matrix')).not.toContainText('62,432.25');
  await expect.poll(() => closed.length).toBe(2);
  sockets.clear();
  await page.reload();
  await config.click();
  await expect(toggle).not.toBeChecked();
  expect(sockets.size).toBe(0);
});

test('subscribes to dashboard equities during market hours and never connects from a frozen report', async ({ page }) => {
  const { send, sockets, closed, subscribed, instruments } = await simulatedMarket(page, true);
  await expect.poll(() => sockets.has('XNAS:QQQ')).toBe(true);
  await expect.poll(() => [...subscribed].sort()).toEqual([...instruments].sort());
  send(sockets.get('XNAS:QQQ')!, 519.95, 2000, 'yfinance', -1.25);
  const cards = page.getByRole('list', { name: '主要市场观察' });
  const qqq = cards.getByRole('listitem').filter({ hasText: 'QQQ' });
  await expect(qqq.locator('.research-tile-price')).toHaveText('$519.95');
  await expect(qqq.locator('.tile-quote')).toContainText('Yahoo Finance');
  await expect(qqq.locator('.delta-badge')).toHaveText('−1.25%');
  await expect(qqq.locator('.delta-badge')).toHaveAttribute('title', '日涨跌');
  await expect(qqq).not.toContainText('已过期');
  await page.setViewportSize({ width: 360, height: 800 });
  await expect.poll(() => page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true);
  const report = await (await page.request.get('/api/v1/research/overview?period=weekly')).json();
  await page.goto('/history/' + report.id);
  await expect(cards).toBeVisible();
  await expect(cards.locator('.tile-quote')).toHaveCount(0);
  await expect(cards).not.toContainText('$519.95');
  await expect(page.locator('.dash-moves')).toContainText('周累计');
  await expect(page.locator('.dash-moves')).not.toContainText('519.95');
  await expect(page.locator('.dash-matrix')).not.toContainText('519.95');
  await expect.poll(() => closed.length).toBe(instruments.length);
});

test('shares trades with the ranking and matrix, including symbols outside the cards', async ({ page }) => {
  const { send, sockets, closed, subscribed, instruments } = await simulatedMarket(page, true, true);
  const moves = page.getByRole('region', { name: '市场涨跌' });
  const rows = moves.getByRole('link');
  const matrix = page.getByRole('region', { name: '市场观测矩阵' });
  const qqq = rows.filter({ hasText: 'QQQ' });
  await expect.poll(() => sockets.has('XNAS:SOXX') && sockets.has('XNAS:QQQ') && sockets.has('CRYPTO:BTC-USD')).toBe(true);
  await expect(page.locator('.research-tiles')).not.toContainText('SOXX');
  send(sockets.get('XNAS:QQQ')!, 513.15, 2000, 'yfinance', -1.25);
  send(sockets.get('XNAS:SOXX')!, 220.22, 2000, 'yfinance', 2);
  send(sockets.get('CRYPTO:BTC-USD')!, 60600, 2000);
  await expect(moves).toContainText('最新价');
  await expect(moves).not.toContainText('已过期');
  await expect(qqq.locator('.dash-move-price')).toHaveText('513.15');
  await expect(qqq.locator('.dash-move-value')).toHaveText('−1.25%');
  await expect(matrix.getByRole('row').filter({ hasText: 'SOXX' })).toContainText('220.22');
  await expect(matrix.getByRole('row').filter({ hasText: 'QQQ' })).toContainText('−1.25%');
  await expect(rows.first()).toContainText('SOXX');
  await expect(rows.nth(1)).toContainText('+1.00%');
  await expect(page.locator('.research-tiles')).toContainText('+1.00%');
  await expect(moves.locator('.dash-breadth')).toHaveText('2 涨1 跌5 暂缺');
  await moves.getByRole('button', { name: '按涨跌幅升序排列' }).click();
  await expect(rows.first()).toContainText('QQQ');
  send(sockets.get('XNAS:QQQ')!, 533.25, 500, 'alpaca_iex', 3.5);
  send(sockets.get('XNAS:QQQ')!, 505, 9000, 'yfinance', -4);
  await expect(rows.first()).toContainText('BTC/USD');
  await expect(rows.nth(2)).toContainText('QQQ');
  await expect(moves.locator('.dash-breadth')).toHaveText('3 涨0 跌5 暂缺');
  await expect(qqq.locator('.dash-move-price')).toHaveText('533.25');
  const matrixRow = matrix.getByRole('row').filter({ hasText: 'QQQ' });
  await expect(matrixRow).toContainText('533.25');
  await expect(matrixRow).toContainText('Alpaca IEX');
  await expect(matrixRow).not.toContainText('已过期');
  await expect(page.locator('.research-tiles')).toContainText('$533.25');
  const scopes = moves.getByRole('group', { name: '涨跌榜范围' });
  await scopes.getByRole('button', { name: '加密资产' }).click();
  await expect(page).toHaveURL('/?period=weekly&moves=crypto');
  await expect(rows).toHaveCount(2);
  await expect(qqq).toHaveCount(0);
  await expect(moves.locator('.dash-breadth')).toHaveText('1 涨0 跌1 暂缺');
  await scopes.getByRole('button', { name: '美股' }).click();
  await expect(rows).toHaveCount(6);
  await expect(qqq.locator('.dash-move-price')).toHaveText('533.25');
  await expect(moves.locator('.dash-breadth')).toHaveText('2 涨0 跌4 暂缺');
  await page.goBack();
  await expect(scopes.getByRole('button', { name: '加密资产' })).toHaveAttribute('aria-pressed', 'true');
  await scopes.getByRole('button', { name: '全部资产' }).click();
  await expect(page).toHaveURL('/?period=weekly');
  await expect(rows).toHaveCount(8);
  expect(closed).toEqual([]);
  expect(subscribed).toHaveLength(instruments.length);
  await page.setViewportSize({ width: 360, height: 800 });
  await expect.poll(() => page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true);
});

test('uses the same main price for polling and later live trades', async ({ page }) => {
  await page.route('**/api/v1/instruments/*/quote', route => route.fulfill({ json: {
    price: 506.81, dayChangePct: 0, asOf: new Date(tradingTime - 5000).toISOString(), source: 'finnhub',
  } }));
  const { send, sockets } = await simulatedMarket(page, true);
  const qqq = page.getByRole('list', { name: '主要市场观察' }).getByRole('listitem').filter({ hasText: 'QQQ' });
  const price = qqq.locator('.research-tile-price');
  await expect(price).toHaveText('$506.81');
  await expect(qqq.locator('.tile-quote')).toContainText('定时');
  await expect(qqq.locator('.delta-badge')).toHaveText('0.00%');
  await expect.poll(() => sockets.has('XNAS:QQQ')).toBe(true);
  send(sockets.get('XNAS:QQQ')!, 508.12, 100, 'alpaca_iex');
  await expect(price).toHaveText('$508.12');
  await expect(qqq.locator('.delta-badge')).toHaveCount(0);
  await expect(qqq).not.toContainText('506.81');
  const row = page.locator('.dash-move-row').filter({ hasText: 'QQQ' });
  await expect(row.locator('.dash-move-price')).toHaveText('508.12');
  await expect(row.locator('.dash-move-value')).toHaveText('—');
});

test('行情连接只重试当前标的，慢查询合并且恢复时不重连其他推送', async ({ page }) => {
  await page.setViewportSize({ width: 320, height: 720 });
  let release = () => {};
  const hold = new Promise<void>(resolve => { release = resolve; });
  const queries = new Map<string, number>();
  await page.route('**/api/v1/instruments/*/quote', async route => {
    const id = decodeURIComponent(route.request().url().split('/').at(-2)!);
    const count = (queries.get(id) ?? 0) + 1;
    queries.set(id, count);
    if (id !== 'XNAS:QQQ') return route.fulfill({ status: 200, body: 'null' });
    if (count === 1) { await hold; return route.fulfill({ status: 503 }); }
    if (count === 2) return route.fulfill({ status: 200, body: 'null' });
    return route.fulfill({ json: { source: 'yfinance', price: 501.25, dayChangePct: 2, asOf: new Date(tradingTime).toISOString() } });
  });
  const { sockets, closed, subscribed, instruments } = await simulatedMarket(page, true);
  await expect.poll(() => queries.size).toBe(instruments.length);
  await expect.poll(() => sockets.size).toBe(instruments.length);
  const open = page.getByRole('button', { name: '查看行情连接状态' });
  await open.click();
  const dialog = page.getByRole('dialog', { name: '行情连接' });
  const qqq = dialog.getByRole('listitem').filter({ hasText: 'QQQ' });
  const retry = qqq.getByRole('button', { name: '重试 QQQ 报价' });
  await expect(dialog.getByRole('listitem')).toHaveCount(instruments.length);
  await retry.click();
  await expect(retry).toBeDisabled();
  release();
  await expect(qqq).toContainText('查询失败');
  await retry.click();
  await expect(qqq).toContainText('暂无新报价');
  await retry.click();
  await expect(qqq).toContainText('501.25 USD');
  await expect(qqq).toContainText('Yahoo Finance');
  await expect(retry).toHaveCount(0);
  await expect.poll(() => dialog.evaluate(node => node.scrollWidth - node.clientWidth)).toBe(0);
  await page.keyboard.press('Escape');
  await expect(open).toBeFocused();
  await expect(page.locator('.trend-headline strong')).toHaveText('$501.25');
  expect(queries.get('XNAS:QQQ')).toBe(3);
  expect([...queries].filter(([id, n]) => id !== 'XNAS:QQQ' && n !== 1)).toEqual([]);
  expect(subscribed.length).toBe(instruments.length);
  expect(closed).toEqual([]);
});

test('keeps the demo dashboard entirely offline', async ({ page }) => {
  const sockets: string[] = [];
  page.on('websocket', socket => sockets.push(socket.url()));
  await page.goto('/?period=weekly');
  await expect(page.getByRole('list', { name: '主要市场观察' })).toBeVisible();
  await page.getByRole('button', { name: '自定义看板' }).click();
  await expect(page.getByRole('switch', { name: '显示最新报价' })).toHaveCount(0);
  expect(sockets).toEqual([]);
});

test('keeps the main price and reference live while a historical close is pinned', async ({ page }) => {
  const { send, sockets, subscribed } = await simulatedMarket(page, true);
  const trend = page.getByRole('region', { name: '行情走势' });
  const headline = trend.locator('.trend-headline');
  const plot = trend.getByRole('slider', { name: '查看 QQQ 每日收盘价' });
  await trend.getByRole('button', { name: '5日', exact: true }).click();
  await expect(trend.locator('.trend-volume i')).toHaveCount(6);
  await expect.poll(() => sockets.has('XNAS:QQQ')).toBe(true);
  const feed = sockets.get('XNAS:QQQ')!;
  send(feed, 307.54, 3000, 'yfinance', 1.22);
  await expect(headline.locator('strong')).toHaveText('$307.54');
  await expect(headline).toContainText('+1.22%');
  await plot.press('Home');
  await plot.press('Enter');
  const inspection = trend.locator('.trend-inspection');
  await expect(inspection).toContainText('已固定');
  const pinned = (await inspection.textContent())!;
  send(feed, 900.99, -90_000, 'yfinance', 89);
  send(feed, 310.75, 1000, 'yfinance', 2.01);
  await expect(headline.locator('strong')).toHaveText('$310.75');
  await expect(headline).toContainText('+2.01%');
  await expect(plot.locator('.trend-level')).toHaveText('310.75');
  await expect(inspection).toHaveText(pinned);
  await expect(plot).toHaveAttribute('aria-valuenow', '0');
  await expect(plot).toHaveAttribute('aria-valuemax', '5');
  await plot.press('Escape');
  await expect(plot).toHaveAttribute('aria-valuenow', '5');
  expect(subscribed.filter(id => id === 'XNAS:QQQ')).toHaveLength(1);
  await trend.getByRole('combobox', { name: '走势标的' }).selectOption('CRYPTO:BTC-USD');
  await expect(headline).not.toContainText('310.75');
  send(sockets.get('CRYPTO:BTC-USD')!, 60700.11, 1000);
  await expect(headline.locator('strong')).toHaveText('$60,700.11');
  await expect(headline.locator('.research-delta')).toHaveCount(0);
  await expect(plot).toHaveCount(0);
});

test('excludes prior and delayed returns while preserving the visible price, then uses the published close', async ({ page }) => {
  await page.clock.install({ time: new Date('2026-12-01T20:58:00Z') });
  const report: Report = await (await page.request.get('/api/v1/research/overview?period=weekly')).json();
  report.period = 'intraday';
  report.marks = report.marks.filter(m => m.id === 'XNAS:QQQ');
  Object.assign(report.marks[0], { value: 105, date: '2026-11-30', move: 5,
    asOf: '2026-11-30T21:00:00Z', source: 'yfinance', currentStatus: 'stale' });
  let open = true;
  await page.route('**/api/v1/research/screener*', route => open ? route.continue() : route.fulfill({ status: 503 }));
  await page.route('**/api/v1/instruments/*/intraday', route => route.fulfill({ json: {
    instrumentId: 'XNAS:QQQ', source: 'yfinance', sessionDate: '2026-12-01', intervalMinutes: 1, previousClose: 105,
    points: [{ phase: 'regular', asOf: '2026-12-01T20:56:00Z', price: 105 },
      { phase: 'regular', asOf: '2026-12-01T20:57:00Z', price: 106 }],
  } }));
  await page.route('**/api/v1/research/session', route => route.fulfill({ json: {
    isOpen: open, opensAt: '2026-12-01T14:30:00Z', closesAt: '2026-12-01T21:00:00Z',
    nextChangeAt: open ? '2026-12-01T21:00:00Z' : '2026-12-02T01:00:00Z',
    asOf: open ? '2026-12-01T20:58:00Z' : '2026-12-01T21:00:01Z', nextOpen: '2026-12-02T14:30:00Z',
    lastClose: open ? '2026-11-30T21:00:00Z' : '2026-12-01T21:00:00Z',
  } }));
  await page.route('**/api/v1/research/settings', route => route.fulfill({ json: { dataMode: 'live' } }));
  await page.route('**/api/v1/research/portfolio', route => route.fulfill({ json: { positions: [] } }));
  await page.route('**/api/v1/research/overview*', route => route.fulfill({ json: report }));
  await page.route('**/api/v1/research/status*', route => route.fulfill({ json: { reportId: report.id, markStatuses: {} } }));
  await page.route('**/api/v1/instruments/*/quote', route => route.fulfill({ contentType: 'application/json', body: 'null' }));
  let stream: WebSocketRoute | undefined;
  await page.routeWebSocket('**/api/v1/live/instruments/*', socket => { stream = socket; });
  await page.goto('/?period=intraday');
  const count = page.locator('.dash-breadth');
  const delta = page.locator('.research-tile .delta-badge');
  const price = page.locator('.trend-headline strong');
  await expect(price).toHaveText('$105.00');
  await expect(count).toContainText('1 暂缺');
  await expect(delta).toHaveCount(0);
  await expect.poll(() => !!stream).toBe(true);
  stream!.send(JSON.stringify({ source: 'yfinance', asOf: '2026-12-01T20:55:00Z', price: 106, dayChangePct: 0.95 }));
  await expect(price).toHaveText('$106.00');
  await expect(count).toContainText('1 暂缺');
  await expect(page.locator('.trend-headline')).toContainText('已延迟');
  stream!.send(JSON.stringify({ source: 'yfinance', asOf: '2026-12-01T20:58:00Z', price: 104, dayChangePct: null }));
  await expect(price).toHaveText('$104.00');
  await expect(count).toHaveText('0 涨1 跌');
  await expect(delta).toHaveText('−0.95%');
  const trend = page.getByRole('region', { name: '行情走势' });
  await trend.getByRole('button', { name: '展开图表' }).click();
  await trend.getByRole('button', { name: /查看日涨跌依据/ }).click();
  const dialog = page.getByRole('dialog', { name: /日涨跌依据/ });
  await expect(dialog).toContainText('较前收涨跌');
  await expect(dialog).toContainText('105.00 USD');
  await page.keyboard.press('Escape');
  await expect(dialog).toHaveCount(0);
  await expect(trend.getByRole('button', { name: '还原图表' })).toHaveAttribute('aria-pressed', 'true');
  open = false;
  report.id = 'published';
  Object.assign(report.marks[0], { date: '2026-12-01', asOf: '2026-12-01T21:00:00Z', value: 107.1, move: 2 });
  await page.clock.fastForward(121_000);
  await expect(price).toHaveText('$107.10');
  await expect(page.getByRole('button', { name: '重新加载走势' })).toBeVisible();
  await expect(page.getByRole('slider', { name: '查看 QQQ 分时价格' })).toBeVisible();
  await expect(count).toHaveText('1 涨0 跌');
  await expect(delta).toHaveText('+2.00%');
});

test('旧周报沿用原日线，数字资产的新成交按本机最近完整 UTC 日计算涨跌，换交易所后不混用前收', async ({ page }) => {
  await page.clock.install({ time: new Date('2026-12-21T15:15:00Z') });
  const report: Report = await (await page.request.get('/api/v1/research/overview?period=weekly')).json();
  const id = 'CRYPTO:BTC-USD';
  report.marks = report.marks.filter(mark => mark.id === id);
  Object.assign(report.marks[0], { value: 50000, asOf: '2026-12-19T00:00:00Z', date: '2026-12-18', source: 'coinbase', move: 7.5 });
  await page.route('**/api/v1/research/overview*', route => route.fulfill({ json: report }));
  await page.route('**/api/v1/research/session', route => route.fulfill({ json: {
    phase: 'intraday', asOf: '2026-12-21T15:15:00Z', lastClose: '2026-12-18T21:00:00Z', isOpen: true, nextChangeAt: '2026-12-21T21:00:00Z',
  } }));
  await page.route('**/api/v1/research/status*', route => route.fulfill({ json: { reportId: report.id, markStatuses: {} } }));
  await page.route('**/api/v1/research/settings', route => route.fulfill({ json: { dataMode: 'live', instruments: [id] } }));
  await page.route('**/api/v1/research/portfolio', route => route.fulfill({ json: { positions: [] } }));
  const reports: (string | null)[] = [];
  await page.route('**/api/v1/research/chart/**', route => {
    reports.push(new URL(route.request().url()).searchParams.get('reportId'));
    return route.continue();
  });
  await page.route('**/api/v1/research/watchlist', route => route.fulfill({ json: {
    reportId: 'b'.repeat(32), rows: [
      { instrumentId: id, assetClass: 'crypto', currency: 'USD', source: 'coinbase', status: 'fresh', symbol: 'BTC/USD',
        sessionDate: '2026-12-20', closeHistory: [{ sessionDate: '2026-12-19', close: 47000 }, { sessionDate: '2026-12-20', close: 46000 }] },
    ],
  } }));
  await page.route('**/api/v1/instruments/*/quote', route => route.fulfill({ contentType: 'application/json', body: 'null' }));
  let socket: WebSocketRoute | undefined;
  await page.routeWebSocket('**/api/v1/live/instruments/*', connected => { socket = connected; });
  await page.goto('/?view=market&period=weekly');
  const card = page.locator('.research-tile').first();
  await expect(card.locator('.research-tile-price')).toHaveText('$46,000.00');
  await expect(card.locator('.tile-quote')).toContainText('2026-12-20 收盘');
  await expect.poll(() => !!socket).toBe(true);
  socket!.send(JSON.stringify({ source: 'coinbase_rest', asOf: '2026-12-21T15:14:59Z', price: 46460, dayChangePct: null }));
  await expect(card.locator('.delta-badge')).toHaveText('+1.00%');
  await expect(page.locator('.dash-breadth')).toHaveText('1 涨0 跌');
  await expect(page.locator('.trend-headline')).toContainText('+1.00%');
  await expect(page.getByRole('slider', { name: '查看 BTC/USD 每日收盘价' })).toBeVisible();
  await expect.poll(() => reports).toEqual([report.id]);
  await page.getByRole('button', { name: /查看日涨跌依据/ }).click();
  const explanation = page.getByRole('dialog', { name: /日涨跌依据/ });
  await expect(explanation).toContainText('2026-12-20 收盘46,000.00 USD');
  await expect(explanation).toContainText('上一完整 UTC 日');
  await explanation.getByRole('button', { name: '关闭涨跌说明' }).click();
  socket!.send(JSON.stringify({ source: 'okx', asOf: '2026-12-21T15:15:00Z', price: 46461, dayChangePct: null }));
  await expect(card.locator('.research-tile-price')).toHaveText('$46,461.00');
  await expect(card.locator('.delta-badge')).toHaveCount(0);
  await expect(page.locator('.dash-breadth')).toHaveText('0 涨0 跌1 暂缺');
  expect(reports).toEqual([report.id]);
});

test('原来固定的盘中卡片跟随同一只股票报价，延迟分钟线只作为报告引用', async ({ page }) => {
  await page.addInitScript(() => {
    localStorage.setItem('richman.dashboard.favorites', JSON.stringify(['XNAS:QQQ:intraday', 'XNAS:QQQ']));
  });
  const report: Report = await (await page.request.get('/api/v1/research/overview?period=weekly')).json();
  const base = report.marks.find(mark => mark.id === 'XNAS:QQQ')!;
  Object.assign(base, { source: 'yfinance', value: 100, asOf: '2025-03-03T21:00:00Z', date: '2025-03-03' });
  report.period = 'intraday';
  report.marks = [base, { ...base, source: 'alpaca', value: 106.25, id: 'XNAS:QQQ:intraday',
    name: 'QQQ 盘中（延迟）', asOf: '2025-03-04T19:10:00Z', date: '2025-03-04' }];
  const streams: WebSocketRoute[] = [];
  await page.route('**/api/v1/research/settings', route => route.fulfill({ json: { dataMode: 'live' } }));
  await page.route('**/api/v1/research/overview*', route => route.fulfill({ json: report }));
  await page.route('**/api/v1/research/session', route => route.fulfill({ json: { isOpen: true, asOf: 'invalid' } }));
  await page.route('**/api/v1/research/portfolio', route => route.fulfill({ json: { positions: [] } }));
  await page.route('**/api/v1/research/status*', route => route.fulfill({ json: { reportId: report.id, markStatuses: {} } }));
  await page.route('**/api/v1/instruments/*/quote', route => route.fulfill({ contentType: 'application/json', body: 'null' }));
  await page.routeWebSocket('**/api/v1/live/instruments/*', socket => { streams.push(socket); });
  await page.goto('/?period=intraday');
  await expect.poll(() => streams.length).toBe(1);
  streams[0].send(JSON.stringify({ source: 'yfinance', price: 109.8, asOf: new Date().toISOString(), dayChangePct: 9.8 }));
  const cards = page.getByRole('list', { name: '主要市场观察' });
  await expect(cards.getByRole('listitem')).toHaveCount(1);
  await expect(cards.locator('.research-tile-price')).toHaveText('$109.80');
  await expect(page.locator('.dash-matrix')).toContainText('报告留档 · 分钟线');
  await expect(page.locator('.dash-matrix')).toContainText('106.25');
  await page.getByRole('button', { name: '自定义看板' }).click();
  const dialog = page.getByRole('dialog', { name: '自定义看板' });
  await expect(dialog.getByRole('button', { name: 'QQQ', exact: true })).toHaveAttribute('aria-pressed', 'true');
  await expect(dialog).not.toContainText('QQQ 盘中（延迟）');
});

test('系统设置同步停用各标签页的报价，保存其他看板偏好不会覆盖最新设置', async ({ page, context }) => {
  const { send, sockets, subscribed, closed, instruments } = await simulatedMarket(page, true);
  const id = 'XNAS:QQQ';
  const price = page.getByRole('list', { name: '主要市场观察' }).getByRole('listitem')
    .filter({ hasText: 'QQQ' }).locator('.research-tile-price');
  await expect.poll(() => subscribed.length).toBe(instruments.length);
  const initial = await price.innerText();
  send(sockets.get(id)!, 519.95, 2_000, 'yfinance');
  await expect(price).toHaveText('$519.95');
  await page.getByRole('button', { name: '自定义看板' }).click();

  const settings = await context.newPage();
  const writes: string[] = [];
  settings.on('request', request => {
    if (request.method() !== 'GET') writes.push(request.url());
  });
  await settings.route('**/api/v1/research/settings', async route => {
    const data = await (await route.fetch()).json();
    await route.fulfill({ json: { ...data, dataMode: 'live' } });
  });
  await settings.goto('/settings?section=features');
  const toggle = settings.getByRole('switch', { name: '显示最新报价' });
  await expect(toggle).toBeChecked();
  await toggle.click();
  await expect(page.getByRole('switch', { name: '显示最新报价' })).not.toBeChecked();
  await page.getByRole('button', { name: /保存选择/ }).click();
  await expect.poll(() => [...closed].sort()).toEqual([...instruments].sort());
  await expect(price).toHaveText(initial);
  await expect(toggle).not.toBeChecked();
  await page.getByRole('button', { name: '恢复最新报价' }).click();
  await expect(toggle).toBeChecked();
  await expect.poll(() => subscribed.length).toBe(2 * instruments.length);
  await expect(price).toHaveText(initial);
  send(sockets.get(id)!, 521.11, 1000, 'yfinance');
  await expect(price).toHaveText('$521.11');
  expect(writes).toEqual([]);
  await settings.close();
});

test.describe('跨时区读数', () => {
  test.use({ timezoneId: 'Asia/Shanghai' });
  test('首页情报和行情使用相同的 UTC 时间标注，避免本地跨日', async ({ page }) => {
    await page.route('**/api/v1/research/overview*', async route => {
      const report: Report = await (await route.fetch()).json();
      await route.fulfill({ json: { ...report, events: [
        { ...report.events[0], title: '收盘后公告', publishedAt: '2026-12-01T21:30:00Z' },
      ] } });
    });
    await page.goto('/?period=weekly');
    const card = page.locator('.research-list-item').filter({ hasText: '收盘后公告' });
    await expect(card.locator('p.research-meta time').first()).toHaveText('2026-12-01 21:30 UTC');
  });
});

test('行情连接批量核对在订报价，待更新过滤排除已收盘和已恢复标的，不触发报告', async ({ page }) => {
  await page.setViewportSize({ width: 320, height: 680 });
  let round = 0;
  let release!: () => void;
  const blocked = new Promise<void>(resolve => { release = resolve; });
  const requests: string[][] = [[], [], [], []];
  const writes: string[] = [];
  page.on('request', request => {
    if (request.url().includes('/api/v1/') && request.method() !== 'GET') writes.push(request.url());
  });
  await page.route('**/api/v1/instruments/*/quote', async route => {
    const id = decodeURIComponent(route.request().url().split('/').at(-2)!);
    requests[round].push(id);
    if (!round && !id.startsWith('CRYPTO:')) return route.fulfill({ json: {
      source: 'yfinance', price: 117, dayChangePct: 2, asOf: '2026-12-02T21:00:00Z',
    } });
    if (!round) return route.fulfill({ body: 'null' });
    if (round === 1 && id.includes('ETH')) return route.fulfill({ status: 503 });
    if (round === 1) await blocked;
    if (round === 2) return route.fulfill({ body: 'null' });
    return route.fulfill({ json: { source: 'coinbase', price: id.includes('BTC') ? 55667.1 : 2345.78,
      dayChangePct: 2, asOf: '2026-12-03T02:59:54Z' } });
  });
  const { closed, subscribed } = await simulatedMarket(page, false);
  // The old report needs one overnight close reconciliation. Only crypto keeps updating.
  await expect.poll(() => requests[0].length).toBe(8);
  await expect(page.locator('.dash-move-row').filter({ hasText: 'QQQ' })).toContainText('117.00');
  await page.getByRole('button', { name: '查看行情连接状态' }).click();
  const dialog = page.getByRole('dialog', { name: '行情连接' });
  const pending = dialog.getByRole('checkbox', { name: /只看待更新/ });
  await expect(pending).toHaveAccessibleName('只看待更新（2）');
  await expect(dialog.getByRole('listitem').filter({ hasText: 'QQQ' })).toHaveCount(1);
  round++;
  const btc = dialog.getByRole('listitem').filter({ hasText: 'BTC/USD' });
  await btc.getByRole('button', { name: /重试/ }).click();
  await dialog.getByRole('button', { name: '批量查询' }).click();
  await expect(pending).toBeDisabled();
  await expect.poll(() => requests[1].length).toBe(2);
  release();
  await expect(dialog).toContainText('本次查询 2 项 · 收到报价 1 · 暂缺 0 · 失败 1');
  await expect(btc).toContainText('55,667.10 USD');
  await pending.check();
  const rows = dialog.getByRole('listitem');
  await expect(rows).toHaveCount(1);
  await expect(rows).toContainText('ETH/USD');
  round++;
  await dialog.getByRole('button', { name: '重试待更新' }).click();
  await expect(dialog).toContainText('收到报价 0 · 暂缺 1 · 失败 0');
  round++;
  await dialog.getByRole('button', { name: '重试待更新' }).click();
  await expect(dialog).toContainText('当前没有待更新的报价');
  await expect(dialog.getByRole('button', { name: '重试待更新' })).toBeDisabled();
  await expect.poll(() => dialog.evaluate(node => node.scrollWidth <= node.clientWidth)).toBe(true);
  await page.keyboard.press('Escape');
  await expect(page.locator('.dash-move-row').filter({ hasText: 'BTC/USD' })).toContainText('55,667.10');
  await page.getByRole('button', { name: '主图查看 ETH/USD' }).click();
  await expect(page.locator('.trend-headline strong')).toHaveText('$2,345.78');
  expect(requests[1].sort()).toEqual(['CRYPTO:BTC-USD', 'CRYPTO:ETH-USD']);
  expect(requests[2]).toEqual(['CRYPTO:ETH-USD']);
  expect(requests[3]).toEqual(['CRYPTO:ETH-USD']);
  expect(subscribed).toHaveLength(2);
  expect(closed).toEqual([]);
  expect(writes).toEqual([]);
});
