import { expect, test } from '@playwright/test';
import type { Page, WebSocketRoute } from '@playwright/test';
import type { Report } from '../src/research/contract';

const priceAt = '2025-01-10T21:00:00Z';
const position = {
  instrumentId: 'XNAS:QQQ', quantity: 2, entryPrice: 100, leverage: 2, sector: '指数', thesisId: null,
  verifiedClose: false, priceAt, priceDate: '2025-01-10', status: 'stale', source: 'yfinance', currency: 'USD',
  close: 90, marketValue: 180, unrealizedPnl: -20, unrealizedReturnRatio: -0.1, day: null,
};

async function mockLedger(page: Page, symbol = position.instrumentId, holding = position) {
  const sockets: WebSocketRoute[] = [];
  const base = await (await page.request.get('/api/v1/research/portfolio')).json();
  const settings = await (await page.request.get('/api/v1/research/settings')).json();
  await page.route('**/api/v1/research/settings', async route => {
    await route.fulfill({ json: { ...settings, dataMode: 'live' } });
  });
  await page.route('**/api/v1/research/session', route => route.fulfill({ json: { isOpen: true } }));
  await page.route('**/api/v1/research/overview*', async route => {
    const report: Report = await (await route.fetch()).json();
    for (const mark of report.marks) {
      if (mark.id === position.instrumentId) Object.assign(mark, { source: 'yfinance', asOf: priceAt });
    }
    await route.fulfill({ json: report });
  });
  await page.route('**/api/v1/research/portfolio', async route => {
    const positions = [{ ...holding, instrumentId: symbol }];
    await route.fulfill({ json: { ...base, revision: 10, positions, analysis: { ...base.analysis, positions,
      missingPositionCount: 0, demoPositionCount: 0, demoByCurrency: {}, byCurrency: { USD: {
        marketValue: holding.marketValue, oldestPriceAt: holding.priceAt, latestPriceAt: holding.priceAt,
        stalePositionCount: holding.status === 'stale' ? 1 : 0,
        pricedPositionCount: 1, sectorExposures: {}, dailyAttributions: [], scenarioImpacts: {},
      } } } } });
  });
  await page.route('**/api/v1/research/wealth?*', route => route.fulfill({ json: {
    current: { demo: false, currency: 'CNY', positionRevision: 10, revision: 5, totals: null, rates: [], items: [
      { category: 'cash', id: 'a', name: '现金账户', source: 'manual', value: 200, amount: 200, currency: 'CNY' },
      { category: 'liability', id: 'b', name: '借款', source: 'manual', value: 50, amount: 50, currency: 'CNY' },
      { category: 'equity', id: symbol, name: symbol.split(':')[1], source: 'yfinance', value: null,
        amount: 180, currency: 'USD', excluded: 'stale_quote', updatedAt: priceAt },
    ] }, history: [], version: '1'.repeat(64),
  } }));
  await page.route('**/api/v1/research/fx?*', route => route.fulfill({ json: {
    base: 'USD', quote: 'CNY', status: 'fresh', source: 'frankfurter', points: [{ day: '2026-01-05', rate: 7 }],
  } }));
  await page.route('**/api/v1/instruments/*/quote', route => route.fulfill({ body: 'null', contentType: 'application/json' }));
  await page.routeWebSocket('**/api/v1/live/instruments/*', socket => {
    if (decodeURIComponent(socket.url().split('/').at(-1)!) === symbol) sockets.push(socket);
  });
  return sockets;
}

function trade(socket: WebSocketRoute, price: number, age = 100) {
  socket.send(JSON.stringify({ price, source: 'yfinance', asOf: new Date(Date.now() - age).toISOString(), dayChangePct: 1 }));
}

for (const route of ['/?view=portfolio&period=weekly', '/portfolio']) {
  test('revalues holdings and floating profits on ' + route, async ({ page }) => {
    const home = route.startsWith('/?');
    const sockets = await mockLedger(page, home ? 'XNAS:QQQ' : 'XNAS:AAPL');
    await page.goto(route);
    const panel = page.locator('.portfolio-glance');
    await expect(panel.locator('.finance-number')).toHaveText('180.00');
    await expect.poll(() => sockets.length).toBe(1);
    trade(sockets[0], 120, 1200);
    await expect(panel.locator('.finance-number')).toHaveText('240.00');
    await expect(panel.locator('.glance-performance')).toContainText('+40.00（+20.00%）');
    if (home) await expect(page.locator('.research-tiles')).toContainText('$120.00');
    trade(sockets[0], 75);
    trade(sockets[0], 110, 1800);
    await expect(panel.locator('.finance-number')).toHaveText('150.00');
    await expect(panel.locator('.glance-performance')).toContainText('−25.00%');
    await expect(panel).not.toContainText('过期行情');
    expect(sockets).toHaveLength(1);
    if (!home) {
      await expect(page.locator('.record-value')).toContainText('150.00');
      await expect(page.locator('.record-profit')).toContainText('-50.00');
      await expect(page.locator('.portfolio-asof')).toContainText('75.00');
      await page.setViewportSize({ width: 360, height: 800 });
      await expect.poll(() => page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true);
    } else {
      await page.getByRole('button', { name: '自定义看板' }).click();
      await page.getByRole('switch', { name: '显示最新报价' }).click();
      await page.getByRole('button', { name: /保存选择/ }).click();
      await expect(panel.locator('.finance-number')).toHaveText('180.00');
    }
  });
}

for (const route of ['/?view=wealth&period=weekly', '/wealth']) {
  test('revalues assets with FX without overwriting the closing snapshot on ' + route, async ({ page }) => {
    const sockets = await mockLedger(page, 'XNAS:AAPL');
    await page.goto(route);
    const value = page.locator('.wealth-number');
    await expect(value).toHaveText('待估值');
    await expect.poll(() => sockets.length).toBe(1);
    trade(sockets[0], 120, 1000);
    await expect(value).toHaveText('1,830.00');
    trade(sockets[0], 75);
    await expect(value).toHaveText('1,200.00');
    await expect(page.locator('.wealth-totals')).toContainText('1,250.00');
    if (route === '/wealth') {
      await expect(page.getByRole('button', { name: '记录收盘快照' })).toBeDisabled();
      await expect(page.getByRole('row').filter({ hasText: 'AAPL' })).toContainText('1,050.00');
    }
    await page.getByRole('button', { name: '隐藏净资产金额' }).click();
    await expect(value).not.toContainText('1,200.00');
  });
}

test('a missing period can show the watchlist and a live position on the same stream, recovering from failure', async ({ page }) => {
  const sockets = await mockLedger(page);
  let attempts = 0;
  let posts = 0;
  await page.route('**/api/v1/research/run', route => { posts++; return route.abort(); });
  await page.route('**/api/v1/research/overview*', route => route.fulfill({ body: 'null', contentType: 'application/json' }));
  await page.route('**/api/v1/research/status*', route => route.fulfill({ json: { reportId: null, runningPeriod: null } }));
  await page.route('**/api/v1/research/watchlist', route => {
    if (++attempts === 1) return route.fulfill({ status: 503 });
    return route.fulfill({ json: { rows: [
      { instrumentId: 'XNAS:QQQ', symbol: 'QQQ', assetClass: 'equity', name: 'QQQ', currency: 'USD',
        sessionDate: null, source: null, closeHistory: [], return1Pct: null },
    ] } });
  });
  await page.goto('/?view=portfolio&period=premarket');
  const glance = page.getByRole('region', { name: '自选行情' });
  const amount = page.locator('.portfolio-glance .finance-number');
  await expect(page.getByRole('heading', { name: '暂无盘前报告' })).toBeVisible();
  await expect.poll(() => sockets.length).toBe(1);
  trade(sockets[0], 125, 2000);
  await expect(amount).toHaveText('250.00');
  await glance.getByRole('button', { name: '重试自选行情' }).click();
  await expect(glance).toContainText('125.00');
  await expect(glance.getByRole('link', { name: 'QQQ', exact: true })).toHaveAttribute('href', '/stocks/XNAS%3AQQQ');
  trade(sockets[0], 129.44);
  await expect(amount).toHaveText('258.88');
  await expect(glance.getByRole('region', { name: '市场涨跌' })).toContainText('129.44');
  await expect(glance.locator('.trend-headline')).toContainText('129.44');
  await expect(glance.getByRole('list', { name: '主要市场观察' })).toContainText('129.44');
  await page.getByRole('button', { name: '自定义看板' }).click();
  await page.getByRole('switch', { name: '显示最新报价' }).click();
  await page.getByRole('button', { name: '保存看板' }).click();
  await expect(amount).toHaveText('180.00');
  await expect(glance).toHaveCount(0);
  expect(attempts).toEqual(2);
  expect(sockets).toHaveLength(1);
  expect(posts).toEqual(0);
});

for (const verified of [true, false]) test(`提前收市后用较新的推送成交替换盘后分钟价估值，失效时恢复收盘，账本${verified ? '已更新' : '尚未更新'}`, async ({ page }) => {
  await page.clock.install({ time: new Date('2026-11-27T18:01:15Z') });
  const sockets = await mockLedger(page, 'XNAS:QQQ', verified ? { ...position, verifiedClose: true,
    priceDate: '2026-11-27', priceAt: '2026-11-27T18:00:00Z', close: 105, marketValue: 210, status: 'fresh',
    unrealizedPnl: 10, unrealizedReturnRatio: 0.05 } : position);
  const report: Report = await (await page.request.get('/api/v1/research/overview?period=weekly')).json();
  report.marks = report.marks.filter(mark => mark.id === 'XNAS:QQQ');
  Object.assign(report.marks[0], { source: 'yfinance', asOf: '2026-11-27T18:00:00Z', date: '2026-11-27', value: 105 });
  await page.route('**/api/v1/research/overview*', route => route.fulfill({ json: report }));
  await page.route('**/api/v1/research/session', route => route.fulfill({ json: {
    phase: 'close', isOpen: false, extended: 'afterhours', asOf: '2026-11-27T18:01:15Z', lastClose: '2026-11-27T18:00:00Z',
    opensAt: '2026-11-27T14:30:00Z', closesAt: '2026-11-27T18:00:00Z', nextChangeAt: '2026-11-28T01:00:00Z',
    nextOpen: '2026-11-30T14:30:00Z',
  } }));
  let attempts = 0;
  await page.route('**/api/v1/instruments/*/quote?extended=true', route => {
    if (attempts++ > 0) return route.fulfill({ status: 503 });
    return route.fulfill({ json: {
      price: 107, source: 'yfinance', session: 'afterhours', dayChangePct: 7, asOf: '2026-11-27T18:01:00Z',
    } });
  });
  await page.goto('/?view=portfolio&period=weekly');
  const tile = page.locator('.research-tile');
  const amount = page.locator('.portfolio-glance .finance-number');
  await expect(tile.locator('.tile-quote')).toContainText('盘后');
  await expect(tile.locator('.research-tile-price')).toHaveText('$107.00');
  await expect(amount).toHaveText('214.00');
  await expect(page.locator('.glance-performance')).toContainText('+14.00（+7.00%）');
  if (verified) await expect(page.locator('.glance-move')).toHaveText('盘后变动+4.00（+1.90%）');
  else await expect(page.locator('.glance-move')).toHaveCount(0);
  await expect(page.locator('.dash-move-price')).toHaveText('107.00');
  await expect.poll(() => sockets.length).toBe(1);
  sockets[0].send(JSON.stringify({ price: 110, source: 'yfinance', session: 'afterhours', kind: 'trade',
    asOf: '2026-11-27T18:01:15Z', dayChangePct: 10, previousClose: 100 }));
  await expect(amount).toHaveText('220.00');
  await expect(tile.locator('.research-tile-price')).toHaveText('$110.00');
  await expect(page.locator('.dash-move-price')).toHaveText('110.00');
  await expect(page.locator('.glance-performance')).toContainText('+20.00（+10.00%）');
  if (verified) await expect(page.locator('.glance-move')).toHaveText('盘后变动+10.00（+4.76%）');
  else await expect(page.locator('.glance-move')).toHaveCount(0);
  await page.clock.fastForward(92_000);
  await expect(tile.locator('.research-tile-price')).toHaveText('$105.00');
  await expect(tile.locator('.tile-quote')).toContainText('2026-11-27 收盘');
  await expect(amount).toHaveText('210.00');
  await expect(page.locator('.glance-move')).toHaveCount(0);
  await expect(page.locator('.glance-performance')).toContainText('+10.00（+5.00%）');
  expect(sockets).toHaveLength(1);
});

for (const section of ['portfolio', 'wealth']) {
  test(section + ' 保留上次账本并继续按新价格计价，重新读取不会重复订阅', async ({ page }) => {
    const sockets = await mockLedger(page, 'XNAS:AAPL');
    let fail = false;
    let lost = 0;
    await page.route('**/api/v1/research/' + section + '*', route => {
      if (!fail) return route.fallback();
      lost++;
      return route.fulfill({ status: 503, json: {} });
    });
    const wealth = section === 'wealth';
    await page.goto('/' + section);
    const value = page.locator(wealth ? '.wealth-number' : '.portfolio-glance .finance-number');
    await expect.poll(() => sockets.length).toBe(1);
    trade(sockets[0], 120, 1200);
    await expect(value).toHaveText(wealth ? '1,830.00' : '240.00');
    fail = true;
    await page.evaluate(() => window.dispatchEvent(new Event('online')));
    const notice = page.locator('.page-refresh-notice');
    await expect(notice).toContainText('账本刷新失败');
    await expect(value).toHaveText(wealth ? '1,830.00' : '240.00');
    trade(sockets[0], 75);
    await expect(value).toHaveText(wealth ? '1,200.00' : '150.00');
    if (wealth) {
      await page.getByRole('button', { name: '添加余额' }).click();
      const dialog = page.getByRole('dialog');
      await dialog.getByLabel('名称', { exact: true }).fill('编辑中的草稿');
      await expect(notice.getByRole('button')).toHaveCount(0);
      await page.evaluate(() => window.dispatchEvent(new Event('online')));
      await expect(dialog.getByLabel('名称', { exact: true })).toHaveValue('编辑中的草稿');
      await page.keyboard.press('Escape');
      await expect(dialog).toHaveCount(0);
    }
    expect(lost).toBe(1);
    fail = false;
    await notice.getByRole('button', { name: '重新读取' }).click();
    await expect(notice).toHaveCount(0);
    await expect(value).toHaveText(wealth ? '1,200.00' : '150.00');
    expect(sockets).toHaveLength(1);
  });
}

test('个人首页网络抖动时保留持仓，汇率标明历史参考，恢复后自动重算', async ({ page }) => {
  const sockets = await mockLedger(page);
  let blocked = false;
  await page.route('**/api/v1/research/portfolio', route => blocked ? route.fulfill({ status: 503 }) : route.fallback());
  await page.route('**/api/v1/research/fx?*', route => blocked ? route.fulfill({ status: 503 }) : route.fallback());
  await page.goto('/?view=portfolio&period=weekly');
  const fx = page.getByRole('region', { name: '汇率换算' });
  const value = page.locator('.portfolio-glance .finance-number');
  await expect(fx.getByLabel('换算结果（CNY）')).toHaveText('7,000.00');
  await expect.poll(() => sockets.length).toBe(1);
  trade(sockets[0], 120, 1500);
  await expect(value).toHaveText('240.00');
  blocked = true;
  await page.evaluate(() => window.dispatchEvent(new Event('online')));
  await expect(page.getByText(/持仓账本刷新失败/)).toBeVisible();
  await expect(fx).toContainText('汇率刷新失败');
  await expect(fx.getByLabel('换算结果（CNY）')).toHaveText('7,000.00');
  await expect(page.locator('.portfolio-glance .finance-equivalent')).toHaveCount(0);
  trade(sockets[0], 133);
  await expect(value).toHaveText('266.00');
  blocked = false;
  await page.evaluate(() => window.dispatchEvent(new Event('online')));
  await expect(page.getByText(/持仓账本刷新失败/)).toHaveCount(0);
  await expect(fx).not.toContainText('汇率刷新失败');
  await expect(page.locator('.portfolio-glance .finance-equivalent')).toContainText('1,862.00 CNY');
  await expect(value).toHaveText('266.00');
  expect(sockets).toHaveLength(1);
});

test('成本浮盈和较前收变动分开，隐藏金额时两项都不暴露', async ({ page }) => {
  const lastClose = '2026-12-18T21:00:00Z';
  await page.clock.install({ time: new Date('2026-12-21T15:00:00Z') });
  const sockets = await mockLedger(page, 'XNAS:AAPL', { ...position, verifiedClose: true, priceDate: '2026-12-18', priceAt: lastClose });
  await page.route('**/api/v1/research/session', route => route.fulfill({ json: {
    isOpen: true, lastClose, opensAt: '2026-12-21T14:30:00Z', closesAt: '2026-12-21T21:00:00Z', asOf: '2026-12-21T15:00:00Z',
  } }));
  await page.goto('/portfolio');
  await expect.poll(() => sockets.length).toBe(1);
  sockets[0].send(JSON.stringify({ price: 95, source: 'yfinance', asOf: '2026-12-21T15:00:00Z', dayChangePct: 5.56 }));
  await expect(page.locator('.portfolio-glance .finance-number')).toHaveText('190.00');
  await expect(page.locator('.glance-performance')).toContainText('-10.00（−5.00%）');
  await expect(page.locator('.glance-move')).toContainText('+10.00（+5.56%）');
  await expect(page.locator('.record-value')).toContainText('较前收 +10.00');
  await expect(page.locator('.portfolio-asof strong')).toHaveText('95.00 USD');
  await page.setViewportSize({ width: 320, height: 744 });
  await expect.poll(() => page.locator('.portfolio-positions').evaluate(el => el.scrollWidth - el.clientWidth)).toBe(0);
  await page.getByRole('button', { name: '隐藏持仓金额' }).click();
  await expect(page.locator('.glance-move')).toHaveCount(0);
  await expect(page.locator('.glance-performance')).not.toContainText('10.00');
  await expect(page.locator('.record-value')).toHaveCount(0);
});

test('设置故障不会启用未经确认的实时报价，核对成功后再次失败也不会重置持仓价格', async ({ page }) => {
  const sockets = await mockLedger(page, 'XNAS:AAPL');
  let blocked = true;
  await page.route('**/api/v1/research/settings', route => blocked
    ? route.fulfill({ status: 503, json: {} }) : route.fallback());
  await page.goto('/portfolio');
  const value = page.locator('.portfolio-glance .finance-number');
  await expect(value).toHaveText('180.00');
  await expect(page.getByText(/暂时无法确认行情设置/)).toBeVisible();
  expect(sockets).toHaveLength(0);
  blocked = false;
  await page.getByRole('button', { name: '重新读取行情设置' }).click();
  await expect.poll(() => sockets.length).toBe(1);
  trade(sockets[0], 121, 1500);
  await expect(value).toHaveText('242.00');
  blocked = true;
  await page.evaluate(() => window.dispatchEvent(new Event('online')));
  await expect(page.getByText(/行情设置刷新失败/)).toBeVisible();
  await expect(value).toHaveText('242.00');
  trade(sockets[0], 123);
  await expect(value).toHaveText('246.00');
  blocked = false;
  await page.getByRole('button', { name: '重新读取行情设置' }).click();
  await expect(page.getByText(/行情设置刷新失败/)).toHaveCount(0);
  expect(sockets).toHaveLength(1);
  await expect(value).toHaveText('246.00');
});

test('没有研究报告和已存持仓时，可按自选报价试算盈亏，带入录入页继续跟随最新价格', async ({ page }) => {
  const sockets = await mockLedger(page);
  const base = await (await page.request.get('/api/v1/research/portfolio')).json();
  const writes: string[] = [];
  page.on('request', request => {
    if (request.method() !== 'GET') writes.push(request.url());
  });
  await page.route('**/api/v1/research/portfolio', route => route.fulfill({ json: {
    ...base, positions: [], analysis: { ...base.analysis, positions: [], byCurrency: {}, demoByCurrency: {} },
  } }));
  await page.route('**/api/v1/research/overview*', route => route.fulfill({ body: 'null', contentType: 'application/json' }));
  await page.route('**/api/v1/research/status*', route => route.fulfill({ json: { reportId: null, runningPeriod: null } }));
  await page.route('**/api/v1/research/watchlist', route => route.fulfill({ json: { rows: [
    { instrumentId: 'XNAS:QQQ', symbol: 'QQQ', assetClass: 'equity', name: 'QQQ', currency: 'USD',
      sessionDate: null, source: null, closeHistory: [], return1Pct: null },
  ] } }));
  await page.goto('/?view=portfolio&period=premarket');
  const estimate = page.getByRole('region', { name: '持仓试算' });
  await expect(estimate.getByLabel('试算标的')).toHaveValue('XNAS:QQQ');
  await expect(estimate.getByLabel('试算市值')).toHaveText('— USD');
  await expect.poll(() => sockets.length).toBe(1);
  trade(sockets[0], 120, 1500);
  await estimate.getByLabel('试算数量').fill('2.5');
  await expect(estimate.getByLabel('试算市值')).toHaveText('300.00 USD');
  await expect(estimate).not.toContainText('浮动盈亏');
  await estimate.getByLabel('试算单位成本').fill('0');
  await expect(estimate.getByRole('alert')).toContainText('请输入有效的正数成本');
  await expect(estimate.getByRole('link', { name: '带入录入页' })).toHaveCount(0);
  await estimate.getByLabel('试算单位成本').fill('100');
  await expect(estimate).toContainText('+50.00 USD · +20.00%');
  trade(sockets[0], 95);
  await expect(estimate.getByLabel('试算市值')).toHaveText('237.50 USD');
  await expect(estimate).toContainText('-12.50 USD · −5.00%');
  await estimate.getByRole('link', { name: '带入录入页' }).click();
  const editor = page.getByRole('region', { name: '录入或编辑持仓' });
  await expect(editor.getByLabel('单位成本')).toHaveValue('100');
  await expect(editor.getByLabel('持有数量')).toHaveValue('2.5');
  await expect(editor.getByRole('status')).toContainText('250.00 USD');
  const preview = editor.getByRole('group', { name: '录入试算' });
  await expect(preview).toContainText('237.50 USD');
  await expect.poll(() => sockets.length).toBe(2);
  trade(sockets[1], 104, 0);
  await expect(preview).toContainText('260.00 USD');
  await expect(preview).toContainText('+10.00 USD · +4.00%');
  await editor.getByLabel('单位成本').fill('');
  await expect(preview).not.toContainText('浮动盈亏');
  await expect(editor.getByRole('status')).toHaveCount(0);
  await expect(preview).toContainText('260.00 USD');
  expect(writes).toEqual([]);
});

for (const section of ['portfolio', 'wealth']) {
  test(section + ' 手动刷新只查询行情与账本，单项失败时不回退，重试沿用订阅', async ({ page }) => {
    const sockets = await mockLedger(page, 'XNAS:AAPL');
    const wealth = section === 'wealth';
    let quoteCalls = 0, books = 0, reports = 0;
    await page.route('**/api/v1/research/' + section + '*', route => { books++; return route.fallback(); });
    await page.route('**/api/v1/research/run', route => { reports++; return route.abort(); });
    await page.route('**/api/v1/instruments/*/quote', route => {
      quoteCalls++;
      if (quoteCalls === 1) return route.fallback();
      if (quoteCalls === 2) return route.fulfill({ status: 503 });
      return route.fulfill({ json: { price: 125, source: 'yfinance', dayChangePct: 1, asOf: new Date().toISOString() } });
    });
    await page.goto('/' + section);
    await expect.poll(() => sockets.length).toBe(1);
    trade(sockets[0], 120, 1000);
    const amount = page.locator(wealth ? '.wealth-number' : '.portfolio-glance .finance-number');
    await expect(amount).toHaveText(wealth ? '1,830.00' : '240.00');
    const refresh = page.getByRole('button', { name: wealth ? '重新获取估值' : '刷新估值', exact: true });
    await page.setViewportSize({ width: 320, height: 800 });
    await refresh.click();
    await expect(page.getByText('1 项行情查询失败，保留可用数据。')).toBeVisible();
    await expect(amount).toHaveText(wealth ? '1,830.00' : '240.00');
    await expect.poll(() => page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(320);
    await refresh.click();
    await expect(amount).toHaveText(wealth ? '1,900.00' : '250.00');
    await expect(page.getByText(/已核对账本，已查询 1 项行情/)).toHaveCount(1);
    expect({ books, quoteCalls, reports, sockets: sockets.length }).toEqual({ books: 3, quoteCalls: 3, reports: 0, sockets: 1 });
    if (wealth) {
      await page.locator('.wealth-basis summary').click();
      await expect(page.getByRole('list', { name: '快照持仓估值' })).toContainText('行情已过期');
      await expect(page.getByRole('button', { name: '记录收盘快照' })).toBeDisabled();
    } else await expect(page.locator('.record-profit')).toContainText('50.00');
  });
}

test('净资产同时显示当前和收盘估值，只保存归档版本，隐私模式隐藏预览与差额', async ({ page }) => {
  const sockets = await mockLedger(page, 'XNAS:AAPL');
  const version = '2'.repeat(64);
  const saves: unknown[] = [];
  await page.route('**/api/v1/research/wealth?*', route => route.fulfill({ json: {
    current: { demo: false, currency: 'CNY', positionRevision: 10, revision: 5,
      totals: { netWorth: 1410, assets: 1460, liabilities: 50 },
      rates: [{ quote: 'CNY', day: '2026-01-05', source: 'frankfurter', rate: 7 }], items: [
        { category: 'cash', id: 'a', name: '现金账户', source: 'manual', value: 200, amount: 200, currency: 'CNY' },
        { category: 'liability', id: 'b', name: '借款', source: 'manual', value: 50, amount: 50, currency: 'CNY' },
        { category: 'equity', id: 'XNAS:AAPL', name: 'AAPL', source: 'yfinance', value: 1260,
          amount: 180, currency: 'USD', excluded: null, updatedAt: priceAt },
      ] }, history: [], version,
  } }));
  await page.route('**/api/v1/research/wealth/snapshots', route => {
    saves.push(route.request().postDataJSON());
    return route.fulfill({ json: {} });
  });
  await page.goto('/wealth');
  await expect.poll(() => sockets.length).toBe(1);
  trade(sockets[0], 120, 1000);
  await expect(page.locator('.wealth-number')).toHaveText('1,830.00');
  const basis = page.locator('.wealth-basis');
  await expect(basis).toContainText('1/1 项持仓按新报价估值');
  await expect(basis).toContainText('收盘快照估值 1,410.00 CNY');
  await expect(basis).toContainText('当前差额 +420.00');
  await basis.locator('summary').click();
  const rows = page.getByRole('list', { name: '快照持仓估值' });
  await expect(rows).toContainText('收盘 1,260.00');
  await expect(rows).toContainText('当前 1,680.00');
  trade(sockets[0], 75);
  await expect(rows).toContainText('当前 1,050.00');
  await expect(basis).toContainText('当前差额 -210.00');
  await page.setViewportSize({ width: 320, height: 790 });
  await expect.poll(() => page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(320);
  await page.getByRole('button', { name: '记录收盘快照' }).click();
  await expect(page.getByText('已保存净资产快照。', { exact: false })).toBeVisible();
  expect(saves).toEqual([{ version, currency: 'CNY' }]);
  await page.getByRole('button', { name: '隐藏净资产金额' }).click();
  await expect(basis.locator('details')).toHaveCount(0);
  await expect(page.getByRole('main')).not.toContainText(/1,410.00|1,260.00|210.00|1,050.00|1,200.00/);
});
