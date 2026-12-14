import { expect, test } from '@playwright/test';
import type { Page, WebSocketRoute } from '@playwright/test';
import type { Report } from '../src/research/contract';

async function simulatedMarket(page: Page, open: boolean) {
  const sockets = new Map<string, WebSocketRoute>();
  const closed: string[] = [];
  await page.route('**/api/v1/research/session', async route => {
    const data = await (await route.fetch()).json();
    await route.fulfill({ json: { ...data, isOpen: open } });
  });
  await page.route('**/api/v1/research/settings', async route => {
    const data = await (await route.fetch()).json();
    await route.fulfill({ json: { ...data, dataMode: 'live' } });
  });
  await page.route('**/api/v1/research/overview*', async route => {
    const data: Report = await (await route.fetch()).json();
    for (const mark of data.marks) {
      if (mark.category === 'equity') mark.source = 'yfinance';
      if (mark.category === 'crypto') mark.source = 'coinbase';
    }
    await route.fulfill({ json: data });
  });
  await page.routeWebSocket('**/api/v1/live/instruments/*', socket => {
    const id = decodeURIComponent(socket.url().split('/').at(-1)!);
    sockets.set(id, socket);
    socket.onClose(() => closed.push(id));
  });
  await page.goto('/?period=weekly');
  return { sockets, closed };
}

function send(socket: WebSocketRoute, price: number, age: number, source = 'coinbase') {
  socket.send(JSON.stringify({ price, source, asOf: new Date(Date.now() - age).toISOString(), dayChangePct: null }));
}

test('separates the latest trade from archived closes, handles out-of-order messages and remembers opt-out', async ({ page }) => {
  const { sockets, closed } = await simulatedMarket(page, false);
  const cards = page.getByRole('list', { name: '主要市场观察' });
  await expect(cards.getByText('美股休市')).toHaveCount(2);
  await expect.poll(() => [...sockets.keys()].sort()).toEqual(['CRYPTO:BTC-USD', 'CRYPTO:ETH-USD']);
  const btc = cards.getByRole('listitem').filter({ hasText: 'BTC/USD' });
  const close = btc.locator('.research-tile-price');
  const original = await close.textContent();
  const socket = sockets.get('CRYPTO:BTC-USD')!;
  send(socket, 59000.23, 150000);
  await expect(btc).toContainText('已延迟');
  send(socket, 62431.17, 1000);
  send(socket, 11000.56, 5000);
  await expect(btc.locator('.tile-quote')).toContainText('$62,431.17');
  await expect(btc.locator('.tile-quote')).toContainText('最新');
  send(socket, 62432.19, 800, 'coinbase_rest');
  await expect(btc.locator('.tile-quote')).toContainText('定时');
  await expect(btc.locator('.tile-quote')).toContainText('$62,432.19');
  await expect(btc.locator('.tile-quote')).not.toContainText('最新');
  send(socket, 62432.25, 500);
  await expect(btc.locator('.tile-quote')).toContainText('最新');
  await expect(close).toHaveText(original!);
  const config = page.getByRole('button', { name: '自定义看板' });
  await config.click();
  const toggle = page.getByRole('switch', { name: '显示最新报价' });
  await expect(toggle).toBeChecked();
  await toggle.click();
  await page.getByRole('button', { name: /保存选择/ }).click();
  await expect(cards.locator('.tile-quote')).toHaveCount(0);
  await expect.poll(() => closed.length).toBe(2);
  sockets.clear();
  await page.reload();
  await config.click();
  await expect(toggle).not.toBeChecked();
  expect(sockets.size).toBe(0);
});

test('subscribes to selected equities during market hours and never connects from a frozen report', async ({ page }) => {
  const { sockets, closed } = await simulatedMarket(page, true);
  await expect.poll(() => sockets.size).toBe(4);
  send(sockets.get('XNAS:QQQ')!, 519.95, 2000, 'yfinance');
  const cards = page.getByRole('list', { name: '主要市场观察' });
  const live = cards.locator('.tile-quote').filter({ hasText: 'Yahoo Finance' });
  await expect(live).toContainText('$519.95');
  await page.setViewportSize({ width: 360, height: 800 });
  await expect.poll(() => page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true);
  const report = await (await page.request.get('/api/v1/research/overview?period=weekly')).json();
  await page.goto('/history/' + report.id);
  await expect(cards).toBeVisible();
  await expect(cards.locator('.tile-quote')).toHaveCount(0);
  await expect.poll(() => closed.length).toBe(4);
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
