import { expect, test } from '@playwright/test';
import type { WebSocketRoute } from '@playwright/test';
import type { LatestQuote, Overview } from '../src/stocks/contract';

function tick(price: number, time: string, source = 'alpaca_iex'): LatestQuote {
  return { source, price, asOf: `2026-12-01T15:${time}Z`, dayChangePct: null };
}

test('the quote and chart share the newest trade across late responses, reconnects and instrument switches', async ({ page }) => {
  const sockets: WebSocketRoute[] = [];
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
      await route.fulfill({ json: tick(122, '02:00', 'finnhub') });
    } else {
      await route.fulfill({ json: tick(141, '00:00', 'finnhub') });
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
  sockets[0].send(JSON.stringify(tick(121, '01:00')));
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
