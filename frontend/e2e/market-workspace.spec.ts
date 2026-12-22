import { expect, test } from '@playwright/test';
import type { WebSocketRoute } from '@playwright/test';
import type { WatchBoard } from '../src/research/boards/contract';
import type { Period, Report } from '../src/research/contract';

test('periods change the visible research, source, ranking and chart horizon without generating a report', async ({ page }) => {
  const report: Report = await (await page.request.get('/api/v1/research/overview?period=weekly')).json();
  const writes: string[] = [];
  const reports: Record<Period, Report> = {
    premarket: { ...report, period: 'premarket', events: [{ ...report.events[0], title: '开盘前营收更新' }],
      calendar: [{ id: 'gdp', title: '国内生产总值', date: '2026-12-05', scheduledAt: null,
        url: 'https://example.test/economy', instruments: [], source: 'test' }] },
    intraday: { ...report, period: 'intraday' },
    close: { ...report, period: 'close', marks: report.marks.map(m => ({ ...m, move: m.name === 'QQQ' ? -8.75 : 0 })) },
    weekly: { ...report, period: 'weekly', marks: report.marks.map(m => ({ ...m, move: m.name === 'QQQ' ? 13.75 : 0 })) },
  };
  let release = () => {};
  const pending = new Promise<void>(resolve => { release = resolve; });
  await page.route('**/api/v1/research/overview*', async route => {
    const period = new URL(route.request().url()).searchParams.get('period') as Period;
    if (period === 'close') await pending;
    await route.fulfill({ json: reports[period] });
  });
  await page.route('**/api/v1/research/status*', route => route.fulfill({ json: { reportId: report.id, markStatuses: {} } }));
  page.on('request', request => {
    if (request.method() !== 'GET' && request.url().includes('/api/v1/')) writes.push(request.url());
  });
  await page.goto('/?view=market&period=premarket');
  const focus = page.locator('.period-focus');
  const horizon = page.getByRole('group', { name: '走势区间' });
  const tab = (name: string) => page.getByRole('group', { name: '研究时段' }).getByRole('button', { name, exact: true });
  await expect(focus).toContainText('盘前准备');
  await expect(horizon.getByRole('button', { name: '20日', exact: true })).toHaveAttribute('aria-pressed', 'true');
  await focus.getByRole('button').click();
  await expect(focus.getByRole('link', { name: '国内生产总值' })).toBeVisible();
  await expect(focus.getByRole('link', { name: '开盘前营收更新' })).toBeVisible();
  const chart = page.getByRole('combobox', { name: '走势标的' });
  await chart.selectOption('CRYPTO:BTC-USD');
  await tab('盘中').click();
  await expect(focus).toContainText('盘中跟踪');
  await expect(chart).toHaveValue('CRYPTO:BTC-USD');
  await expect(focus.getByRole('button')).toHaveAttribute('aria-expanded', 'false');
  await expect(horizon.getByRole('button', { name: '5日', exact: true })).toHaveAttribute('aria-pressed', 'true');
  await tab('盘后').click();
  await expect(focus).toContainText('正在读取盘后报告');
  await expect(tab('盘后')).toHaveAttribute('aria-busy', 'true');
  await expect(page.getByRole('button', { name: '生成研究' })).toBeDisabled();
  release();
  await expect(focus).toContainText('收盘复盘');
  await expect(focus).toContainText('−8.75%');
  await expect(horizon.getByRole('button', { name: '60日' })).toHaveAttribute('aria-pressed', 'true');
  await tab('每周总结').click();
  await expect(focus).toContainText('美股周累计');
  await expect(focus).toContainText('+13.75%');
  await expect(page).toHaveURL('/?view=market&period=weekly&instrument=CRYPTO%3ABTC-USD');
  await expect(chart).toHaveValue('CRYPTO:BTC-USD');
  await expect(horizon.getByRole('button', { name: '120日' })).toHaveAttribute('aria-pressed', 'true');
  await page.goBack();
  await expect(focus).toContainText('收盘复盘');
  expect(writes).toEqual([]);
});

test('自选、筛选和公司研究同时区分日涨幅与盘后跌幅', async ({ page }) => {
  await page.clock.install({ time: new Date('2026-12-01T21:08:20Z') });
  await page.setViewportSize({ width: 360, height: 810 });
  const board: WatchBoard = await (await page.request.get('/api/v1/research/watchlist')).json();
  const row = { ...board.rows.find(item => item.assetClass === 'equity')!, instrumentId: 'XNAS:AMD', symbol: 'AMD',
    source: 'yfinance', name: 'Advanced Micro Devices', sessionDate: '2026-11-30', closeHistory: [{ sessionDate: '2026-11-30', close: 96 }] };
  const screen = await (await page.request.get('/api/v1/research/screener')).json();
  await page.route('**/api/v1/research/session', route => route.fulfill({ json: {
    isOpen: false, phase: 'close', extended: 'afterhours', asOf: '2026-12-01T21:08:20Z', lastClose: '2026-12-01T21:00:00Z',
    opensAt: '2026-12-01T14:30:00Z', closesAt: '2026-12-01T21:00:00Z', nextChangeAt: '2026-12-02T01:00:00Z',
  } }));
  await page.route('**/api/v1/research/settings', route => route.fulfill({ json: { dataMode: 'live' } }));
  await page.route('**/api/v1/research/watchlist', route => route.fulfill({ json: { ...board, rows: [row] } }));
  await page.route('**/api/v1/research/screener', route => route.fulfill({ json: { ...screen, rows: [row] } }));
  await page.route('**/api/v1/research/companies?*', async route => {
    const data = await (await route.fetch()).json();
    return route.fulfill({ json: { ...data, demo: false } });
  });
  await page.route('**/api/v1/instruments/*/quote?extended=true', route => route.fulfill({ json: {
    price: 98, asOf: '2026-12-01T21:08:00Z', session: 'afterhours', source: 'yfinance', dayChangePct: 2.08,
    regularClose: { price: 100, asOf: '2026-12-01T21:00:01Z', source: 'yfinance', dayChangePct: 4.16 },
  } }));
  for (const [url, target] of [['/watchlist', '.watch-quote'], ['/screener', 'tbody tr'], ['/companies?instrument=XNAS%3AAMD', '.co-price']]) {
    await page.goto(url);
    const item = page.locator(target).filter({ has: page.locator('.watch-post') });
    await expect(item).toContainText('98.00');
    await expect(item).toContainText('+2.08%');
    await expect(item.locator('.watch-post')).toHaveText('较收盘 −2.00%');
    await expect.poll(() => page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(360);
  }
});

test('watchlist uses one stream per visible symbol for price, sort and breadth, retaining completed daily studies', async ({ page }) => {
  const sockets = new Map<string, WebSocketRoute>();
  const closed: string[] = [];
  const day = 86_400_000;
  const yesterday = new Date(Date.now() - day).toISOString().slice(0, 10);
  await page.route('**/api/v1/research/watchlist', async route => {
    const board: WatchBoard = await (await route.fetch()).json();
    board.rows = board.rows.filter(row => ['XNAS:QQQ', 'CRYPTO:BTC-USD'].includes(row.instrumentId));
    for (const row of board.rows) {
      row.source = row.assetClass === 'crypto' ? 'coinbase' : 'yfinance';
      row.sessionDate = yesterday;
      row.closeHistory.at(-1)!.close = 100;
      row.closeHistory.at(-1)!.sessionDate = yesterday;
      row.return1Pct = -1;
      row.return5Pct = 3.25;
    }
    await route.fulfill({ json: board });
  });
  await page.route('**/api/v1/research/settings', route => route.fulfill({ json: { dataMode: 'live' } }));
  await page.route('**/api/v1/research/session', route => route.fulfill({ json: { isOpen: true } }));
  await page.route('**/api/v1/instruments/*/quote', route => route.fulfill({ body: 'null', contentType: 'application/json' }));
  await page.routeWebSocket('**/api/v1/live/instruments/*', socket => {
    const id = decodeURIComponent(socket.url().split('/').at(-1)!);
    sockets.set(id, socket);
    socket.onClose(() => closed.push(id));
  });
  await page.goto('/watchlist?sort=gain');
  await expect.poll(() => sockets.size).toBe(2);
  const cards = page.locator('.watch-card');
  const breadth = page.locator('.board-breadth');
  const send = (id: string, price: number, change: number | null, age: number) =>
    sockets.get(id)!.send(JSON.stringify({ price, dayChangePct: change, source: id.startsWith('CRYPTO:') ? 'coinbase' : 'yfinance',
      asOf: new Date(Date.now() - age).toISOString() }));
  send('XNAS:QQQ', 500, 95, day);
  send('CRYPTO:BTC-USD', 125, null, 2500);
  await expect(cards.first()).toHaveAccessibleName('BTC/USD');
  await expect(cards.first().locator('.watch-quote strong')).toHaveText('125.00');
  await expect(cards.first().locator('.watch-quote')).toContainText('+25.00%');
  await expect(cards.last().locator('.watch-quote strong')).toHaveText('100.00');
  await expect(breadth).toContainText('涨 1');
  await expect(breadth).toContainText('跌 0');
  await expect(breadth).toContainText('缺失 1');
  send('XNAS:QQQ', 141.99, 41.99, 2000);
  await expect(cards.first()).toHaveAccessibleName('QQQ');
  await expect(cards.first().locator('.watch-quote strong')).toHaveText('141.99');
  await expect(breadth).toContainText('涨 2');
  await page.getByRole('button', { name: '表格视图' }).click();
  const rows = page.getByRole('table', { name: '自选行情' }).locator('tbody tr');
  await expect(rows.first()).toContainText('141.99');
  await expect(rows.first()).toContainText('+3.25%');
  send('XNAS:QQQ', 98.22, null, 10);
  await expect(rows.last()).toContainText('98.22');
  await expect(breadth).toContainText('缺失 1');
  await expect(breadth).toContainText('平 0');
  await page.getByRole('group', { name: '市场筛选' }).getByRole('button', { name: '加密货币' }).click();
  await expect.poll(() => closed).toEqual(['XNAS:QQQ']);
  await expect(rows).toHaveCount(1);
  await expect(rows.first()).toContainText('125.00');
  await expect(breadth).toContainText('1 / 2 个标的');
  const checked: string[] = [];
  await page.route('**/api/v1/instruments/*/quote', route => {
    checked.push(decodeURIComponent(route.request().url().split('/').at(-2)!));
    return route.fulfill({ json: { source: 'coinbase', price: 129.45, asOf: new Date().toISOString(), dayChangePct: null } });
  });
  await page.getByRole('button', { name: '刷新行情', exact: true }).click();
  await expect(rows.first()).toContainText('129.45');
  await expect(page.getByText('已核对自选列表，已查询 1 项行情。')).toHaveCount(1);
  expect(checked).toEqual(['CRYPTO:BTC-USD']);
  await page.setViewportSize({ width: 320, height: 800 });
  await expect.poll(() => page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true);
});

test('when a longer archive arrives the same trading date stays pinned and can still be released', async ({ page }) => {
  let allow = () => {};
  const delayed = new Promise<void>(resolve => { allow = resolve; });
  await page.route('**/api/v1/research/chart/**', async route => {
    await delayed;
    await route.continue();
  });
  await page.goto('/?period=weekly');
  const plot = page.getByRole('slider', { name: '查看 QQQ 每日收盘价' });
  await plot.press('Home');
  await plot.press('ArrowRight');
  await plot.press('Enter');
  const date = (await plot.getAttribute('aria-valuetext'))!.slice(0, 10);
  const short = Number(await plot.getAttribute('aria-valuemax'));
  await expect(plot).toHaveAttribute('aria-valuenow', '1');
  allow();
  await expect.poll(async () => Number(await plot.getAttribute('aria-valuemax'))).toBeGreaterThan(short);
  await expect(plot).toHaveAttribute('aria-valuetext', new RegExp(date + '.*已固定'));
  await page.getByRole('button', { name: '取消固定，返回最新收盘价' }).click();
  await expect(plot).toHaveAttribute('aria-valuenow', (await plot.getAttribute('aria-valuemax'))!);
});

test('a failed session check does not interrupt quotes and an early close reconciles once against the last regular trade', async ({ page }) => {
  await page.clock.install({ time: new Date('2026-11-27T17:58:50Z') });
  const state = { isOpen: true, opensAt: '2026-11-27T14:30:00Z', closesAt: '2026-11-27T18:00:00Z',
    lastClose: '2026-11-25T21:00:00Z', nextChangeAt: '2026-11-27T18:00:00Z',
    nextOpen: '2026-11-30T14:30:00Z', asOf: '2026-11-27T17:58:50Z' };
  let checks = 0;
  await page.route('**/api/v1/research/session', route => {
    checks++;
    if (checks === 2) return route.fulfill({ status: 503, json: {} });
    return route.fulfill({ json: checks === 1 ? state : { ...state, isOpen: false, asOf: '2026-11-27T18:00:01Z',
      lastClose: state.closesAt, nextChangeAt: '2026-11-28T01:00:00Z' } });
  });
  await page.route('**/api/v1/research/settings', route => route.fulfill({ json: { dataMode: 'live' } }));
  await page.route('**/api/v1/research/overview*', async route => {
    const data: Report = await (await route.fetch()).json();
    data.marks = data.marks.filter(mark => mark.name === 'QQQ');
    Object.assign(data.marks[0], { source: 'yfinance', date: '2026-11-25', asOf: '2026-11-25T21:00:00Z' });
    await route.fulfill({ json: data });
  });
  // The shared demo ledger may contain positions added by another test. This scenario has exactly one quote.
  await page.route('**/api/v1/research/portfolio', route => route.fulfill({ json: { positions: [] } }));
  let subscriptions = 0;
  let closed = 0;
  let stream: WebSocketRoute | undefined;
  await page.routeWebSocket('**/api/v1/live/instruments/*', socket => {
    stream = socket;
    subscriptions++;
    socket.onClose(() => closed++);
  });
  let polls = 0;
  await page.route('**/api/v1/instruments/*/quote', route => {
    polls++;
    const data = checks < 3 ? null : { price: 127, asOf: '2026-11-27T18:00:00Z', source: 'yfinance', dayChangePct: 0.5 };
    return route.fulfill({ body: JSON.stringify(data), contentType: 'application/json' });
  });
  await page.goto('/?period=weekly');
  const tile = page.locator('.research-tile').first();
  await expect.poll(() => subscriptions).toEqual(1);
  await expect.poll(() => polls).toEqual(1);
  stream!.send(JSON.stringify({ source: 'yfinance', price: 126, dayChangePct: 0, asOf: state.asOf }));
  await expect(tile.locator('.research-tile-price')).toHaveText('$126.00');
  await page.clock.fastForward(60_000);
  await expect.poll(() => checks).toEqual(2);
  await expect(tile.locator('.research-tile-price')).toHaveText('$126.00');
  expect(closed).toEqual(0);
  await page.clock.fastForward(11_000);
  await expect.poll(() => closed).toEqual(1);
  await expect(tile.locator('.research-tile-price')).toHaveText('$127.00');
  await expect(tile.locator('.tile-quote')).toContainText('收市成交');
  await expect(page.locator('.trend-headline strong')).toHaveText('$127.00');
  await page.clock.fastForward(200_000);
  await expect.poll(() => polls).toBeGreaterThanOrEqual(3);
  const idle = polls;
  await page.clock.fastForward(180_000);
  expect(polls).toBe(idle);
  await expect(tile).not.toContainText('已延迟');
  expect(subscriptions).toEqual(1);
});

test('favorite order sets the initial chart and sparklines switch it without changing the detail links', async ({ page }) => {
  await page.setViewportSize({ width: 1500, height: 900 });
  await page.addInitScript(() => localStorage.setItem('richman.dashboard.favorites', JSON.stringify(['CRYPTO:BTC-USD', 'XNAS:QQQ'])));
  await page.goto('/?period=weekly');
  const cards = page.getByRole('list', { name: '主要市场观察' });
  const chooser = page.getByRole('combobox', { name: '走势标的' });
  await expect(chooser).toHaveValue('CRYPTO:BTC-USD');
  const bitcoin = cards.getByRole('button', { name: '主图查看 BTC/USD' });
  await expect(bitcoin).toHaveAttribute('aria-pressed', 'true');
  await cards.getByRole('button', { name: '主图查看 QQQ' }).click();
  await expect(chooser).toHaveValue('XNAS:QQQ');
  await expect(page.getByRole('slider', { name: '查看 QQQ 每日收盘价' })).toBeVisible();
  await expect(bitcoin).toHaveAttribute('aria-pressed', 'false');
  await expect(cards.getByRole('link', { name: 'QQQ', exact: true })).toHaveAttribute('href', '/stocks/XNAS%3AQQQ');
  await chooser.selectOption('CRYPTO:BTC-USD');
  await expect(bitcoin).toHaveAttribute('aria-pressed', 'true');
  await expect(page).toHaveURL('/?period=weekly&instrument=CRYPTO%3ABTC-USD');
});

test('expands a long movers list without excluding small moves from breadth', async ({ page }) => {
  const report: Report = await (await page.request.get('/api/v1/research/overview?period=weekly')).json();
  const qqq = report.marks.find(m => m.id === 'XNAS:QQQ')!;
  report.marks = Array.from({ length: 12 }, (_, index) => ({
    ...qqq, name: index ? 'STK' + index : 'QQQ', id: index ? 'XNAS:STK' + index : 'XNAS:QQQ',
    move: index === 0 ? 0.01 : index % 2 ? -index : index,
  }));
  await page.route('**/api/v1/research/overview*', route => route.fulfill({ json: report }));
  await page.goto('/?period=weekly');
  const panel = page.getByRole('region', { name: '市场涨跌' });
  const links = panel.getByRole('link');
  const count = panel.locator('.dash-breadth');
  await expect(links).toHaveCount(8);
  await expect(panel.getByText('QQQ')).toHaveCount(0);
  await expect(count).toHaveText('共 12 项6 涨6 跌');
  await panel.getByRole('button', { name: '全部 12 项' }).click();
  await expect(links).toHaveCount(12);
  await expect(links.first()).toContainText('STK10');
  const qqqLink = links.filter({ hasText: 'QQQ' });
  await expect(qqqLink).toHaveAttribute('href', '/stocks/XNAS%3AQQQ');
  await panel.getByRole('button', { name: '按涨跌幅升序排列' }).click();
  await expect(links.first()).toContainText('STK11');
  await page.setViewportSize({ width: 360, height: 760 });
  await qqqLink.focus();
  await expect(qqqLink).toBeInViewport();
  await expect.poll(() => page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true);
  await panel.getByRole('button', { name: '收起' }).click();
  await expect(links).toHaveCount(8);
  await expect(count).toHaveText('共 12 项6 涨6 跌');
});

test('自选、个股与首页切换时延续刚收到的价格，丢弃慢到的旧成交', async ({ page }) => {
  await page.clock.install({ time: new Date('2026-12-01T15:00:00Z') });
  const code = 'XNAS:QQQ';
  const stamp = '2026-11-30T21:00:00Z';
  const board: WatchBoard = await (await page.request.get('/api/v1/research/watchlist')).json();
  board.rows = board.rows.filter(row => row.instrumentId === code);
  Object.assign(board.rows[0], { source: 'yfinance', sessionDate: stamp.slice(0, 10), return1Pct: -5 });
  const overview = await (await page.request.get('/api/v1/instruments/XNAS%3AQQQ/overview')).json();
  Object.assign(overview.marketMeta, { source: 'yfinance', through: stamp });
  const report: Report = await (await page.request.get('/api/v1/research/overview?period=weekly')).json();
  report.marks = report.marks.filter(mark => mark.id === code);
  Object.assign(report.marks[0], { source: 'yfinance', date: stamp.slice(0, 10), asOf: stamp, value: 100 });
  await page.route('**/api/v1/research/session', route => route.fulfill({ json: {
    isOpen: true, asOf: '2026-12-01T15:00:00Z', closesAt: '2026-12-01T21:00:00Z', lastClose: stamp,
  } }));
  await page.route('**/api/v1/research/portfolio', route => route.fulfill({ json: { positions: [] } }));
  await page.route('**/api/v1/research/settings', route => route.fulfill({ json: { dataMode: 'live' } }));
  await page.route('**/api/v1/research/watchlist', route => route.fulfill({ json: board }));
  await page.route('**/api/v1/instruments/*/overview', route => route.fulfill({ json: overview }));
  await page.route('**/api/v1/research/overview*', route => route.fulfill({ json: report }));
  await page.route('**/api/v1/research/status*', route => route.fulfill({ json: { reportId: report.id, markStatuses: {} } }));
  await page.route('**/api/v1/instruments/*/quote', route => route.fulfill({ json: {
    price: 101, source: 'yfinance', dayChangePct: 1, asOf: '2026-12-01T14:59:45Z',
  } }));
  const streams: WebSocketRoute[] = [];
  let closed = 0;
  await page.routeWebSocket('**/api/v1/live/instruments/*', socket => {
    streams.push(socket);
    socket.onClose(() => closed++);
  });
  const tick = (socket: WebSocketRoute, price: number, asOf: string) =>
    socket.send(JSON.stringify({ price, asOf, dayChangePct: price - 100, source: 'yfinance' }));
  await page.goto('/watchlist');
  await expect.poll(() => streams.length).toBe(1);
  tick(streams[0], 107.5, '2026-12-01T14:59:59Z');
  await expect(page.locator('.watch-quote strong')).toHaveText('107.50');
  await page.getByRole('link', { name: 'QQQ', exact: true }).click();
  await expect.poll(() => streams.length).toBe(2);
  await expect(page.locator('.stock-price-reading')).toHaveText('107.50 USD');
  tick(streams[1], 108, '2026-12-01T15:00:01Z');
  await expect(page.locator('.stock-price-reading')).toHaveText('108.00 USD');
  const nav = page.getByRole('navigation', { name: '终端导航' });
  await nav.getByRole('link', { name: '首页总览' }).click();
  await expect.poll(() => streams.length).toBe(3);
  await expect.poll(() => closed).toBe(2);
  await expect(page.locator('.research-tile-price')).toHaveText('$108.00');
  await expect(page.locator('.dash-move-price')).toHaveText('108.00');
  await expect(page.locator('.trend-headline strong')).toHaveText('$108.00');
  await nav.getByRole('link', { name: '宏观经济' }).click();
  await expect.poll(() => closed).toBe(3);
  await page.clock.fastForward(100_000);
  await nav.getByRole('link', { name: '自选看板' }).click();
  await expect(page.locator('.watch-quote strong')).toHaveText('101.00');
});

test('旧报告缺失的自选依然跟踪行情和完整日线，只引用各自来源的序列', async ({ page }) => {
  await page.setViewportSize({ width: 1480, height: 840 });
  await page.addInitScript(() => localStorage.setItem('richman.dashboard.favorites', JSON.stringify(['XNAS:NEWT', 'XNAS:QQQ'])));
  const report: Report = await (await page.request.get('/api/v1/research/overview?period=weekly')).json();
  const board: WatchBoard = await (await page.request.get('/api/v1/research/watchlist')).json();
  const prior = report.marks.find(mark => mark.id === 'XNAS:QQQ')!;
  Object.assign(prior, { source: 'yfinance', date: '2025-05-01', asOf: '2025-05-01T20:00:00Z' });
  report.marks = [prior];
  const ticker = 'XNAS:NEWT';
  const closes = Array.from({ length: 10 }, (_, i) => ({ close: 16 + i / 4, sessionDate: '2025-08-' + (11 + i) }));
  const row = {
    ...board.rows[0], instrumentId: ticker, symbol: 'NEWT', name: '新自选', assetClass: 'equity' as const,
    source: 'yfinance', closeHistory: closes, sessionDate: closes.at(-1)!.sessionDate, return1Pct: 1.2,
  };
  const watchReportId = 'a'.repeat(32);
  // Isolate the two subscribed tickers from simultaneous trades in the test ledger.
  await page.route('**/api/v1/research/portfolio', route => route.fulfill({ json: { positions: [] } }));
  const sockets = new Map<string, WebSocketRoute>();
  const requests: string[] = [];
  await page.route('**/api/v1/research/watchlist', route => route.fulfill({ json: {
    ...board, reportId: watchReportId, rows: [
      row, { ...row, instrumentId: 'XNAS:QQQ', symbol: 'QQQ' }, { ...row, instrumentId: 'XNAS:FAKE', symbol: 'FAKE', source: 'demo' },
    ],
  } }));
  await page.route('**/api/v1/research/settings', async route => {
    const settings = await (await route.fetch()).json();
    return route.fulfill({ json: { ...settings, dataMode: 'live', instruments: [ticker, prior.id] } });
  });
  await page.route('**/api/v1/research/overview*', route => route.fulfill({ json: report }));
  await page.route('**/api/v1/research/status*', route => route.fulfill({ json: { reportId: report.id, markStatuses: {} } }));
  await page.route('**/api/v1/research/session', route => route.fulfill({ json: { isOpen: true } }));
  await page.route('**/api/v1/research/chart/**', async route => {
    const url = new URL(route.request().url());
    if (decodeURIComponent(url.pathname).endsWith(ticker)) {
      requests.push(url.searchParams.get('reportId')!);
      return route.fulfill({ json: {
        instrumentId: ticker, source: row.source, reportId: watchReportId,
        bars: closes.map(bar => ({ ...bar, high: bar.close + 1, low: bar.close - 1, open: bar.close, volume: 15 })),
      } });
    }
    return route.continue();
  });
  await page.routeWebSocket('**/api/v1/live/instruments/*', socket => {
    const id = decodeURIComponent(socket.url().split('/').at(-1)!);
    sockets.set(id, socket);
  });
  await page.goto('/?view=market&period=weekly');
  const cards = page.getByRole('list', { name: '主要市场观察' });
  const chooser = page.getByRole('combobox', { name: '走势标的' });
  await expect(cards.getByRole('listitem')).toHaveCount(2);
  await expect(cards.getByRole('listitem').first()).toContainText('自选');
  await expect(chooser).toHaveValue(ticker);
  await expect(page.getByRole('button', { name: 'K 线图', exact: true })).toBeEnabled();
  await expect(page.locator('.trend-caption')).toContainText('自选日线');
  await expect.poll(() => [...sockets.keys()].sort()).toEqual([ticker, prior.id]);
  sockets.get(ticker)!.send(JSON.stringify({ price: 19.88, asOf: new Date().toISOString(), dayChangePct: -0.65, source: 'yfinance' }));
  await expect(page.locator('.trend-headline strong')).toHaveText('$19.88');
  await expect(cards.getByRole('listitem').first()).toContainText('19.88');
  const moves = page.getByRole('region', { name: '市场涨跌' });
  await expect(moves.getByRole('listitem')).toHaveCount(2);
  await expect(moves.locator('.dash-breadth')).toHaveText('0 涨1 跌1 暂缺');
  const rowInMatrix = page.getByRole('row').filter({ hasText: 'NEWT' });
  await expect(rowInMatrix).toContainText('19.88');
  await expect(rowInMatrix.getByRole('link', { name: '自选行情' })).toHaveAttribute('href', '/watchlist');
  await cards.getByRole('button', { name: '主图查看 QQQ' }).click();
  await expect(chooser).toHaveValue('XNAS:QQQ');
  await expect(page.locator('.trend-headline strong')).not.toHaveText('$19.88');
  expect(requests).toEqual([watchReportId]);
  await page.setViewportSize({ width: 360, height: 740 });
  await expect(page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).resolves.toBe(true);
});
