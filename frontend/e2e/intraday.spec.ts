import { expect, test } from '@playwright/test';
import type { Page, WebSocketRoute } from '@playwright/test';
import type { Report } from '../src/research/contract';
import type { IntradaySeries, Overview } from '../src/stocks/contract';

const referenceDay = '2026-12-01';
const at = (time: string) => referenceDay + 'T' + time + ':00Z';
function series(instrumentId: string): IntradaySeries {
  const crypto = instrumentId.startsWith('CRYPTO:');
  return {
    instrumentId, source: crypto ? 'coinbase' : 'yfinance', sessionDate: referenceDay, intervalMinutes: crypto ? 5 : 1,
    previousClose: 100, points: crypto ? [
      { asOf: at('00:05'), price: 115, phase: 'utc' },
      { asOf: at('00:10'), price: 111, phase: 'utc' },
      { asOf: at('00:15'), price: 121, phase: 'utc' },
    ] : [
      { asOf: at('14:28'), price: 96, phase: 'premarket' }, { asOf: at('14:29'), price: 98, phase: 'premarket' },
      { asOf: at('14:31'), price: 104, phase: 'regular' }, { asOf: at('14:32'), price: 101, phase: 'regular' },
      { asOf: at('14:35'), price: 103, phase: 'regular' },
    ],
  };
}

async function live(page: Page, instrument?: string) {
  const sockets = new Map<string, WebSocketRoute>();
  await page.clock.install({ time: new Date(at('15:00')) });
  await page.route('**/api/v1/research/session', route => route.fulfill({ json: {
    dataMode: 'live', isOpen: true, asOf: at('15:00'), opensAt: at('14:30'), closesAt: at('21:00'), nextChangeAt: at('21:00'), nextOpen: '2026-12-02T14:30:00Z',
  } }));
  const settings = await (await page.request.get('/api/v1/research/settings')).json();
  await page.route('**/api/v1/research/settings', route => route.fulfill({ json: { ...settings, dataMode: 'live' } }));
  await page.route('**/api/v1/research/portfolio', route => route.fulfill({ json: { positions: [] } }));
  await page.route('**/api/v1/instruments/*/quote', route => route.fulfill({ body: 'null', contentType: 'application/json' }));
  await page.routeWebSocket('**/api/v1/live/instruments/*', socket => {
    sockets.set(decodeURIComponent(socket.url().split('/').at(-1)!), socket);
  });
  if (instrument) {
    // The minute clock also refreshes the overview. Serve the same day through every tick.
    const path = `/api/v1/instruments/${encodeURIComponent(instrument)}/overview`;
    const overview: Overview = await (await page.request.get(path)).json();
    overview.marketMeta.source = overview.instrument.assetClass === 'crypto' ? 'coinbase' : 'yfinance';
    await page.route('**' + path, route => route.fulfill({ json: overview }));
  }
  return sockets;
}

test('the live homepage switches actual session samples while keeping daily bars and the primary price independent', async ({ page }) => {
  const sockets = await live(page);
  const report: Report = await (await page.request.get('/api/v1/research/overview?period=weekly')).json();
  report.marks.forEach(m => { if (m.name === 'QQQ') { m.asOf = '2026-11-30T21:00:00Z'; m.source = 'yfinance'; } });
  await page.route('**/api/v1/research/overview*', route => route.fulfill({ json: { ...report,
    period: new URL(route.request().url()).searchParams.get('period') } }));
  await page.route('**/api/v1/research/status*', route => route.fulfill({ json: { reportId: report.id, markStatuses: {} } }));
  const requests: string[] = [];
  await page.route('**/api/v1/instruments/*/intraday', route => {
    const id = decodeURIComponent(route.request().url().split('/').at(-2)!);
    requests.push(id);
    return route.fulfill({ json: series(id) });
  });
  await page.goto('/?period=intraday');
  const trend = page.getByRole('region', { name: '行情走势' });
  const slider = trend.getByRole('slider', { name: '查看 QQQ 分时价格' });
  await expect(slider).toHaveAttribute('aria-valuetext', /14:35 UTC，103.00 USD，较前收 \+3.00%/);
  const detail = trend.getByRole('link', { name: '查看分时详情' });
  await expect(detail).toHaveAttribute('href', '/stocks/XNAS%3AQQQ?chart=regular');
  await expect(slider).toHaveAttribute('aria-valuemax', '2');
  await expect(slider.locator('.trend-volume')).toHaveCount(0);
  await expect(slider).toHaveAccessibleDescription(/1 处缺口/);
  await expect(slider.locator('.trend-line [stroke-dasharray]')).toHaveCount(1);
  // Only the continuous 14:31–14:32 segment is filled. The 14:35 print has no adjacent minute.
  const area = await slider.locator('.trend-line path[fill]').getAttribute('d');
  expect(area?.match(/Z/g)).toHaveLength(1);
  expect(area).toMatch(/L25,100 0,100Z$/);
  await slider.press('ArrowLeft');
  await expect(slider).toHaveAttribute('aria-valuetext', /14:32 UTC/);
  await slider.press('End');
  await expect.poll(() => sockets.has('XNAS:QQQ')).toBe(true);
  sockets.get('XNAS:QQQ')!.send(JSON.stringify({ source: 'yfinance', price: 112, asOf: at('15:00'), dayChangePct: 12 }));
  await expect(slider.locator('.trend-level')).toHaveText('112.00');
  await expect(slider.locator('.trend-level span')).toHaveAttribute('data-caption', '最新价');
  await expect(trend.locator('.trend-headline strong')).toHaveText('$112.00');
  await expect(page.locator('.period-focus')).toContainText('1 涨');
  const group = page.getByRole('group', { name: '研究时段' });
  await group.getByRole('button', { name: '盘前', exact: true }).click();
  await expect(slider).toHaveAttribute('aria-valuetext', /14:29 UTC，98.00 USD，较前收 −2.00%/);
  await expect(slider.locator('.trend-line [stroke-dasharray]')).toHaveCount(0);
  await expect(trend).not.toContainText('处缺口');
  await expect(detail).toHaveAttribute('href', '/stocks/XNAS%3AQQQ?chart=premarket');
  await expect(slider.locator('.trend-level')).toHaveText('98.00');
  await expect(slider.locator('.trend-level span')).toHaveAttribute('data-caption', '盘前末价');
  await expect(trend.locator('.trend-headline strong')).toHaveText('$112.00');
  await trend.getByRole('button', { name: '盘后分时' }).click();
  await expect(trend).toContainText('尚无足够的分时记录');
  await expect(trend.getByRole('slider', { name: '查看 QQQ 每日收盘价' })).toBeVisible();
  await trend.getByRole('button', { name: '常规分时' }).click();
  await expect(slider).toHaveAttribute('aria-valuemax', '2');
  await trend.getByRole('button', { name: 'K 线图' }).click();
  await expect(trend.locator('.trend-candles rect')).toHaveCount(21);
  await expect(trend.getByRole('button', { name: '20日', exact: true })).toHaveAttribute('aria-pressed', 'true');
  expect(requests).toEqual(['XNAS:QQQ', 'XNAS:QQQ']);
});

test('per-instrument session chart handles a mismatched response, retries and returns to the selected daily candle', async ({ page }) => {
  await live(page, 'XNAS:AAPL');
  let tries = 0;
  await page.route('**/api/v1/instruments/*/intraday', route => {
    tries++;
    return route.fulfill({ json: series(tries === 1 ? 'XNAS:QQQ' : 'XNAS:AAPL') });
  });
  await page.goto('/stocks/XNAS%3AAAPL');
  await page.getByRole('button', { name: '上一交易日' }).click();
  const selected = await page.getByLabel('选定交易日').inputValue();
  const sma = page.getByRole('button', { name: 'SMA20' });
  await sma.click();
  const chart = await page.getByRole('group', { name: '日 K 交互图表' }).elementHandle();
  await page.getByRole('button', { name: '查看分时' }).click();
  await expect(page.getByText('分时加载失败')).toBeVisible();
  await expect(page.getByRole('group', { name: '图表范围' })).toHaveCount(0);
  await expect(page.getByRole('button', { name: '查看分时' })).toHaveAttribute('aria-pressed', 'true');
  await expect(page.getByRole('group', { name: '日 K 交互图表' })).toHaveCount(0);
  await expect(page.getByRole('slider', { name: /分时价格/ })).toHaveCount(0);
  await page.getByRole('button', { name: '重试分时' }).click();
  const plot = page.getByRole('slider', { name: '查看 AAPL 分时价格' });
  await expect(plot).toHaveAttribute('aria-valuemax', '2');
  await plot.press('Home');
  await plot.press('Enter');
  await expect(plot).toHaveAttribute('aria-valuetext', /14:31 UTC.*已固定/);
  await plot.press('Escape');
  await expect(plot).toHaveAttribute('aria-valuenow', '2');
  await page.getByRole('button', { name: '查看日 K' }).click();
  await expect(page.getByLabel('选定交易日')).toHaveValue(selected);
  await expect(sma).toHaveAttribute('aria-pressed', 'false');
  expect(await chart?.isVisible()).toBe(true);
  await expect(page.getByRole('button', { name: '查看日 K' })).toHaveAttribute('aria-pressed', 'true');
  expect(tries).toBe(2);
});

test('the crypto chart shows completed UTC intervals only, preserves the last valid chart on network failure and recovers', async ({ page }) => {
  await live(page, 'CRYPTO:BTC-USD');
  let tries = 0;
  await page.route('**/api/v1/instruments/*/intraday', route => {
    tries++;
    const data = series('CRYPTO:BTC-USD');
    if (tries === 2) return route.fulfill({ status: 503, json: {} });
    if (tries > 2) data.points.push({ asOf: at('00:20'), price: 130, phase: 'utc' });
    return route.fulfill({ json: data });
  });
  await page.setViewportSize({ width: 360, height: 820 });
  await page.goto('/crypto/CRYPTO%3ABTC-USD');
  await page.getByRole('button', { name: '查看分时' }).click();
  const plot = page.getByRole('slider', { name: '查看 BTC/USD 分时价格' });
  await expect(plot).toHaveAttribute('aria-valuetext', /00:15 UTC，121.00 USD/);
  await expect(page.getByRole('group', { name: '分时交易时段' })).toHaveCount(0);
  await page.clock.fastForward(61_000);
  await expect(page.getByText('分时刷新失败', { exact: false })).toBeVisible();
  await expect(plot).toHaveAttribute('aria-valuetext', /00:15 UTC，121.00 USD/);
  await page.getByRole('button', { name: '重试分时' }).click();
  await expect(plot).toHaveAttribute('aria-valuetext', /00:20 UTC，130.00 USD/);
  await expect.poll(() => page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true);
});

test('UTC 零点后清空加密资产昨日分时，等待首个收盘点并自动恢复', async ({ page }) => {
  const id = 'CRYPTO:BTC-USD';
  await live(page, id);
  await page.clock.setSystemTime(new Date('2026-12-01T23:59:45Z'));
  const data = series(id);
  let empty = false;
  await page.route('**/api/v1/instruments/*/intraday', route => route.fulfill({
    body: JSON.stringify(empty ? null : data), contentType: 'application/json',
  }));
  await page.goto('/crypto/CRYPTO%3ABTC-USD?chart=intraday');
  const plot = page.getByRole('slider', { name: '查看 BTC/USD 分时价格' });
  await expect(plot).toBeVisible();
  empty = true;
  await page.clock.fastForward(61_000);
  await expect(page.getByText(/首个 5 分钟收盘点将在 00:05 UTC/)).toBeVisible();
  await expect(plot).toHaveCount(0);
  await expect(page.getByText(/分时刷新失败/)).toHaveCount(0);
  empty = false;
  data.sessionDate = '2026-12-02';
  data.points = data.points.slice(0, 2).map(point => ({ ...point, asOf: point.asOf.replace(referenceDay, data.sessionDate) }));
  await page.clock.fastForward(600_000);
  await expect(plot).toHaveAttribute('aria-valuetext', /00:10 UTC，111.00 USD/);
});

test('a live dashboard follows the exchange until a manual period is chosen, preserving the view', async ({ page }) => {
  await live(page);
  const report: Report = await (await page.request.get('/api/v1/research/overview?period=weekly')).json();
  const reports = { intraday: { ...report, id: 'regular', period: 'intraday' },
    premarket: { ...report, id: 'pre', period: 'premarket' },
    close: { ...report, id: 'post', period: 'close', createdAt: '2026-11-30T21:20:00Z' } };
  let phase: keyof typeof reports = 'intraday';
  const selected = (url: string) => {
    const period = new URL(url).searchParams.get('period');
    return reports[period === 'auto' ? phase : period as keyof typeof reports];
  };
  await page.route('**/api/v1/research/overview*', route => route.fulfill({ json: selected(route.request().url()) }));
  await page.route('**/api/v1/research/status*', route => route.fulfill({ json: {
    reportId: selected(route.request().url()).id, markStatuses: {}, runningPeriod: null,
  } }));
  await page.route('**/api/v1/research/screener*', route => route.fulfill({ json: {
    reportId: new URL(route.request().url()).searchParams.get('reportId'), rows: [],
  } }));
  await page.goto('/?view=market');
  const group = page.getByRole('group', { name: '研究时段' });
  const automatic = group.getByRole('button', { name: '自动跟随美股交易时段' });
  await expect(automatic).toHaveAttribute('aria-pressed', 'true');
  await expect(page.getByRole('region', { name: '盘中跟踪' })).toBeVisible();
  await expect(page.locator('.dash-report-link')).toHaveAttribute('href', '/history/regular');
  await automatic.click();
  await expect(automatic).toHaveAttribute('aria-pressed', 'false');
  await expect(page).toHaveURL('/?view=market&period=intraday');
  phase = 'close';
  await page.clock.fastForward(6000);
  await expect(page.getByRole('region', { name: '盘中跟踪' })).toBeVisible();
  await automatic.click();
  await expect(automatic).toHaveAttribute('aria-pressed', 'true');
  await expect(page.getByRole('region', { name: '收盘复盘' })).toBeVisible();
  await group.getByRole('button', { name: '盘前', exact: true }).click();
  await expect(automatic).toHaveAttribute('aria-pressed', 'false');
  await page.clock.fastForward(6000);
  await expect(page.getByRole('region', { name: '盘前准备' })).toBeVisible();
  await automatic.click();
  await expect(page).toHaveURL('/?view=market');
  await expect(page.getByRole('region', { name: '收盘复盘' })).toBeVisible();
  await expect(page.locator('.dash-report-link')).toHaveAttribute('href', '/history/post');
  await expect(page.getByText('有新研究可查看。')).toHaveCount(0);
  await expect(page.getByRole('heading', { name: '报告收录情报' })).toBeVisible();
  phase = 'premarket';
  await page.clock.fastForward(6000);
  await expect(page.getByRole('region', { name: '盘前准备' })).toBeVisible();
  await expect(page.locator('.dash-report-link')).toHaveAttribute('href', '/history/pre');
  await expect(page.getByText('有新研究可查看。')).toHaveCount(0);
});

async function openLiveChart(page: Page, withExtras = false) {
  const sockets = await live(page);
  const report: Report = await (await page.request.get('/api/v1/research/overview?period=weekly')).json();
  report.period = 'intraday';
  if (withExtras) {
    const sample = report.marks.find(mark => mark.id === 'XNAS:QQQ')!;
    for (const name of ['EX1', 'EX2']) report.marks.push({ ...sample, name, id: 'XNAS:' + name });
  }
  for (const mark of report.marks) {
    if (mark.category === 'equity' || mark.category === 'crypto') {
      mark.asOf = '2026-11-30T21:00:00Z';
      mark.source = mark.category === 'crypto' ? 'coinbase' : 'yfinance';
    }
  }
  await page.route('**/api/v1/research/overview*', route => route.fulfill({ json: report }));
  await page.route('**/api/v1/research/status*', route => route.fulfill({ json: { reportId: report.id, markStatuses: {} } }));
  await page.route('**/api/v1/instruments/*/intraday', route => route.fulfill({ json: series('XNAS:QQQ') }));
  await page.goto('/?period=intraday');
  const chart = page.getByRole('slider', { name: '查看 QQQ 分时价格' });
  await expect(chart).toBeVisible();
  await expect.poll(() => sockets.size).toBeGreaterThanOrEqual(4);
  for (const [id, socket] of sockets) socket.send(JSON.stringify({
    source: id.startsWith('CRYPTO:') ? 'coinbase' : 'yfinance', asOf: at('15:00'), dayChangePct: -1.05,
    price: id === 'CRYPTO:BTC-USD' ? 45123.56 : 102.77,
  }));
  await expect(page.locator('.research-tiles .tile-quote[data-state=live]')).toHaveCount(4);
  return chart;
}

test('the chart fits a short laptop screen, expands into view, and restores the reading position on Escape', async ({ page }) => {
  await page.setViewportSize({ width: 1269, height: 714 });
  const chart = await openLiveChart(page);
  await expect(page.locator('.trend-inspection')).toContainText('常规 · 1 分钟收盘');
  const visible = await chart.evaluate(element => Math.min(innerHeight - element.getBoundingClientRect().top, element.clientHeight));
  expect(visible).toBeGreaterThanOrEqual(170);
  const initial = await page.evaluate(() => window.scrollY);
  await page.getByRole('button', { name: '展开图表' }).click();
  await expect(chart).toBeInViewport({ ratio: 1 });
  const restore = page.getByRole('button', { name: '还原图表' });
  expect((await restore.boundingBox())!.y).toBeGreaterThan(66);
  expect((await restore.boundingBox())!.y).toBeLessThan(136);
  await chart.press('Home');
  await chart.press('Enter');
  await chart.press('Escape');
  await expect(restore).toBeVisible();
  await chart.press('Escape');
  await expect(page.getByRole('button', { name: '展开图表' })).toBeVisible();
  await expect.poll(() => page.evaluate(() => window.scrollY)).toBe(initial);
});

test('the live chart clears the mobile navigation with four quotes and five session controls', async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 844 });
  const chart = await openLiveChart(page, true);
  const visible = await chart.evaluate(element => {
    const rect = element.getBoundingClientRect();
    return Math.min(innerHeight - 64 - rect.top, rect.height);
  });
  expect(visible).toBeGreaterThanOrEqual(110);
  const toggle = page.getByRole('button', { name: '全部 10 项' });
  await expect(toggle).toBeVisible();
  for (const width of [320, 360, 390, 430, 1269]) {
    await page.setViewportSize({ width, height: 844 });
    await expect.poll(() => page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true);
    const tabs = await page.getByRole('group', { name: '研究时段' }).getByRole('button')
      .evaluateAll(items => items.map(item => item.getBoundingClientRect().top));
    expect(new Set(tabs).size).toBe(1);
    const labels = await page.locator('.dash-status-strip > span:first-child, .trend-ranges button')
      .evaluateAll(nodes => nodes.map(node => {
        const text = document.createRange();
        text.selectNodeContents(node);
        const lineHeight = parseFloat(getComputedStyle(node).fontSize);
        return [node.textContent, text.getBoundingClientRect().height / lineHeight] as const;
      }));
    expect(labels.filter(([, lines]) => lines > 1.7), String(width)).toEqual([]);
    const bounds = (await page.locator('.dash-moves .heading-line').boundingBox())!;
    expect(Math.abs((await toggle.boundingBox())!.y - bounds.y), String(width)).toBeLessThan(8);
  }
});

test('temporary nulls, backward minutes and invalid intervals cannot erase the last usable intraday plot', async ({ page }) => {
  await live(page, 'XNAS:AAPL');
  let step = 0;
  await page.route('**/api/v1/instruments/*/intraday', route => {
    const data = series('XNAS:AAPL');
    if (++step === 2) return route.fulfill({ contentType: 'application/json', body: 'null' });
    if (step === 3) data.points.pop();
    if (step === 4) data.intervalMinutes = 5;
    if (step === 5) data.points.push({ asOf: at('14:59'), price: 150, phase: 'regular' });
    return route.fulfill({ json: data });
  });
  await page.goto('/stocks/XNAS%3AAAPL');
  await page.getByRole('button', { name: '查看分时' }).click();
  const plot = page.getByRole('slider', { name: '查看 AAPL 分时价格' });
  await expect(plot).toHaveAttribute('aria-valuetext', /14:35 UTC，103.00 USD/);
  await plot.press('Home');
  await plot.press('Enter');
  await page.clock.fastForward(61_000);
  await expect(page.getByText('分时刷新失败', { exact: false })).toBeVisible();
  for (const n of [3, 4, 5]) {
    await page.getByRole('button', { name: '重试分时' }).click();
    await expect.poll(() => step).toEqual(n);
    if (n < 5) await expect(page.getByRole('button', { name: '重试分时' })).toBeEnabled();
    await expect(plot).toHaveAttribute('aria-valuetext', /14:31 UTC.*已固定/);
  }
  await expect(page.getByText('分时刷新失败', { exact: false })).toHaveCount(0);
  await plot.press('Escape');
  await expect(plot).toHaveAttribute('aria-valuetext', /14:59 UTC，150.00 USD/);
});

test('a labeled premarket minute yields to the opening trade without carrying into the regular feed', async ({ page }) => {
  await page.clock.install({ time: new Date('2026-12-01T14:29:50Z') });
  let opened = false;
  const source: Overview = await (await page.request.get('/api/v1/instruments/XNAS%3AAAPL/overview')).json();
  source.marketMeta.source = 'yfinance';
  source.marketMeta.through = '2026-11-30T21:00:00Z';
  await page.route('**/api/v1/instruments/*/overview', route => route.fulfill({ json: source }));
  await page.route('**/api/v1/research/session', route => route.fulfill({ json: {
    isOpen: opened, phase: opened ? 'intraday' : 'premarket', extended: opened ? null : 'premarket',
    asOf: opened ? at('14:30') : '2026-12-01T14:29:50Z', opensAt: at('14:30'), closesAt: at('21:00'),
    lastClose: source.marketMeta.through, nextChangeAt: opened ? at('21:00') : at('14:30'),
    nextOpen: opened ? '2026-12-02T14:30:00Z' : at('14:30'),
  } }));
  let stream: WebSocketRoute | undefined;
  await page.routeWebSocket('**/api/v1/live/instruments/*', socket => {
    stream = socket;
    socket.onClose(() => { if (stream === socket) stream = undefined; });
  });
  await page.route('**/api/v1/instruments/*/quote?extended=true', route => route.fulfill({ json: {
    price: 98, source: 'yfinance', session: 'premarket', dayChangePct: -2, asOf: at('14:29'),
  } }));
  await page.route('**/api/v1/instruments/*/quote', route => route.fulfill({ body: 'null', contentType: 'application/json' }));
  await page.goto('/stocks/XNAS%3AAAPL');
  const header = page.getByRole('region', { name: '行情概览' });
  await expect(header).toContainText('盘前价');
  await expect(header.locator('.stock-price-reading')).toHaveText('98.00 USD');
  await expect(header).toContainText('1 分钟收盘');
  await expect.poll(() => !!stream).toBe(true);
  const pre = stream!;
  pre.send(JSON.stringify({ price: 99, source: 'yfinance', kind: 'trade', session: 'premarket',
    asOf: '2026-12-01T14:29:49Z', dayChangePct: -1 }));
  await expect(header.locator('.stock-price-reading')).toHaveText('99.00 USD');
  await expect(header).toContainText('推送成交');
  opened = true;
  await page.clock.fastForward(11_000);
  await expect(page.getByLabel('查看市场时钟')).toContainText('美股交易中');
  await expect.poll(() => !!stream).toBe(true);
  await expect(header).not.toContainText('盘前价');
  stream!.send(JSON.stringify({ price: 102, source: 'yfinance', asOf: at('14:30'), dayChangePct: 2 }));
  await expect(header.locator('.stock-price-reading')).toHaveText('102.00 USD');
  await expect(header).toContainText('最新报价');
});

test('盘前只统计可比的盘前分钟价，保留日程，开盘后不会混入常规成交', async ({ page }) => {
  await page.clock.install({ time: new Date('2026-12-01T14:29:50Z') });
  const settings = await (await page.request.get('/api/v1/research/settings')).json();
  const report: Report = await (await page.request.get('/api/v1/research/overview?period=weekly')).json();
  const lastClose = '2026-11-30T21:00:00Z';
  report.period = 'premarket';
  report.marks = report.marks.filter(mark => mark.category === 'equity' && !mark.id.endsWith(':intraday')).slice(0, 2)
    .map(mark => ({ ...mark, date: '2026-11-30', asOf: lastClose, source: 'yfinance', value: 100 }));
  report.calendar = [{ id: 'gdp', title: '国内生产总值', date: referenceDay, scheduledAt: null,
    url: 'https://example.test/gdp', instruments: [], source: 'test' }];
  await page.route('**/api/v1/research/settings', route => route.fulfill({ json: { ...settings, dataMode: 'live', instruments: [] } }));
  await page.route('**/api/v1/research/portfolio', route => route.fulfill({ json: { positions: [] } }));
  await page.route('**/api/v1/research/overview*', route => route.fulfill({ json: report }));
  await page.route('**/api/v1/research/status*', route => route.fulfill({ json: { reportId: report.id, markStatuses: {} } }));
  let opened = false;
  await page.route('**/api/v1/research/session', route => route.fulfill({ json: {
    phase: opened ? 'intraday' : 'premarket', isOpen: opened, extended: opened ? null : 'premarket',
    asOf: opened ? at('14:30') : '2026-12-01T14:29:50Z', lastClose, opensAt: at('14:30'), closesAt: at('21:00'),
    nextOpen: opened ? '2026-12-02T14:30:00Z' : at('14:30'), nextChangeAt: opened ? at('21:00') : at('14:30'),
  } }));
  await page.route('**/api/v1/instruments/*/quote?extended=true', route => route.fulfill({ json:
    route.request().url().includes('QQQ') ? { price: 98, source: 'yfinance', session: 'premarket', dayChangePct: null, asOf: at('14:29') }
      : { price: 100, source: 'yfinance', dayChangePct: 1.2, asOf: lastClose } }));
  await page.route('**/api/v1/instruments/*/quote', route => route.fulfill({ json: {
    price: 101, source: 'yfinance', dayChangePct: 1, asOf: at('14:30'),
  } }));
  await page.route('**/api/v1/instruments/*/intraday', route => route.fulfill({ json: {
    ...series('XNAS:QQQ'), points: series('XNAS:QQQ').points.slice(0, 2),
  } }));
  await page.goto('/?view=market&period=premarket');
  const panel = page.getByRole('region', { name: '盘前准备' });
  const trigger = panel.getByRole('button', { name: '展开盘前准备' });
  await expect(trigger).toHaveAccessibleDescription(/盘前较前收.*1 跌.*可比 1\/2/);
  await trigger.click();
  await expect(panel.locator('.period-prices li')).toHaveCount(1);
  await expect(panel.locator('.period-prices')).toContainText('−2.00%');
  await expect(panel.getByRole('link', { name: '国内生产总值' })).toBeVisible();
  opened = true;
  await page.clock.fastForward(11_000);
  await expect(page.locator('.trend-headline strong')).toHaveText('$101.00');
  const replay = panel.getByRole('list', { name: '盘前回看' });
  await expect(replay).toContainText('98.00 USD');
  await expect(replay).toContainText('−2.00%');
  await expect(replay).toContainText('14:29 UTC');
  await expect(replay).not.toContainText('101.00');
  await expect(replay.getByRole('button', { name: /重试 .* 分时/ })).toHaveCount(1);
  await expect(panel).toContainText('1 项日程');
  await expect(panel.getByRole('link', { name: '国内生产总值' })).toBeVisible();
  await expect(page.getByRole('button', { name: '盘前分时' })).toHaveAttribute('aria-pressed', 'true');
});

test('盘前开始主动读取分钟报价，时钟显示下一边界，不必等一分钟轮询', async ({ page }) => {
  await page.clock.install({ time: new Date('2026-12-01T08:59:55Z') });
  const data: Overview = await (await page.request.get('/api/v1/instruments/XNAS%3AAAPL/overview')).json();
  data.marketMeta.source = 'yfinance';
  data.marketMeta.through = '2026-11-30T21:00:00Z';
  data.bars.at(-1)!.sessionDate = '2026-11-30';
  data.indicators.at(-1)!.sessionDate = '2026-11-30';
  await page.route('**/api/v1/instruments/*/overview', route => route.fulfill({ json: data }));
  let next = false;
  await page.route('**/api/v1/research/session', route => route.fulfill({ json: {
    phase: next ? 'premarket' : 'close', extended: next ? 'premarket' : null, isOpen: false,
    asOf: next ? at('09:00') : '2026-12-01T08:59:55Z', lastClose: '2026-11-30T21:00:00Z',
    opensAt: at('14:30'), closesAt: at('21:00'), nextOpen: at('14:30'), nextChangeAt: next ? at('14:30') : at('09:00'),
  } }));
  let calls = 0;
  await page.route('**/api/v1/instruments/*/quote?extended=true', route => {
    calls++;
    return route.fulfill({ contentType: 'application/json', body: 'null' });
  });
  await page.goto('/stocks/XNAS%3AAAPL');
  const clock = page.getByLabel('查看市场时钟');
  await expect(clock).toContainText('美股休市');
  await clock.click();
  const popup = page.locator('.session-popover');
  await expect(popup).toContainText('下次盘前2026-12-01 09:00 UTC');
  expect(calls).toBe(0);
  next = true;
  await page.clock.fastForward(5400);
  await expect(clock).toContainText('美股盘前');
  await expect.poll(() => calls).toBe(1);
  await expect(popup).not.toContainText('下次盘前');
  await expect(page.getByRole('region', { name: '行情概览' })).toContainText('暂无盘前报价');
});

test('盘后结束时即使交易时钟卡住，旧的延时段价格也会让位给已发布收盘', async ({ page }) => {
  await page.clock.install({ time: new Date('2026-12-02T00:59:55Z') });
  const data: Overview = await (await page.request.get('/api/v1/instruments/XNAS%3AAAPL/overview')).json();
  data.marketMeta.source = 'yfinance';
  data.marketMeta.through = at('21:00');
  Object.assign(data.bars.at(-1)!, { sessionDate: referenceDay, close: 124 });
  data.indicators.at(-1)!.sessionDate = referenceDay;
  await page.route('**/api/v1/instruments/*/overview', route => route.fulfill({ json: data }));
  let release = () => {};
  const pending = new Promise<void>(resolve => { release = resolve; });
  let checks = 0;
  await page.route('**/api/v1/research/session', async route => {
    const first = ++checks === 1;
    if (!first) await pending;
    return route.fulfill({ json: {
      phase: 'close', isOpen: false, extended: first ? 'afterhours' : null, opensAt: at('14:30'), closesAt: at('21:00'),
      asOf: first ? '2026-12-02T00:59:55Z' : '2026-12-02T01:00:01Z', lastClose: at('21:00'),
      nextOpen: '2026-12-02T14:30:00Z', nextChangeAt: first ? '2026-12-02T01:00:00Z' : '2026-12-02T09:00:00Z',
    } });
  });
  await page.route('**/api/v1/instruments/*/quote?extended=true', route => route.fulfill({ json: {
    price: 125, source: 'yfinance', session: 'afterhours', dayChangePct: 1, asOf: '2026-12-02T00:59:00Z',
  } }));
  await page.goto('/stocks/XNAS%3AAAPL');
  const price = page.locator('.stock-price-reading');
  await expect(price).toHaveText('125.00 USD');
  await expect(page.locator('.stock-latest-change')).toHaveText('日涨跌幅+1.00%');
  await expect(page.locator('.stock-after-hours')).toContainText('较当日收盘 124.00 USD+0.81%');
  await page.getByLabel('查看市场时钟').click();
  await expect(page.locator('.session-popover')).toContainText('盘后结束2026-12-02 01:00 UTC');
  await page.clock.fastForward(5600);
  await expect.poll(() => checks).toBe(2);
  await expect(price).toHaveText('124.00 USD');
  await expect(page.locator('.stock-after-hours')).toHaveCount(0);
  release();
  await expect(page.getByLabel('查看市场时钟')).toContainText('美股休市');
  await expect(price).toHaveText('124.00 USD');
});

test('盘后推送早于分钟查询时，补齐基准但不覆盖较新的成交，整分钟成交也不生成收盘点', async ({ page }) => {
  await page.clock.install({ time: new Date(at('21:02')) });
  const path = '/api/v1/instruments/XNAS%3AQQQ';
  const overview: Overview = await (await page.request.get(path + '/overview')).json();
  overview.marketMeta.source = 'yfinance';
  overview.marketMeta.through = '2026-11-30T21:00:00Z';
  overview.bars.at(-1)!.sessionDate = '2026-11-30';
  overview.bars.at(-1)!.close = 99;
  await page.route('**' + path + '/overview', route => route.fulfill({ json: overview }));
  await page.route('**/api/v1/research/session', route => route.fulfill({ json: {
    phase: 'close', isOpen: false, extended: 'afterhours', opensAt: at('14:30'), closesAt: at('21:00'),
    asOf: at('21:02'), lastClose: at('21:00'), previousSessionClose: '2026-11-30T21:00:00Z',
    nextOpen: '2026-12-02T14:30:00Z', nextChangeAt: '2026-12-02T01:00:00Z',
  } }));
  const regularClose = { price: 100, source: 'yfinance', asOf: '2026-12-01T21:00:01Z', dayChangePct: 4.167 };
  const chart = series('XNAS:QQQ');
  chart.points.push({ phase: 'afterhours', asOf: at('21:01'), price: 101 });
  chart.previousClose = 96;
  await page.route('**/api/v1/instruments/*/intraday', route => route.fulfill({ json: chart }));
  const polling = Promise.withResolvers<void>();
  let calls = 0;
  await page.route('**/api/v1/instruments/*/quote?extended=true', async route => {
    calls++;
    await polling.promise;
    return route.fulfill({ json: {
      price: 101, source: 'yfinance', kind: 'minute', session: 'afterhours', dayChangePct: 5.208,
      asOf: at('21:01'), previousClose: 96, regularClose,
    } });
  });
  await page.routeWebSocket('**/api/v1/live/instruments/*', socket => {
    socket.send(JSON.stringify({ price: 98, source: 'yfinance', kind: 'trade', session: 'afterhours',
      asOf: at('21:02'), dayChangePct: null, previousClose: null, regularClose: null }));
  });
  await page.goto('/stocks/XNAS%3AQQQ');
  const header = page.getByRole('region', { name: '行情概览' });
  await expect(header.locator('.stock-price-reading')).toHaveText('98.00 USD');
  await expect(header).toContainText('推送成交');
  await expect(header).not.toContainText('较当日收盘');
  polling.resolve();
  await expect(header).toContainText('较当日收盘 100.00 USD');
  await expect(header.locator('.stock-after-hours strong')).toHaveText('−2.00%');
  await expect(header.locator('.stock-latest-change')).toContainText('+2.08%');
  await header.getByRole('button', { name: /查看日涨跌依据/ }).click();
  await expect(page.getByRole('dialog')).toContainText('行情源前收96.00 USD');
  await expect(page.getByRole('dialog')).toContainText('2026-11-30 收盘99.00 USD');
  await expect(page.getByRole('dialog')).toContainText('较归档收盘−1.01%');
  await expect(page.getByRole('dialog')).toContainText('盘后变动−2.00%');
  await expect(page.getByRole('dialog')).toContainText('主报价沿用行情源日涨跌');
  await page.keyboard.press('Escape');
  await page.getByRole('button', { name: '查看分时' }).click();
  await expect(page.locator('.session-single')).toContainText('101.00 USD');
  await page.clock.fastForward(31_000);
  await expect.poll(() => calls).toBeGreaterThan(1);
  await expect(page.locator('.session-single')).toContainText('21:01 UTC');
  await expect(header.locator('.stock-price-reading')).toHaveText('98.00 USD');
  await page.clock.fastForward(61_000);
  await expect(header).toContainText('收市成交');
  await expect(header.locator('.stock-price-reading')).toHaveText('100.00 USD');
});

test('新开个股页可直接显示首个盘后分钟，再用同源第二个分钟成图，超时后恢复核实的收市成交', async ({ page }) => {
  await page.clock.install({ time: new Date(at('21:01')) });
  await page.setViewportSize({ width: 320, height: 780 });
  const path = '/api/v1/instruments/XNAS%3AQQQ';
  const overview: Overview = await (await page.request.get(path + '/overview')).json();
  overview.marketMeta.source = 'yfinance';
  overview.marketMeta.through = '2026-11-30T21:00:00Z';
  overview.bars.at(-1)!.sessionDate = '2026-11-30';
  await page.route('**' + path + '/overview', route => route.fulfill({ json: overview }));
  await page.route('**/api/v1/research/session', route => route.fulfill({ json: {
    phase: 'close', isOpen: false, extended: 'afterhours', opensAt: at('14:30'), closesAt: at('21:00'),
    asOf: at('21:01'), lastClose: at('21:00'), nextOpen: '2026-12-02T14:30:00Z', nextChangeAt: '2026-12-02T01:00:00Z',
  } }));
  const regularClose = { price: 100, source: 'yfinance', asOf: '2026-12-01T21:00:02Z', dayChangePct: 2 };
  let minute = 1;
  await page.route('**/api/v1/instruments/*/quote?extended=true', route => route.fulfill({ json: {
    price: 100 + minute, source: 'yfinance', session: 'afterhours', dayChangePct: 3, asOf: at('21:0' + minute), regularClose,
  } }));
  const chart = series('XNAS:QQQ');
  chart.previousClose = 96;
  await page.route('**/api/v1/instruments/*/intraday', route => route.fulfill({ json: chart }));
  await page.goto('/stocks/XNAS%3AQQQ');
  const header = page.getByRole('region', { name: '行情概览' });
  await expect(header).toContainText('较当日收盘 100.00 USD');
  await page.getByRole('button', { name: '查看分时' }).click();
  await expect(page.locator('.session-single')).toContainText('101.00 USD');
  await expect(page.locator('.session-single')).toContainText('21:01 UTC');
  await expect(page.getByRole('slider', { name: '查看 QQQ 分时价格' })).toHaveCount(0);
  chart.points.push({ phase: 'afterhours', asOf: at('21:01'), price: 101 });
  minute = 2;
  await page.clock.fastForward(61_000);
  const slider = page.getByRole('slider', { name: '查看 QQQ 分时价格' });
  await expect(slider).toHaveAttribute('aria-valuetext', /21:02 UTC，102.00 USD，较当日收盘 \+2.00%/);
  await expect(slider).toHaveAttribute('aria-valuemax', '1');
  await expect.poll(() => page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(320);
  await page.clock.fastForward(95_000);
  await expect(header).toContainText('收市成交');
  await expect(header).toContainText('100.00 USD');
});

for (const published of [false, true]) test(`盘后日涨跌与收盘后变化单独标明，盘中不统计盘后报价（日线${published ? '已发布' : '待发布'}）`, async ({ page }) => {
  await page.clock.install({ time: new Date(at('21:04')) });
  const settings = await (await page.request.get('/api/v1/research/settings')).json();
  const report: Report = await (await page.request.get('/api/v1/research/overview?period=weekly')).json();
  const qqq = report.marks.find(mark => mark.id === 'XNAS:QQQ')!;
  report.createdAt = published ? at('21:03') : '2026-11-30T21:03:00Z';
  report.marks = [{ ...qqq, source: 'yfinance', ...published
    ? { value: 100, date: referenceDay, asOf: at('21:00') }
    : { value: 96, date: '2026-11-30', asOf: '2026-11-30T21:00:00Z' } }];
  await page.route('**/api/v1/research/watchlist*', route => route.fulfill({ json: { rows: [] } }));
  await page.route('**/api/v1/research/settings', route => route.fulfill({ json: { ...settings, dataMode: 'live', instruments: [] } }));
  await page.route('**/api/v1/research/portfolio', route => route.fulfill({ json: { positions: [] } }));
  await page.route('**/api/v1/research/session', route => route.fulfill({ json: {
    phase: 'close', isOpen: false, extended: 'afterhours', opensAt: at('14:30'), closesAt: at('21:00'),
    asOf: at('21:04'), lastClose: at('21:00'), nextOpen: '2026-12-02T14:30:00Z', nextChangeAt: '2026-12-02T01:00:00Z',
  } }));
  await page.route('**/api/v1/research/overview*', route => route.fulfill({ json: { ...report,
    period: new URL(route.request().url()).searchParams.get('period') } }));
  await page.route('**/api/v1/research/status*', route => route.fulfill({ json: { reportId: report.id, markStatuses: {} } }));
  await page.route('**/api/v1/instruments/*/quote?extended=true', route => route.fulfill({ json: {
    price: 98, source: 'yfinance', session: 'afterhours', dayChangePct: 2.08, asOf: at('21:04'),
    regularClose: { price: published ? 99.5 : 100, source: 'yfinance', asOf: '2026-12-01T21:00:01Z', dayChangePct: 4.167 },
  } }));
  const session = series('XNAS:QQQ');
  session.previousClose = 96;
  session.points.push({ asOf: at('21:01'), price: 100.12, phase: 'afterhours' },
    { asOf: at('21:04'), price: 98, phase: 'afterhours' });
  await page.route('**/api/v1/instruments/*/intraday', route => route.fulfill({ json: session }));
  await page.goto('/?view=market&period=close');
  const trend = page.getByRole('region', { name: '行情走势' });
  await expect(page.locator('.dash-report-link')).toContainText(published ? /^盘后报告/ : /^上期盘后报告/);
  await expect(trend.locator('.trend-headline strong')).toHaveText('$98.00');
  await expect(trend.locator('.trend-headline')).toContainText('+2.08% 日涨跌');
  await expect(trend.locator('.trend-after-hours')).toHaveText('较当日收盘 100.00 USD −2.00%');
  const moves = page.getByRole('region', { name: '市场涨跌' });
  const scopes = moves.getByRole('group', { name: '涨跌榜范围' });
  await expect(moves.locator('.dash-move-value')).toHaveText('+2.08%');
  await scopes.getByRole('button', { name: '盘后变动' }).click();
  await expect(moves.locator('.dash-move-value')).toHaveText('−2.00%');
  await expect(moves.locator('.dash-move-close')).toHaveText('100.00');
  await expect(moves.locator('.dash-move-price')).toHaveText('98.00');
  await expect(moves.getByRole('link', { name: /^QQQ / })).toHaveAttribute('href', '/stocks/XNAS%3AQQQ?chart=afterhours');
  await expect(trend.getByRole('link', { name: '查看分时详情' })).toHaveAttribute('href', '/stocks/XNAS%3AQQQ?chart=afterhours');
  await expect(moves.locator('.dash-breadth')).toHaveText('0 涨1 跌');
  await expect(page.locator('.research-tiles .delta-badge')).toHaveText('日+2.08%');
  await expect(trend.getByRole('button', { name: '盘后分时' })).toHaveAttribute('aria-pressed', 'true');
  await expect(trend.getByRole('slider', { name: '查看 QQQ 分时价格' })).toHaveAttribute('aria-valuetext', /较当日收盘 −2.00%/);
  await expect(page.locator('.period-focus')).toContainText('1 跌');
  await trend.getByRole('button', { name: /查看日涨跌依据/ }).click();
  await expect(page.getByRole('dialog')).toContainText('日涨跌与上一交易日收盘价比较');
  await expect(page.getByRole('dialog')).toContainText('当日收盘100.00 USD');
  await expect(page.getByRole('dialog')).toContainText('盘后变动−2.00%');
  await page.keyboard.press('Escape');
  for (const width of [768, 390, 320]) {
    await page.setViewportSize({ width, height: 780 });
    await expect.poll(() => page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(width);
  }
  await scopes.getByRole('button', { name: '日涨跌' }).click();
  await expect(moves.locator('.dash-move-value')).toHaveText('+2.08%');
  await page.getByRole('group', { name: '研究时段' }).getByRole('button', { name: '盘中', exact: true }).click();
  await expect(page.locator('.period-focus')).toContainText('美股休市');
  await page.getByRole('button', { name: '展开盘中跟踪' }).click();
  await expect(page.locator('.period-content')).toContainText('本次交易已结束');
  const replay = page.getByRole('list', { name: '常规时段回看' });
  await expect(replay).toContainText('103.00 USD');
  await expect(replay).toContainText('+7.29%');
  await expect(replay).not.toContainText('98.00 USD');
  await expect(replay.getByRole('link', { name: 'QQQ' })).toHaveAttribute('href', '/stocks/XNAS%3AQQQ?chart=regular');
  await expect(trend.getByRole('button', { name: '常规分时' })).toHaveAttribute('aria-pressed', 'true');
  await expect(trend.locator('.trend-headline strong')).toHaveText('$98.00');
  if (published) {
    const path = '/api/v1/instruments/XNAS%3AQQQ/overview';
    const overview: Overview = await (await page.request.get(path)).json();
    overview.marketMeta.source = 'yfinance';
    overview.marketMeta.through = at('21:00');
    Object.assign(overview.bars.at(-1)!, { sessionDate: referenceDay, close: 100 });
    await page.route('**' + path, route => route.fulfill({ json: overview }));
    await scopes.getByRole('button', { name: '盘后变动' }).click();
    await moves.getByRole('link', { name: /^QQQ / }).click();
    await expect(page).toHaveURL('/stocks/XNAS%3AQQQ?chart=afterhours');
    await expect(page.getByRole('button', { name: '盘后分时' })).toHaveAttribute('aria-pressed', 'true');
    await expect(page.getByRole('slider', { name: '查看 QQQ 分时价格' })).toHaveAttribute('aria-valuetext', /较当日收盘 −2.00%/);
    await page.getByRole('button', { name: '查看日 K' }).click();
    await expect(page).toHaveURL('/stocks/XNAS%3AQQQ');
    await page.goBack();
    await expect(scopes.getByRole('button', { name: '盘后变动' })).toHaveAttribute('aria-pressed', 'true');
  }
  if (!published) {
    // The first quote in the new route is a duplicate. The auction must still outlive the minute.
    const path = '/api/v1/instruments/XNAS%3AQQQ/overview';
    const overview: Overview = await (await page.request.get(path)).json();
    overview.marketMeta.source = 'yfinance';
    overview.marketMeta.through = '2026-11-30T21:00:00Z';
    Object.assign(overview.bars.at(-1)!, { sessionDate: '2026-11-30', close: 96 });
    await page.route('**' + path, route => route.fulfill({ json: overview }));
    await page.getByRole('list', { name: '主要市场观察' }).getByRole('link', { name: 'QQQ', exact: true }).click();
    const header = page.getByRole('region', { name: '行情概览' });
    await expect(header).toContainText('98.00 USD');
    await page.clock.fastForward(91_000);
    await expect(header).toContainText('收市成交');
    await expect(header).toContainText('100.00 USD');
    await expect(header).not.toContainText('96.00 USD');
  }
});

test('盘后快照与收盘回退切换不推挤主图，手机和桌面持续显示可核实的收盘列', async ({ page }) => {
  await live(page);
  await page.clock.setSystemTime(new Date('2026-12-01T21:08:15Z'));
  const report: Report = await (await page.request.get('/api/v1/research/overview?period=weekly')).json();
  report.period = 'close';
  report.createdAt = at('21:08');
  report.marks = report.marks.filter(mark => ['XNAS:QQQ', 'ARCX:SPY', 'CRYPTO:BTC-USD', 'CRYPTO:ETH-USD'].includes(mark.id))
    .map(mark => ({ ...mark, source: mark.category === 'equity' ? 'yfinance' : 'coinbase', value: 677.99,
      move: 1.05, date: referenceDay, asOf: at('21:00') }));
  await page.route('**/api/v1/research/overview*', route => route.fulfill({ json: report }));
  await page.route('**/api/v1/research/status*', route => route.fulfill({ json: { reportId: report.id, markStatuses: {} } }));
  await page.route('**/api/v1/research/session', route => route.fulfill({ json: {
    phase: 'close', isOpen: false, extended: 'afterhours', opensAt: at('14:30'), closesAt: at('21:00'),
    asOf: '2026-12-01T21:08:15Z', lastClose: at('21:00'), nextOpen: '2026-12-02T14:30:00Z',
    nextChangeAt: '2026-12-02T01:00:00Z',
  } }));
  let active = true;
  await page.route('**/api/v1/instruments/*/quote?extended=true', route => route.fulfill({ contentType: 'application/json',
    body: JSON.stringify(active ? { price: 677.81, source: 'yfinance', kind: 'snapshot', session: 'afterhours',
      dayChangePct: .17, asOf: '2026-12-01T21:08:13Z' } : null) }));
  const data = series('XNAS:QQQ');
  data.points.push({ phase: 'afterhours', asOf: at('21:01'), price: 677.55 },
    { phase: 'afterhours', asOf: at('21:07'), price: 677.77 });
  await page.route('**/api/v1/instruments/*/intraday', route => {
    const id = decodeURIComponent(route.request().url().split('/').at(-2)!);
    return route.fulfill({ json: id === data.instrumentId ? data : series(id) });
  });
  await page.goto('/?view=market&period=close&moves=afterhours');
  const trend = page.getByRole('region', { name: '行情走势' });
  const cards = page.getByRole('list', { name: '主要市场观察' });
  const moves = page.getByRole('region', { name: '市场涨跌' });
  const row = moves.getByRole('link', { name: /^QQQ / });
  await expect(cards.getByRole('listitem')).toHaveCount(4);
  await expect(trend.locator('.trend-headline strong')).toHaveText('$677.81');
  await expect(trend.getByRole('slider')).toHaveAttribute('aria-valuetext', /21:07 UTC，677.77 USD/);
  await expect(row.locator('.dash-move-price')).toHaveText('677.81');
  await moves.getByRole('button', { name: '查看行情连接状态' }).click();
  await expect(page.getByRole('dialog')).toContainText('盘后 · 行情快照');
  await page.keyboard.press('Escape');
  async function layout() {
    const positions = [];
    for (const width of [320, 360, 390, 460, 768, 1024, 1269, 1440]) {
      await page.setViewportSize({ width, height: 780 });
      const sizes = await page.evaluate(() => {
        const box = (selector: string) => document.querySelector(selector)!.getBoundingClientRect();
        const rest = box('.dash-move-close');
        return {
          tiles: box('.research-tiles').height, heading: box('.trend-ranges').top - box('.market-trend').top,
          priceAligned: Math.abs(box('.research-tile-price').top - box('.research-tile:nth-child(2) .research-tile-price').top),
          fits: document.documentElement.scrollWidth <= innerWidth && rest.width > 0 &&
            rest.left >= box('.dash-move-name').right - 1 && rest.right <= box('.dash-move-price').left + 1,
        };
      });
      expect.soft(sizes.fits, width + ' 列宽').toBe(true);
      expect.soft(sizes.priceAligned, width + ' 价格对齐').toBeLessThan(2);
      positions.push({ width, tiles: Math.round(sizes.tiles), heading: Math.round(sizes.heading) });
    }
    return positions;
  }
  const prices = await layout();
  active = false;
  await page.clock.fastForward(91_000);
  await expect(trend.locator('.trend-headline strong')).toHaveText('$677.99');
  await expect(row.locator('.dash-move-price')).toHaveText('—');
  await expect(row.locator('.dash-move-close')).toHaveText('677.99');
  await expect(row.locator('.dash-move-value')).toHaveText('—');
  expect(await layout()).toEqual(prices);
  const pick = (name: string) => cards.getByRole('button', { name: '主图查看 ' + name, exact: true }).click();
  await pick('BTC/USD');
  await expect(trend.getByRole('slider', { name: '查看 BTC/USD 分时价格' })).toHaveAttribute('aria-valuetext', /00:15 UTC/);
  await pick('QQQ');
  await expect(trend.getByRole('button', { name: '盘后分时' })).toHaveAttribute('aria-pressed', 'true');
  await trend.getByRole('button', { name: '20日', exact: true }).click();
  await pick('BTC/USD');
  await expect(trend.getByRole('button', { name: '20日', exact: true })).toHaveAttribute('aria-pressed', 'true');
});

test('手机行情卡价格与时间对齐，点击价格就可切换主图，代码仍打开标的', async ({ page }) => {
  await page.setViewportSize({ width: 360, height: 780 });
  await openLiveChart(page);
  const cards = page.getByRole('list', { name: '主要市场观察' });
  for (const width of [320, 360, 390, 412, 430, 460]) {
    await page.setViewportSize({ width, height: 780 });
    const measured = await cards.getByRole('listitem').evaluateAll(elements => elements.map(item => {
      const box = (selector: string) => item.querySelector(selector)!.getBoundingClientRect();
      const price = box('.research-tile-price strong');
      const time = box('time');
      const change = box('.delta-badge');
      const action = box('button.tile-trend');
      return { price: price.height, time: time.height, action: action.height,
        aligned: Math.abs((change.top + change.bottom) - (time.top + time.bottom)) < 6,
        contained: Math.max(time.right, price.right, action.right) <= item.getBoundingClientRect().right + 1,
      };
    }));
    for (const item of measured) {
      expect.soft(item.price, '报价高度 ' + width).toBeLessThan(29);
      expect.soft(item.time, '报价时间 ' + width).toBeLessThan(23);
      expect.soft(item.action, '换图按钮 ' + width).toBeGreaterThan(29);
      expect.soft(item.aligned && item.contained, '对齐 ' + width + ' ' + JSON.stringify(item)).toBe(true);
    }
  }
  await page.setViewportSize({ width: 360, height: 780 });
  const spy = cards.getByRole('button', { name: '主图查看 SPY', exact: true });
  await spy.click();
  await expect(spy).toHaveAttribute('aria-pressed', 'true');
  await expect(page.getByLabel('走势标的')).toHaveValue('ARCX:SPY');
  await expect(cards.getByRole('link', { name: 'SPY', exact: true })).toHaveAttribute('href', '/stocks/ARCX%3ASPY');
});

test('个股分时时段可直达，换股沿用时段，切图不重载目录和日线', async ({ page }) => {
  await live(page, 'XNAS:AAPL');
  const mu = '/api/v1/instruments/XNAS%3AMU/overview';
  const overview: Overview = await (await page.request.get(mu)).json();
  overview.marketMeta.source = 'yfinance';
  await page.route('**' + mu, route => route.fulfill({ json: overview }));
  const reads = { catalog: 0, daily: 0, intraday: 0 };
  page.on('request', request => {
    const path = new URL(request.url()).pathname;
    if (path === '/api/v1/instruments') reads.catalog++;
    if (path.endsWith('/overview') && path.includes('/instruments/')) reads.daily++;
  });
  await page.route('**/api/v1/instruments/*/intraday', route => {
    reads.intraday++;
    return route.fulfill({ json: series(decodeURIComponent(route.request().url().split('/').at(-2)!)) });
  });
  await page.goto('/stocks/XNAS%3AAAPL?ref=market&chart=premarket');
  const pre = page.getByRole('button', { name: '盘前分时' });
  const price = page.getByRole('slider', { name: '查看 AAPL 分时价格' });
  await expect(pre).toHaveAttribute('aria-pressed', 'true');
  await expect(price).toHaveAttribute('aria-valuetext', /14:29 UTC/);
  const initial = { ...reads };
  await page.getByRole('button', { name: '常规分时' }).click();
  await expect(page).toHaveURL('/stocks/XNAS%3AAAPL?ref=market&chart=regular');
  await expect(price).toHaveAttribute('aria-valuetext', /14:35 UTC/);
  await pre.click();
  await expect(price).toHaveAttribute('aria-valuetext', /14:29 UTC/);
  expect(reads).toEqual(initial);
  await page.reload();
  await expect(pre).toHaveAttribute('aria-pressed', 'true');
  await page.getByRole('button', { name: /选择标的/ }).click();
  const picker = page.getByRole('combobox', { name: '搜索标的' });
  await picker.fill('XNAS:MU');
  await picker.press('Enter');
  await expect(page).toHaveURL('/stocks/XNAS%3AMU?chart=premarket');
  await expect(page.getByRole('slider', { name: '查看 MU 分时价格' })).toHaveAttribute('aria-valuetext', /14:29 UTC/);
  await page.getByRole('button', { name: '查看日 K' }).click();
  await expect(page).toHaveURL('/stocks/XNAS%3AMU');
  await page.goBack();
  await expect(page).toHaveURL('/stocks/XNAS%3AAAPL?ref=market&chart=premarket');
  await expect(price).toHaveAttribute('aria-valuetext', /14:29 UTC/);
  await page.goto('/stocks/XNAS%3AAAPL?chart=invalid');
  await expect(page.getByRole('button', { name: '查看日 K' })).toHaveAttribute('aria-pressed', 'true');
});

test('行情卡分时与主图共用数据，切换时段同步，窄卡不为隐藏的小图发请求', async ({ page }) => {
  await live(page);
  await page.setViewportSize({ width: 320, height: 780 });
  const report: Report = await (await page.request.get('/api/v1/research/overview?period=weekly')).json();
  report.period = 'intraday';
  const ids = ['XNAS:QQQ', 'ARCX:SPY', 'CRYPTO:BTC-USD', 'CRYPTO:ETH-USD'];
  report.marks = report.marks.filter(mark => ids.includes(mark.id)).map(mark => ({ ...mark,
    source: mark.category === 'crypto' ? 'coinbase' : 'yfinance', asOf: '2026-11-30T21:00:00Z',
  }));
  await page.route('**/api/v1/research/overview*', route => route.fulfill({ json: report }));
  await page.route('**/api/v1/research/status*', route => route.fulfill({ json: { reportId: report.id, markStatuses: {} } }));
  const requests: string[] = [];
  await page.route('**/api/v1/instruments/*/intraday', route => {
    const id = decodeURIComponent(route.request().url().split('/').at(-2)!);
    requests.push(id);
    if (id === ids[3]) return route.fulfill({ json: series(ids[2]) });
    return route.fulfill({ json: series(id) });
  });
  await page.goto('/?period=intraday');
  const cards = page.getByRole('list', { name: '主要市场观察' });
  const trend = page.getByRole('region', { name: '行情走势' });
  await expect(trend.getByRole('slider', { name: '查看 QQQ 分时价格' })).toBeVisible();
  const tile = (name: string) => cards.getByRole('button', { name: '主图查看 ' + name, exact: true });
  await expect(tile('SPY').locator('small')).toBeHidden();
  expect(requests).toEqual([ids[0]]);
  await page.setViewportSize({ width: 1440, height: 900 });
  await expect(tile('SPY')).toHaveAccessibleDescription(/常规 · 3 个收盘点 · 1 处缺口/);
  await expect(tile('SPY').locator('.trend-line [stroke-dasharray]')).toHaveCount(1);
  await expect(tile('QQQ').locator('small')).toHaveText('常规');
  await expect(tile('BTC/USD').locator('small')).toHaveText('UTC 日');
  await expect(tile('ETH/USD').locator('small')).toHaveText(/近 \d+ 日/);
  await expect.poll(() => requests.slice().sort()).toEqual(ids.slice().sort());
  await trend.getByRole('button', { name: '盘前分时' }).click();
  await expect(tile('QQQ').locator('small')).toHaveText('盘前');
  await expect(tile('SPY')).toHaveAccessibleDescription(/盘前 · 2 个收盘点/);
  await expect(tile('SPY').locator('.trend-line [stroke-dasharray]')).toHaveCount(0);
  await expect(tile('BTC/USD').locator('small')).toHaveText('UTC 日');
  await tile('SPY').click();
  await expect(trend.getByRole('slider', { name: '查看 SPY 分时价格' })).toHaveAttribute('aria-valuetext', /14:29 UTC/);
  expect(requests).toHaveLength(4);
  await trend.getByRole('button', { name: '20日', exact: true }).click();
  await expect(tile('QQQ').locator('small')).toHaveText(/近 \d+ 日/);
  await page.clock.fastForward(61_000);
  await expect(trend.getByRole('button', { name: '20日', exact: true })).toHaveAttribute('aria-pressed', 'true');
  expect(requests).toHaveLength(4);
});

test('暂无报告也能按交易日回看自选分时，展开时分页加载，错日单独留空', async ({ page }) => {
  await live(page);
  await page.setViewportSize({ width: 320, height: 800 });
  await page.route('**/api/v1/research/overview*', route => route.fulfill({ body: 'null', contentType: 'application/json' }));
  await page.route('**/api/v1/research/status*', route => route.fulfill({ json: { reportId: null, runningPeriod: null } }));
  const ids = ['QQQ', 'SPY', 'AAPL', 'AMD', 'TSLA', 'NVDA', 'INTC', 'MSFT', 'GOOG'];
  await page.route('**/api/v1/research/watchlist', route => route.fulfill({ json: {
    rows: ids.map(symbol => ({
      instrumentId: 'XNAS:' + symbol, symbol, assetClass: 'equity', name: symbol, currency: 'USD',
      source: null, closeHistory: [], sessionDate: null, return1Pct: null,
    })),
  } }));
  const reads: string[] = [];
  await page.route('**/api/v1/instruments/*/intraday', route => {
    const id = decodeURIComponent(route.request().url().split('/').at(-2)!);
    reads.push(id);
    const data = series(id);
    if (id.endsWith('SPY')) {
      data.sessionDate = '2026-11-30';
      data.points.forEach(point => { point.asOf = point.asOf.replace(referenceDay, data.sessionDate); });
    }
    if (id.endsWith('AAPL')) data.previousClose = null;
    return route.fulfill({ json: data });
  });
  await page.goto('/?view=market&period=premarket');
  const panel = page.getByRole('region', { name: '盘前准备' });
  const trend = page.getByRole('region', { name: '行情走势' });
  await expect(trend.getByRole('slider')).toHaveAttribute('aria-valuetext', /14:29 UTC/);
  expect(reads).toEqual(['XNAS:QQQ']);
  await panel.getByRole('button', { name: '展开盘前准备' }).click();
  const recap = panel.getByRole('list', { name: '盘前回看' });
  const rows = recap.getByRole('listitem');
  await expect(rows).toHaveCount(8);
  await expect(rows.first()).toContainText('98.00 USD');
  await expect(rows.nth(1)).toContainText('该时段暂无记录');
  await expect(rows.nth(2)).toContainText('98.00 USD—');
  await expect.poll(() => reads.length).toBe(8);
  await expect(panel).toContainText('本时段尚无研究报告');
  await panel.getByRole('button', { name: '下一页' }).click();
  await expect(rows).toHaveCount(1);
  await expect(rows.first()).toContainText('GOOG98.00 USD');
  await expect.poll(() => reads.length).toBe(9);
  await expect.poll(() => page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(320);
  await panel.getByRole('button', { name: '收起盘前准备' }).click();
  await page.clock.fastForward(61_000);
  await expect.poll(() => reads.length).toBe(10);
  expect(reads.at(-1)).toBe('XNAS:QQQ');
});

test('返回和重载保持主图标的与时段，研究时段切换重置区间，不重复加载报告', async ({ page }) => {
  await live(page);
  const report: Report = await (await page.request.get('/api/v1/research/overview?period=weekly')).json();
  report.marks = report.marks.filter(mark => ['XNAS:QQQ', 'ARCX:SPY'].includes(mark.id))
    .map(mark => ({ ...mark, date: '2026-11-30', source: 'yfinance', asOf: '2026-11-30T21:00:00Z' }));
  const reports: string[] = [];
  await page.route('**/api/v1/research/overview*', route => {
    const period = new URL(route.request().url()).searchParams.get('period');
    reports.push(period!);
    return route.fulfill({ json: { ...report, period } });
  });
  await page.route('**/api/v1/research/status*', route => route.fulfill({ json: { reportId: report.id, markStatuses: {} } }));
  await page.route('**/api/v1/instruments/*/intraday', route => {
    const id = decodeURIComponent(route.request().url().split('/').at(-2)!);
    return route.fulfill({ json: series(id) });
  });
  await page.goto('/?view=market&period=intraday&moves=equity');
  const chart = page.getByRole('region', { name: '行情走势' });
  const choice = chart.getByRole('combobox', { name: '走势标的' });
  await choice.selectOption('ARCX:SPY');
  await chart.getByRole('button', { name: '盘前分时' }).click();
  await expect(page).toHaveURL('/?view=market&period=intraday&moves=equity&instrument=ARCX%3ASPY&chart=premarket');
  const slider = chart.getByRole('slider', { name: '查看 SPY 分时价格' });
  await expect(slider).toHaveAttribute('aria-valuetext', /14:29 UTC/);
  expect(reports).toEqual(['intraday']);
  await chart.getByRole('link', { name: '查看分时详情' }).click();
  await expect(page).toHaveURL('/stocks/ARCX%3ASPY?chart=premarket');
  await page.goBack();
  await expect(choice).toHaveValue('ARCX:SPY');
  await expect(slider).toHaveAttribute('aria-valuetext', /14:29 UTC/);
  await chart.getByRole('button', { name: 'K 线图' }).click();
  await chart.getByRole('button', { name: '20日', exact: true }).click();
  await expect(page).toHaveURL(url => url.searchParams.get('chart') === 'candles' && url.searchParams.get('days') === '20');
  await page.reload();
  await expect(choice).toHaveValue('ARCX:SPY');
  await expect(chart.locator('.trend-candles rect')).toHaveCount(21);
  await page.getByRole('group', { name: '研究时段' }).getByRole('button', { name: '盘前', exact: true }).click();
  await expect(page).toHaveURL('/?view=market&period=premarket&moves=equity&instrument=ARCX%3ASPY');
  await expect(slider).toHaveAttribute('aria-valuetext', /14:29 UTC/);
  await page.goBack();
  await expect(chart.locator('.trend-candles rect')).toHaveCount(21);
  await expect(choice).toHaveValue('ARCX:SPY');
});

test('盘前报告实际在盘中生成，首页和归档都标清时段，情报展示真实发布时间', async ({ page }) => {
  await live(page);
  const report: Report = await (await page.request.get('/api/v1/research/overview?period=weekly')).json();
  report.period = 'premarket';
  report.createdPhase = 'intraday';
  report.createdAt = at('14:52');
  report.events = [{ ...report.events[0], title: '交易时段内披露', publishedAt: at('14:47') }];
  await page.route('**/api/v1/research/overview*', route => route.fulfill({ json: report }));
  await page.route('**/api/v1/research/history/' + report.id, route => route.fulfill({ json: report }));
  await page.route('**/api/v1/research/status*', route => route.fulfill({ json: { reportId: report.id, markStatuses: {} } }));
  await page.setViewportSize({ width: 320, height: 780 });
  await page.goto('/?view=market&period=premarket');
  const reportLink = page.locator('.dash-report-link');
  await expect(reportLink).toContainText('盘中生成');
  await expect(reportLink).toContainText('14:52 UTC');
  const focus = page.getByRole('region', { name: '盘前准备' });
  await focus.getByRole('button', { name: '展开盘前准备' }).click();
  await expect(focus.locator('.period-stories')).toContainText('14:47 UTC');
  await expect(focus.getByRole('link', { name: '交易时段内披露' })).toHaveAttribute('href', '#event-' + report.events[0].id);
  await expect.poll(() => page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(320);
  await reportLink.click();
  await expect(page.getByRole('heading', { name: '盘前研究记录' })).toBeVisible();
  await expect(page.locator('.research-lead .report-timing')).toHaveText('盘中生成');
});

test('从个股分时带着盘前时段进入目录对比，自由更换股票，不要求已归档的报告', async ({ page }) => {
  await live(page, 'XNAS:AAPL');
  const board = await (await page.request.get('/api/v1/instruments/board?assetClass=equity')).json();
  board.dataMode = 'live';
  for (const row of board.rows) row.source = 'yfinance';
  await page.route('**/api/v1/instruments/board?*', route => route.fulfill({ json: board }));
  const requests: string[] = [];
  await page.route('**/api/v1/instruments/*/intraday', route => {
    const id = decodeURIComponent(route.request().url().split('/').at(-2)!);
    requests.push(id);
    return route.fulfill({ json: series(id) });
  });
  await page.goto('/stocks/XNAS%3AAAPL?chart=premarket');
  await page.getByRole('link', { name: '与 SPY 对比' }).click();
  await expect(page).toHaveURL('/stocks?compare=XNAS%3AAAPL%2CARCX%3ASPY&chart=premarket');
  const plot = page.getByRole('slider', { name: '查看共同分时点的涨跌幅' });
  await expect(plot).toHaveAttribute('aria-valuetext', /14:29 UTC.*AAPL.*SPY/);
  await page.getByRole('combobox', { name: '对比标的 2' }).selectOption('XNAS:MU');
  await expect(plot).toHaveAttribute('aria-valuetext', /14:29 UTC.*AAPL.*MU/);
  const before = requests.length;
  await page.getByRole('group', { name: '分时对比时段' }).getByRole('button', { name: '常规' }).click();
  await expect(plot).toHaveAttribute('aria-valuetext', /14:35 UTC.*AAPL.*MU/);
  expect(requests.length).toBe(before);
  await page.getByRole('button', { name: '日线对比' }).click();
  await expect(page.getByRole('slider', { name: '查看共同日期的涨跌幅' })).toHaveAttribute('aria-valuetext', /AAPL.*MU/);
  await expect(plot).toHaveCount(0);
  await page.getByRole('link', { name: '返回列表' }).click();
  await expect(page).toHaveURL('/stocks');
});

test('快速跳转按名称直达指定时段，时段和分时数据一致', async ({ page }) => {
  await live(page, 'XNAS:NVDA');
  await page.route('**/api/v1/instruments/*/intraday', route => route.fulfill({ json: series('XNAS:NVDA') }));
  await page.goto('/macro');
  await expect(page.getByLabel('查看市场时钟')).toContainText('美股交易中');
  await page.keyboard.press('Control+k');
  const dialog = page.getByRole('dialog', { name: '快速跳转' });
  const input = dialog.getByRole('searchbox');
  await input.fill('英伟达盘前');
  await expect(dialog.getByRole('button', { name: 'NVDA · 盘前' })).toBeVisible();
  await input.press('Enter');
  await expect(page).toHaveURL('/stocks/XNAS%3ANVDA?chart=premarket');
  await expect(page.getByRole('slider', { name: '查看 NVDA 分时价格' })).toHaveAttribute('aria-valuetext', /14:29 UTC，98.00 USD/);
  await page.keyboard.press('Control+k');
  await input.fill('盘中 NVDA SPY');
  await expect(dialog.getByRole('button', { name: '盘中对比 · NVDA / SPY' })).toBeVisible();
  await input.press('Escape');
});

test('分时显示范围按实际时长，定位单点急变不改主报价，换时段不沿用旧读数', async ({ page }) => {
  const id = 'XNAS:AAPL';
  const sockets = await live(page, id);
  const data = series(id);
  data.points = [
    ...['13:10', '13:11', '13:13', '13:19', '13:30', '14:00', '14:20'].map((time, i) => ({
      phase: 'premarket' as const, asOf: at(time), price: [100, 106, 100, 101, 102, 105, 106][i],
    })),
    ...data.points.filter(point => point.phase === 'regular'),
  ];
  let reads = 0;
  await page.route('**/api/v1/instruments/*/intraday', route => { reads++; return route.fulfill({ json: data }); });
  await page.setViewportSize({ width: 390, height: 810 });
  await page.goto('/stocks/XNAS%3AAAPL?chart=premarket');
  const chart = page.getByRole('slider', { name: '查看 AAPL 分时价格' });
  const range = page.getByRole('combobox', { name: '分时显示范围' });
  await expect(chart).toHaveAttribute('aria-valuemax', '6');
  await expect.poll(() => sockets.has(id)).toBeTruthy();
  sockets.get(id)!.send(JSON.stringify({ price: 117.22, source: 'yfinance', asOf: at('15:00'), dayChangePct: 17.22 }));
  await expect(page.getByText(/117\.22/).first()).toBeVisible();
  const initial = reads;
  await page.getByText(/AAPL 13:11 UTC 短时波动/).click();
  await page.getByRole('button', { name: '定位 AAPL 13:11 UTC' }).click();
  await expect(chart).toHaveAttribute('aria-valuetext', /13:11 UTC，106.00 USD.*已固定/);
  await expect(page.locator('.trend-inspection')).toBeInViewport({ ratio: 1 });
  expect((await page.locator('.trend-inspection').boundingBox())!.y).toBeGreaterThanOrEqual(56);
  await expect(chart).toBeInViewport({ ratio: 1 });
  await expect(page.getByText(/117\.22/).first()).toBeVisible();
  await range.selectOption('60');
  await expect(chart).toHaveAttribute('aria-valuemax', '2');
  await expect(chart).toHaveAttribute('aria-valuetext', /14:20 UTC/);
  await expect(chart).not.toHaveAttribute('aria-valuetext', /已固定/);
  await expect(page.locator('.session-reversal')).toHaveCount(0);
  await range.selectOption('30');
  await expect(chart).toHaveAttribute('aria-valuemax', '1');
  await page.getByRole('button', { name: '常规分时' }).click();
  await expect(range).toHaveCount(0);
  await expect(chart).toHaveAttribute('aria-valuetext', /14:35 UTC/);
  await expect(page.getByText(/117\.22/).first()).toBeVisible();
  expect(reads).toBe(initial);
  expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(390);
});
