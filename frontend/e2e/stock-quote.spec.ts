import { expect, test } from '@playwright/test';
import type { WebSocketRoute } from '@playwright/test';
import type { LatestQuote, Overview } from '../src/stocks/contract';

const openSession = {
  isOpen: true, phase: 'intraday', extended: null, asOf: '2026-12-01T15:00:00Z',
  opensAt: '2026-12-01T14:30:00Z', closesAt: '2026-12-01T21:00:00Z',
  lastClose: '2026-11-30T21:00:00Z', nextChangeAt: '2026-12-01T21:00:00Z', nextOpen: '2026-12-02T14:30:00Z',
};

function tick(price: number, time: string, source = 'alpaca_iex'): LatestQuote {
  return { source, price, asOf: `2026-12-01T15:${time}Z`, dayChangePct: null };
}

test('the quote and chart share the newest trade across late responses, reconnects and instrument switches', async ({ page }) => {
  await page.clock.setFixedTime(new Date('2026-12-01T15:05:20Z'));
  const sockets: WebSocketRoute[] = [];
  await page.route('**/api/v1/research/session', route => route.fulfill({ json: openSession }));
  let release = () => {};
  const pending = new Promise<void>((resolve) => { release = resolve; });
  await page.route('**/api/v1/instruments/*/overview', async (route) => {
    const response = await route.fetch();
    const overview: Overview = await response.json();
    overview.marketMeta.source = 'massive';
    await route.fulfill({ json: overview });
  });
  await page.route('**/api/v1/instruments/*/quote', async (route) => {
    if (route.request().url().includes('AAPL')) {
      await pending;
      await route.fulfill({ json: tick(122, '03:56', 'finnhub') });
    } else {
      await route.fulfill({ json: tick(141, '04:10', 'finnhub') });
    }
  });
  await page.routeWebSocket('**/api/v1/live/instruments/*', (socket) => { sockets.push(socket); });
  await page.goto('/stocks/XNAS%3AAAPL');
  const chart = page.getByRole('group', { name: '日 K 交互图表' });
  const header = page.getByRole('region', { name: '行情概览' }).locator('.stock-latest-quote');
  async function expectPrice(value: string, source: string) {
    await expect(header).toContainText(`${value} USD`);
    await expect(header).toContainText(source);
    await expect(chart).toHaveAccessibleDescription(`最新价 ${value} USD`);
  }

  await expect(chart).toBeVisible();
  await expect.poll(() => sockets.length).toBe(1);
  sockets[0].send(JSON.stringify(tick(121, '03:55')));
  await expectPrice('121.00', 'Alpaca IEX');
  release();
  await expectPrice('122.00', 'Finnhub');

  sockets[0].send(JSON.stringify(tick(124, '04:00.000900')));
  sockets[0].send(JSON.stringify(tick(123, '04:00.000100')));
  await expectPrice('124.00', 'Alpaca IEX');
  await sockets[0].close({ code: 1013 });
  await expect.poll(() => sockets.length).toBe(2);
  await expectPrice('124.00', 'Alpaca IEX');
  sockets[1].send(JSON.stringify(tick(123, '03:00')));
  await expect(page.getByText('实时行情已连接')).toBeVisible();
  await expectPrice('124.00', 'Alpaca IEX');
  sockets[1].send(JSON.stringify(tick(125, '05:00')));
  await expectPrice('125.00', 'Alpaca IEX');

  await page.getByRole('button', { name: /选择标的/ }).click();
  await page.getByRole('option', { name: /MSFT/ }).click();
  await expect(page.getByRole('heading', { name: 'MSFT', exact: true })).toBeVisible();
  await expectPrice('141.00', 'Finnhub');
});

test('historical selection never moves the primary price and a silent live stream triggers a price check', async ({ page }) => {
  const sockets: WebSocketRoute[] = [];
  let requests = 0;
  await page.clock.install({ time: new Date('2026-12-01T15:00:00Z') });
  await page.route('**/api/v1/research/session', route => route.fulfill({ json: openSession }));
  const overview: Overview = await (await page.request.get('/api/v1/instruments/XNAS%3AAAPL/overview')).json();
  overview.marketMeta.source = 'massive';
  await page.route('**/api/v1/instruments/*/overview', route => route.fulfill({ json: overview }));
  await page.route('**/api/v1/instruments/*/quote', route => {
    requests++;
    return route.fulfill({ json: requests === 1 ? tick(121, '00:00') : tick(125, '01:41', 'finnhub') });
  });
  await page.routeWebSocket('**/api/v1/live/instruments/*', socket => { sockets.push(socket); });
  await page.goto('/stocks/XNAS%3AAAPL');
  const quote = page.getByRole('region', { name: '行情概览' });
  await expect(quote.locator('.stock-price-reading')).toHaveText('121.00 USD');
  await expect.poll(() => sockets.length).toBe(1);
  sockets[0].send(JSON.stringify({ ...tick(124, '00:01'), dayChangePct: -0.75 }));
  await expect(quote.locator('.stock-price-reading')).toHaveText('124.00 USD');
  await expect(quote).toContainText('0.75%');
  await page.getByRole('button', { name: '上一交易日' }).click();
  const date = page.getByLabel('选定交易日');
  const past = await date.inputValue();
  await expect(quote.locator('.stock-price-reading')).toHaveText('124.00 USD');
  // Complete the 60-second reads before advancing beyond their network timeouts.
  await Promise.all([
    page.waitForResponse('**/api/v1/research/session'),
    page.waitForResponse('**/api/v1/instruments/*/overview'),
    page.clock.fastForward(70_000),
  ]);
  expect(requests).toEqual(1);
  await page.clock.fastForward(38_000);
  await expect(quote.locator('.stock-price-reading')).toHaveText('125.00 USD');
  await expect(quote).toContainText('定时查询');
  await expect(quote).not.toContainText('0.75%');
  await expect(date).toHaveValue(past);
  sockets[0].send(JSON.stringify(tick(126, '01:48')));
  await expect(quote.locator('.stock-price-reading')).toHaveText('126.00 USD');
  await expect(date).toHaveValue(past);
});

test('in demo mode the quote keeps the last completed close when moving back in time', async ({ page }) => {
  const requests: string[] = [];
  page.on('request', request => { if (request.url().endsWith('/quote')) requests.push(request.url()); });
  await page.goto('/stocks/XNAS%3AAAPL');
  const quote = page.getByRole('region', { name: '行情概览' });
  await expect(quote).toContainText('收盘价');
  const primary = await quote.locator('.stock-price-reading').innerText();
  const date = await page.getByLabel('选定交易日').inputValue();
  await page.getByRole('button', { name: '上一交易日' }).click();
  await expect(page.getByLabel('选定交易日')).not.toHaveValue(date);
  await expect(quote).toContainText(date);
  await expect(quote.locator('.stock-price-reading')).toHaveText(primary);
  expect(requests).toEqual([]);
});

test('refresh keeps the working chart and selection, but never shows a brief across snapshots', async ({ page }) => {
  const failures: string[] = [];
  page.on('pageerror', err => failures.push(err.message));
  await page.clock.install({ time: new Date('2026-12-01T15:00:00Z') });
  const data: Overview = await (await page.request.get('/api/v1/instruments/XNAS%3AAAPL/overview')).json();
  data.marketMeta.source = 'yfinance';
  const sent: string[] = [];
  let reads = 0;
  await page.route('**/api/v1/research/session', route => route.fulfill({ json: openSession }));
  await page.route('**/api/v1/instruments/*/overview', route => {
    reads++;
    return route.fulfill({ json: data });
  });
  await page.routeWebSocket('**/api/v1/live/instruments/*', () => {});
  await page.route('**/api/v1/instruments/*/quote', route => route.fulfill({ json: tick(932.78, '00:00') }));
  await page.route('**/api/v1/instruments/*/brief', route => {
    sent.push(route.request().postDataJSON().snapshotId);
    return route.fulfill({ json: { snapshotId: data.snapshotId, observations: [
      { text: '来自原快照的解读', evidenceIds: [sent.length === 1 ? data.evidence[0].id : 'different-evidence'] },
    ], risks: [], nextChecks: [], limitations: [] } });
  });
  await page.goto('/stocks/XNAS%3AAAPL');
  await page.getByRole('button', { name: '近 1 月' }).click();
  await page.getByRole('button', { name: '上一交易日' }).click();
  const date = await page.getByLabel('选定交易日').inputValue();
  const average = page.getByRole('button', { name: 'SMA20' });
  await average.click();
  const chart = page.getByRole('group', { name: '日 K 交互图表' });
  const canvas = await chart.locator('canvas').first().elementHandle();
  await expect(chart).toHaveAccessibleDescription('最新价 932.78 USD');
  const generate = page.getByRole('region', { name: '行情概览' }).getByRole('button', { name: /生成解读/ });
  await generate.click();
  await expect(page.getByText('来自原快照的解读')).toBeVisible();
  const previous = data.snapshotId;
  data.snapshotId = '2'.repeat(64);
  await page.clock.fastForward(61_000);
  await expect.poll(() => reads).toBe(2);
  await expect(page.getByText('来自原快照的解读')).toHaveCount(0);
  await expect(average).toHaveAttribute('aria-pressed', 'false');
  await expect(page.getByLabel('选定交易日')).toHaveValue(date);
  await expect(page.getByRole('button', { name: '近 1 月' })).toHaveAttribute('aria-pressed', 'true');
  expect(await canvas!.evaluate(node => node.isConnected)).toBe(true);
  await generate.click();
  await expect(page.getByText(/引用与当前快照不匹配/)).toBeVisible();
  await expect(page.getByText('来自原快照的解读')).toHaveCount(0);
  expect(sent).toEqual([previous, data.snapshotId]);
  expect(failures).toEqual([]);
});

test('收盘成交、盘后分钟价与正式日线依次接管主报价，过期时保留有效收盘价', async ({ page }) => {
  await page.clock.install({ time: new Date('2026-12-01T21:00:20Z') });
  const close = '2026-12-01T21:00:00Z';
  const data: Overview = await (await page.request.get('/api/v1/instruments/XNAS%3AAAPL/overview')).json();
  data.marketMeta.source = 'yfinance';
  data.marketMeta.through = '2026-11-30T21:00:00Z';
  data.bars.at(-1)!.sessionDate = '2026-11-30';
  data.indicators.at(-1)!.sessionDate = '2026-11-30';
  await page.route('**/api/v1/instruments/*/overview', route => route.fulfill({ json: data }));
  await page.route('**/api/v1/research/session', route => route.fulfill({ json: {
    phase: 'close', extended: 'afterhours', isOpen: false, lastClose: close, asOf: '2026-12-01T21:00:20Z',
    opensAt: '2026-12-01T14:30:00Z', closesAt: close, nextChangeAt: '2026-12-02T01:00:00Z', nextOpen: '2026-12-02T14:30:00Z',
  } }));
  const regular = { source: 'yfinance', price: 120, asOf: '2026-12-01T21:00:02Z', dayChangePct: -1 };
  let next: LatestQuote | null = regular;
  let polls = 0;
  await page.route('**/api/v1/instruments/*/quote?extended=true', route => {
    polls++;
    return route.fulfill({ contentType: 'application/json', body: JSON.stringify(next) });
  });
  await page.goto('/stocks/XNAS%3AAAPL');
  const header = page.getByRole('region', { name: '行情概览' });
  await expect(header).toContainText('收市成交');
  await expect(header).toContainText('120.00 USD');
  next = { ...regular, session: 'afterhours', price: 123, asOf: '2026-12-01T21:01:00Z', regularClose: regular };
  await page.clock.fastForward(46_000);
  await expect(header).toContainText('盘后价');
  await expect(header).toContainText('123.00 USD');
  await expect(header).toContainText('较当日收盘 120.00 USD');
  await expect(header.locator('.stock-after-hours strong')).toHaveText('+2.50%');
  next = null;
  await page.clock.fastForward(91_000);
  await expect(header).toContainText('120.00 USD');
  await expect(header).toContainText('暂无盘后报价');
  await expect(header).not.toContainText('123.00 USD');
  data.bars.at(-1)!.sessionDate = '2026-12-01';
  data.bars.at(-1)!.close = 121.75;
  data.indicators.at(-1)!.sessionDate = '2026-12-01';
  data.marketMeta.through = close;
  next = regular;
  await page.clock.fastForward(61_000);
  await expect(header).toContainText('收盘价');
  await expect(header).toContainText('121.75 USD');
  await expect(header).not.toContainText('120.00 USD');
  expect(polls).toBeGreaterThanOrEqual(4);
});

test('推送停滞且查询暂时失败时显示延迟状态，恢复联网立即更新', async ({ page }) => {
  await page.clock.install({ time: new Date('2026-12-01T15:00:00Z') });
  const data = await (await page.request.get('/api/v1/instruments/XNAS%3AAAPL/overview')).json();
  data.marketMeta.source = 'alpaca_iex';
  await page.route('**/api/v1/instruments/*/overview', route => route.fulfill({ json: data }));
  await page.route('**/api/v1/research/session', route => route.fulfill({ json: openSession }));
  let connected = false;
  let stream: WebSocketRoute | undefined;
  await page.routeWebSocket('**/api/v1/live/instruments/*', socket => { stream = socket; });
  await page.route('**/api/v1/instruments/*/quote', route => connected
    ? route.fulfill({ json: tick(125, '01:41') }) : route.fulfill({ status: 503 }));
  await page.goto('/stocks/XNAS%3AAAPL');
  const header = page.getByRole('region', { name: '行情概览' });
  await expect.poll(() => !!stream).toBe(true);
  const chart = page.getByRole('group', { name: '日 K 交互图表' });
  stream!.send(JSON.stringify({ ...tick(120, '00:00'), dayChangePct: 2 }));
  await expect(header).toContainText('实时行情已连接');
  await expect(header).toContainText('+2.00%');
  await expect(chart).toHaveAccessibleDescription('最新价 120.00 USD');
  await page.clock.fastForward(101_000);
  await expect(header).toContainText('延迟报价');
  await expect(header).toContainText('120.00 USD');
  await expect(header).not.toContainText('实时行情已连接');
  await expect(header.locator('.stock-latest-change')).toHaveCount(0);
  await expect(chart).not.toHaveAttribute('aria-description');
  await header.getByRole('button', { name: '重试 AAPL 报价' }).click();
  await expect(header).toContainText('查询失败');
  connected = true;
  await page.evaluate(() => window.dispatchEvent(new Event('online')));
  await expect(header).toContainText('125.00 USD');
  await expect(chart).toHaveAccessibleDescription('最新价 125.00 USD');
  await expect(header).not.toContainText('延迟报价');
  await expect(header.getByRole('button', { name: '重试 AAPL 报价' })).toHaveCount(0);
});

test('日线刷新故障和旧快照保留选中日期，最新成交继续更新，网络恢复后清除提示', async ({ page }) => {
  await page.clock.install({ time: new Date('2026-12-01T15:00:00Z') });
  const data: Overview = await (await page.request.get('/api/v1/instruments/XNAS%3AAAPL/overview')).json();
  data.marketMeta.source = 'yfinance';
  let reads = 0;
  let socket: WebSocketRoute | undefined;
  await page.route('**/api/v1/research/session', route => route.fulfill({ json: openSession }));
  await page.route('**/api/v1/instruments/*/overview', route => {
    if (++reads === 2) return route.fulfill({ status: 503, json: {} });
    if (reads === 3) return route.fulfill({ json: { ...data, bars: data.bars.slice(0, -1) } });
    if (reads === 4) return route.fulfill({ json: { ...data, instrument: { ...data.instrument, id: 'XNAS:QQQ' } } });
    return route.fulfill({ json: data });
  });
  await page.route('**/api/v1/instruments/*/quote', route => route.fulfill({ json: tick(208.52, '00:00') }));
  await page.routeWebSocket('**/api/v1/live/instruments/*', ws => { socket = ws; });
  await page.goto('/stocks/XNAS%3AAAPL');
  await page.getByRole('button', { name: '上一交易日' }).click();
  const date = await page.getByLabel('选定交易日').inputValue();
  const chart = page.getByRole('group', { name: '日 K 交互图表' });
  const canvas = await chart.locator('canvas').first().elementHandle();
  await expect(chart).toHaveAccessibleDescription('最新价 208.52 USD');
  await page.clock.fastForward(61_000);
  const notice = page.locator('.page-refresh-notice');
  await expect(notice).toContainText('日线与新闻刷新失败');
  socket!.send(JSON.stringify(tick(210.25, '01:01')));
  await expect(chart).toHaveAccessibleDescription('最新价 210.25 USD');
  for (const expected of [3, 4]) {
    await notice.getByRole('button', { name: '重新读取' }).click();
    await expect.poll(() => reads).toBe(expected);
    await expect(notice.getByRole('button', { name: '重新读取' })).toBeEnabled();
    await expect(page.getByLabel('选定交易日')).toHaveValue(date);
  }
  await page.evaluate(() => window.dispatchEvent(new Event('online')));
  await expect(notice).toHaveCount(0);
  expect(reads).toBe(5);
  expect(await canvas?.isVisible()).toBe(true);
  await expect(chart).toHaveAccessibleDescription('最新价 210.25 USD');
  await expect(page.getByLabel('选定交易日')).toHaveValue(date);
});

test('可查看发布者日涨跌和同源前收差异，说明随报价更新且关闭后返回原控件', async ({ page }) => {
  await page.setViewportSize({ width: 320, height: 700 });
  await page.clock.setFixedTime(new Date('2026-12-01T15:01:00Z'));
  const overview: Overview = await (await page.request.get('/api/v1/instruments/XNAS%3AAAPL/overview')).json();
  overview.marketMeta.source = 'yfinance';
  const latest = overview.bars.at(-1)!;
  const basis = latest.close;
  await page.route('**/api/v1/research/session', route => route.fulfill({ json: {
    ...openSession, lastClose: latest.sessionDate + 'T21:00:00Z',
  } }));
  await page.route('**/api/v1/instruments/*/overview', route => route.fulfill({ json: overview }));
  await page.route('**/api/v1/instruments/*/quote', route => route.fulfill({ json: {
    ...tick(basis * 1.08, '00:57', 'yfinance'), dayChangePct: 9.25,
  } }));
  let socket: WebSocketRoute | undefined;
  await page.routeWebSocket('**/api/v1/live/instruments/*', current => { socket = current; });
  await page.goto('/stocks/XNAS%3AAAPL');
  const trigger = page.getByRole('button', { name: /查看日涨跌依据/ });
  await expect(trigger).toContainText('+9.25%');
  await trigger.click();
  const dialog = page.getByRole('dialog', { name: 'AAPL · 日涨跌依据' });
  await expect(dialog).toContainText('行情源日涨跌+9.25%');
  await expect(dialog).toContainText('较归档收盘+8.00%');
  await expect(dialog).toContainText(latest.sessionDate + ' 收盘');
  await expect(dialog).toContainText('Yahoo Finance');
  await expect(dialog.evaluate(el => el.scrollWidth <= el.clientWidth)).resolves.toBe(true);
  await expect.poll(() => !!socket).toBe(true);
  socket!.send(JSON.stringify(tick(basis * 1.05, '00:59', 'yfinance')));
  await expect(dialog).toContainText('较前收涨跌+5.00%');
  await expect(dialog).not.toContainText('行情源日涨跌');
  await page.keyboard.press('Escape');
  await expect(dialog).toHaveCount(0);
  await expect(trigger).toBeFocused();
  await expect(trigger).toContainText('+5.00%');
});

test('关闭报价后个股只显示日线，显式恢复才查询报价和提供分时选项', async ({ page }) => {
  await page.addInitScript(() => localStorage.setItem('richman.dashboard.quotes', 'false'));
  const sockets: WebSocketRoute[] = [];
  let requests = 0;
  await page.clock.setFixedTime(new Date('2026-12-01T15:00:00Z'));
  await page.route('**/api/v1/research/session', route => route.fulfill({ json: openSession }));
  const overview: Overview = await (await page.request.get('/api/v1/instruments/XNAS%3AAAPL/overview')).json();
  overview.marketMeta.source = 'massive';
  await page.route('**/api/v1/instruments/*/overview', route => route.fulfill({ json: overview }));
  await page.route('**/api/v1/instruments/*/quote', route => {
    requests++;
    return route.fulfill({ json: tick(321, '00:00') });
  });
  await page.routeWebSocket('**/api/v1/live/instruments/*', socket => { sockets.push(socket); });
  await page.goto('/stocks/XNAS%3AAAPL');
  const header = page.getByRole('region', { name: '行情概览' });
  const intraday = page.getByRole('button', { name: '查看分时' });
  await expect(header).toContainText('收盘价');
  await expect(intraday).toHaveCount(0);
  expect(sockets).toHaveLength(0);
  expect(requests).toBe(0);
  await page.getByRole('button', { name: '恢复最新报价' }).click();
  await expect(header.locator('.stock-price-reading')).toHaveText('321.00 USD');
  await expect(intraday).toBeVisible();
  await expect.poll(() => sockets.length).toBe(1);
  expect(requests).toBe(1);
});

test('浏览器禁用 WebSocket 时个股仍可查询报价、刷新主价和图表', async ({ page }) => {
  await page.addInitScript(() => {
    Object.defineProperty(window, 'WebSocket', { value: class {
      constructor() { throw new DOMException('blocked by browser', 'SecurityError'); }
    } });
  });
  await page.clock.install({ time: new Date(openSession.asOf) });
  const path = '/api/v1/instruments/XNAS%3AAAPL';
  const overview: Overview = await (await page.request.get(path + '/overview')).json();
  overview.marketMeta.source = 'yfinance';
  const errors: string[] = [];
  page.on('pageerror', error => errors.push(error.message));
  await page.route('**' + path + '/overview', route => route.fulfill({ json: overview }));
  await page.route('**/api/v1/research/session', route => route.fulfill({ json: openSession }));
  let read = 0;
  await page.route('**' + path + '/quote', route => route.fulfill({
    json: ++read === 1 ? tick(212, '00:00', 'yfinance') : tick(213.8, '00:15', 'yfinance'),
  }));
  await page.goto('/stocks/XNAS%3AAAPL');
  const header = page.getByRole('region', { name: '行情概览' });
  await expect(header).toContainText('212.00 USD');
  await expect(header).toContainText('定时查询');
  await page.clock.fastForward(16_000);
  await expect(header).toContainText('213.80 USD');
  await expect(page.getByRole('group', { name: '日 K 交互图表' })).toHaveAccessibleDescription('最新价 213.80 USD');
  expect(read).toBe(2);
  expect(errors).toEqual([]);
});
