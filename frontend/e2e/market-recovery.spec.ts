import { expect, test } from '@playwright/test';
import type { WebSocketRoute } from '@playwright/test';
import type { MarketDetail, MarketLiveMessage } from '../src/prediction-markets/contract';

const condition = `0x${'1'.repeat(64)}`;
const detailUrl = `**/api/v1/prediction-markets/${condition}`;
const socketUrl = `**/api/v1/live/prediction-markets/${condition}`;
const detailPath = `/prediction-markets/${condition}`;
const open: MarketDetail = {
  conditionId: condition, question: '离线结算恢复样例', source: 'polymarket', tradingStatus: 'open', resolutionStatus: 'pending',
  eventTitle: null, eventSlug: null, marketSlug: null, marketUrl: null, marketEndUtc: null, outcomeLabels: ['Yes', 'No'],
  rulesText: '按样例结果结算。', clarifications: null, resolutionSourceName: null, resolutionSourceUrls: [], settlementResult: null,
  outcomes: [{ label: 'Yes', assetId: '1' }, { label: 'No', assetId: '2' }],
};
const resolved: MarketLiveMessage = { type: 'resolved', winningOutcome: 'Yes', resolvedAt: '2026-12-02T20:00:00Z' };
const settled: MarketDetail = {
  ...open, tradingStatus: 'closed', resolutionStatus: 'settled',
  settlementResult: { winningOutcome: 'Yes', resolvedAt: resolved.resolvedAt, payouts: [
    { label: 'Yes', fraction: 1 }, { label: 'No', fraction: 0 },
  ] },
};
const quotes: MarketLiveMessage = { type: 'quotes', outcomes: [
  { label: 'Yes', assetId: '1', method: 'midpoint', impliedProbability: 0.5, bestBid: 0.49, bestAsk: 0.51, lastTradePrice: null },
] };

test('rechecks a missed settlement after the socket reconnects', async ({ page }) => {
  let reads = 0;
  const sockets: WebSocketRoute[] = [];
  await page.clock.install();
  await page.route(detailUrl, (route) => route.fulfill({ json: ++reads < 4 ? open : settled }));
  await page.routeWebSocket(socketUrl, (socket) => {
    sockets.push(socket);
    socket.send(JSON.stringify(quotes));
  });
  await page.goto(detailPath);
  await expect(page.getByText('实时盘口已连接')).toBeVisible();
  await sockets[0].close({ code: 1013 });
  await expect.poll(() => reads).toBe(2);
  await page.clock.runFor(2_500);
  await expect.poll(() => reads).toBe(3);
  await expect(page.getByText('实时盘口已连接')).toBeVisible();
  await page.clock.fastForward(61_500);
  await expect(page.getByRole('heading', { name: '结算结果' })).toBeVisible();
  await expect(page.getByText('100%', { exact: true })).toBeVisible();
  await expect(page.getByRole('heading', { name: '市场隐含概率' })).toHaveCount(0);
  expect(reads).toBe(4);
});

test('recovers missing payouts on a settled initial load and stops polling', async ({ page }) => {
  let reads = 0;
  await page.clock.install();
  await page.route(detailUrl, route => route.fulfill({
    json: ++reads === 1 ? { ...settled, settlementResult: null } : settled,
  }));
  await page.goto(detailPath);
  await expect(page.getByText('100%', { exact: true })).toBeVisible();
  await page.clock.fastForward(180_000);
  expect(reads).toBe(2);
});

test('retains the winner through late payout data and stops after bounded retries', async ({ page }) => {
  let reads = 0;
  const sockets: WebSocketRoute[] = [];
  await page.clock.install();
  await page.route(detailUrl, (route) => {
    switch (++reads) {
      case 1: return route.fulfill({ json: open });
      case 2: return route.fulfill({ status: 503 });
      case 3: return route.fulfill({ json: { ...open, tradingStatus: 'closed' } });
      default: return route.fulfill({ json: { ...settled, settlementResult: null } });
    }
  });
  await page.routeWebSocket(socketUrl, (socket) => { sockets.push(socket); });
  await page.goto(detailPath);
  await expect(page.getByRole('heading', { name: '市场隐含概率' })).toBeVisible();
  await expect.poll(() => sockets.length).toBe(1);
  sockets[0].send(JSON.stringify(resolved));
  await sockets[0].close({ code: 1000 });
  const result = page.getByRole('region', { name: '结算结果' });
  await expect(result.getByText('获胜结果')).toContainText('Yes');
  await expect.poll(() => reads).toBe(2);
  await page.clock.runFor(2_500);
  await expect.poll(() => reads).toBe(3);
  for (const attempt of [4, 5]) {
    await page.clock.fastForward(61_500);
    await expect.poll(() => reads).toBe(attempt);
  }
  await expect(result.getByText('获胜结果')).toContainText('Yes');
  await expect(result.getByText('官方兑付数据暂不可用。')).toBeVisible();
  await page.clock.fastForward(180_000);
  expect(reads).toBe(5);
});

test('ignores an older book on reconnect without losing the other token', async ({ page }) => {
  const sockets: WebSocketRoute[] = [];
  await page.route(detailUrl, route => route.fulfill({ json: open }));
  await page.routeWebSocket(socketUrl, socket => { sockets.push(socket); });
  await page.goto(detailPath);
  await expect.poll(() => sockets.length).toBe(1);
  const quote = (second: number, price: number) => ({
    ...quotes.outcomes[0], bookAt: `2026-12-02T20:00:0${second}Z`, impliedProbability: price, price,
  });
  sockets[0].send(JSON.stringify({ type: 'quotes', outcomes: [
    quote(5, .62), { ...quote(5, .38), assetId: '2', label: 'No' },
  ] }));
  await expect(page.getByText('62%', { exact: true })).toBeVisible();
  await sockets[0].close({ code: 1013 });
  await expect.poll(() => sockets.length).toBe(2);
  sockets[1].send(JSON.stringify({ type: 'quotes', outcomes: [quote(2, .43)] }));
  await expect(page.getByText('实时盘口已连接')).toBeVisible();
  await expect(page.getByText('62%', { exact: true })).toBeVisible();
  await expect(page.getByText('38%', { exact: true })).toBeVisible();
  sockets[1].send(JSON.stringify({ type: 'quotes', outcomes: [quote(6, .66)] }));
  await expect(page.getByText('66%', { exact: true })).toBeVisible();
});
