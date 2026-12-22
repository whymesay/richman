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
      case 6: return route.fulfill({ json: settled });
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
  await result.getByRole('button', { name: '重新核对兑付' }).click();
  await expect(result.getByText('100%', { exact: true })).toBeVisible();
  await expect(result.getByRole('button')).toHaveCount(0);
  expect(reads).toBe(6);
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

test('refresh errors and unrelated market payloads never displace known rules or the active order book', async ({ page }) => {
  let reads = 0;
  await page.clock.install();
  await page.route(detailUrl, route => {
    if (++reads === 2) return route.fulfill({ status: 503, json: {} });
    if (reads === 3) return route.fulfill({ json: { ...settled, conditionId: '0x' + 'd'.repeat(64) } });
    return route.fulfill({ json: reads === 1 ? open : settled });
  });
  await page.routeWebSocket(socketUrl, socket => socket.send(JSON.stringify(quotes)));
  await page.goto(detailPath);
  await expect(page.getByText('实时盘口已连接')).toBeVisible();
  await page.clock.fastForward(61_000);
  const notice = page.locator('.page-refresh-notice');
  await expect(notice).toContainText('市场详情刷新失败');
  await notice.getByRole('button', { name: '重新读取' }).click();
  await expect.poll(() => reads).toBe(3);
  await expect(notice.getByRole('button', { name: '重新读取' })).toBeEnabled();
  await expect(page.getByText('按样例结果结算。')).toBeVisible();
  await expect(page.getByRole('heading', { name: '市场隐含概率' })).toBeVisible();
  await page.evaluate(() => window.dispatchEvent(new Event('online')));
  await expect(page.getByRole('heading', { name: '结算结果' })).toBeVisible();
  await expect(notice).toHaveCount(0);
  await page.clock.fastForward(121_000);
  expect(reads).toBe(4);
});

test('断线核对采用更新的交易中盘口，陈旧恢复结果不覆盖价格或已确认规则', async ({ page }) => {
  let reads = 0;
  let feed: WebSocketRoute | undefined;
  await page.clock.install({ time: new Date('2026-12-02T20:01:00Z') });
  const book = (second: number, price: number) => ({
    ...quotes.outcomes[0], bookAt: `2026-12-02T20:00:${second}Z`, impliedProbability: price, price,
  });
  await page.route(detailUrl, route => {
    reads++;
    if (reads === 1) return route.fulfill({ json: { ...open, clarifications: ['已发布更正'] } });
    return route.fulfill({ json: { ...open, rulesText: null,
      outcomes: [reads === 2 ? book(30, .65) : book(10, .31), open.outcomes[1]] } });
  });
  await page.routeWebSocket(socketUrl, socket => {
    feed = socket;
    socket.send(JSON.stringify({ type: 'quotes', outcomes: [book(15, .52)] }));
  });
  await page.goto(detailPath);
  const panel = page.getByRole('region', { name: '市场隐含概率' });
  await expect(panel).toContainText('52%');
  await feed!.close({ code: 1013 });
  await expect(panel).toContainText('65%');
  await page.clock.runFor(2_500);
  await expect.poll(() => reads).toBe(3);
  await expect(panel).toContainText('65%');
  await expect(page.getByText('按样例结果结算。')).toBeVisible();
  await expect(page.getByText('已发布更正')).toBeVisible();
  feed!.send(JSON.stringify({ type: 'quotes', outcomes: [book(45, .71)] }));
  await expect(panel).toContainText('71%');
});

test('到达预定结束时间立即收起跟踪入口，保留规则，不推断结算', async ({ page }) => {
  await page.clock.install({ time: new Date('2026-12-02T20:00:00Z') });
  await page.route(detailUrl, route => route.fulfill({ json: { ...open, marketEndUtc: '2026-12-02T20:00:08Z' } }));
  await page.routeWebSocket(socketUrl, socket => socket.send(JSON.stringify(quotes)));
  await page.goto(detailPath);
  const track = page.getByRole('link', { name: '跟踪这个问题' });
  await expect(track).toBeVisible();
  await page.clock.fastForward(9_000);
  await expect(track).toHaveCount(0);
  await expect(page.getByText(/已到预定结束时间/)).toBeVisible();
  await expect(page.getByText('按样例结果结算。')).toBeVisible();
  await expect(page.getByText('待结算', { exact: true })).toBeVisible();
  await expect(page.getByRole('heading', { name: '结算结果' })).toHaveCount(0);
});

test('浏览器禁用 WebSocket 时盘口保留规则，仍能核对结算', async ({ page }) => {
  await page.addInitScript(() => {
    Object.defineProperty(window, 'WebSocket', { value: class {
      constructor() { throw new DOMException('blocked by browser', 'SecurityError'); }
    } });
  });
  let reads = 0;
  await page.route(detailUrl, route => route.fulfill({ json: ++reads === 1 ? open : settled }));
  await page.goto(detailPath);
  await expect(page.getByRole('heading', { name: '结算结果' })).toBeVisible();
  await expect(page.getByText('100%', { exact: true })).toBeVisible();
  await expect(page.getByText('按样例结果结算。')).toBeVisible();
  expect(reads).toBe(2);
});
