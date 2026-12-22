import { expect, test } from '@playwright/test';
import type { Page, WebSocketRoute } from '@playwright/test';
import type { IntradaySeries } from '../src/stocks/contract';
import type { Report, Screener } from '../src/research/contract';

const stock = 'XNAS:QQQ', spy = 'ARCX:SPY', btc = 'CRYPTO:BTC-USD';
const day = '2026-12-01';
const at = (time: string) => day + 'T' + time + ':00Z';
const path = (ids: string[], chart = 'intraday') => '/screener/compare?' + new URLSearchParams({ compare: ids.join(','), chart });

function series(id: string): IntradaySeries {
  const crypto = id === btc;
  const offset = id === spy ? 100 : 0;
  return {
    instrumentId: id, source: crypto ? 'coinbase' : 'yfinance', sessionDate: day,
    intervalMinutes: crypto ? 5 : 1, previousClose: 99,
    points: crypto ? [
      { phase: 'utc', asOf: at('14:35'), price: 10 }, { phase: 'utc', asOf: at('14:40'), price: 11 },
      { phase: 'utc', asOf: at('14:50'), price: 9 },
    ] : [
      { phase: 'premarket', asOf: at('14:20'), price: 94 + offset },
      { phase: 'premarket', asOf: at('14:21'), price: 95 + offset },
      { phase: 'regular', asOf: at('14:35'), price: 100 + offset },
      { phase: 'regular', asOf: at('14:36'), price: 98 + offset },
      { phase: 'regular', asOf: at('14:40'), price: 110 - offset / 10 + offset },
      { phase: 'regular', asOf: at('14:50'), price: 105 + offset },
    ],
  };
}

async function terminal(page: Page, archived = true) {
  await page.clock.install({ time: new Date(at('15:00')) });
  const data: Screener = await (await page.request.get('/api/v1/research/screener')).json();
  const settings = await (await page.request.get('/api/v1/research/settings')).json();
  data.rows = data.rows.filter(row => [stock, spy, btc].includes(row.instrumentId)).map(row => ({ ...row,
    source: row.instrumentId === btc ? 'coinbase' : 'yfinance', sessionDate: archived ? '2026-11-30' : null,
    closeHistory: archived ? row.closeHistory : [],
  }));
  if (!archived) { data.reportId = null; data.reportCreatedAt = null; }
  const socket = new Map<string, WebSocketRoute>();
  const sessions = new Map(data.rows.map(row => [row.instrumentId, series(row.instrumentId)]));
  const reads: string[] = [];
  await page.route('**/api/v1/research/session', route => route.fulfill({ json: {
    phase: 'intraday', isOpen: true, asOf: at('15:00'), opensAt: at('14:30'), closesAt: at('21:00'),
    nextChangeAt: at('21:00'), nextOpen: '2026-12-02T14:30:00Z', extended: null, lastClose: '2026-11-30T21:00:00Z',
  } }));
  await page.route('**/api/v1/research/settings', route => route.fulfill({ json: { ...settings, dataMode: 'live' } }));
  await page.route('**/api/v1/research/screener*', route => route.fulfill({ json: data }));
  await page.routeWebSocket('**/api/v1/live/instruments/*', stream => {
    socket.set(decodeURIComponent(stream.url().split('/').at(-1)!), stream);
  });
  await page.route('**/api/v1/instruments/*/quote*', route => route.fulfill({ body: 'null', contentType: 'application/json' }));
  await page.route('**/api/v1/instruments/*/intraday', route => {
    const id = decodeURIComponent(route.request().url().split('/').at(-2)!);
    reads.push(id);
    const response = sessions.get(id);
    return response ? route.fulfill({ json: response }) : route.fulfill({ status: 503, json: {} });
  });
  return { socket, sessions, reads, data };
}

test('UTC 零点刷新时剔除昨日加密缓存，美股仍按纽约交易日展示', async ({ page }) => {
  const { sessions } = await terminal(page);
  await page.clock.setSystemTime(new Date('2026-12-01T23:59:45Z'));
  await page.goto(path([stock, btc], 'regular'));
  const slider = page.getByRole('slider', { name: '查看共同分时点的涨跌幅' });
  await expect(slider).toBeVisible();
  await page.clock.fastForward(61_000);
  await expect(page.getByText('没有足够的共同分时点')).toBeVisible();
  await expect(slider).toHaveCount(0);
  await expect(page.getByText(/分时刷新失败/)).toHaveCount(0);
  await page.goto(path([stock, spy], 'regular'));
  await expect(slider).toHaveAttribute('aria-valuetext', /14:50 UTC.*QQQ.*SPY/);
  sessions.delete(spy);
  await page.clock.fastForward(61_000);
  await expect(page.getByText(/SPY 的分时刷新失败/)).toBeVisible();
  await expect(slider).toBeVisible();
});

test('首页切分时后直接对比同一时段，调整和日线对比分开', async ({ page }) => {
  const { data, reads } = await terminal(page);
  const report: Report = await (await page.request.get('/api/v1/research/overview?period=weekly')).json();
  report.period = 'intraday';
  report.marks = report.marks.filter(mark => [stock, spy].includes(mark.id)).map(mark => ({
    ...mark, source: 'yfinance', asOf: '2026-11-30T21:00:00Z',
  }));
  await page.route('**/api/v1/research/overview*', route => route.fulfill({ json: report }));
  await page.route('**/api/v1/research/status*', route => route.fulfill({ json: { reportId: report.id, markStatuses: {} } }));
  await page.goto('/?view=market&period=intraday');
  const trend = page.getByRole('region', { name: '行情走势' });
  await trend.getByRole('button', { name: '盘前分时' }).click();
  const link = trend.getByRole('link', { name: '对比 QQQ 与 SPY' });
  await expect(link).toHaveAttribute('href', path([stock, spy], 'premarket'));
  await page.setViewportSize({ width: 320, height: 780 });
  await expect(link).toBeVisible();
  await link.click();
  const slider = page.getByRole('slider', { name: '查看共同分时点的涨跌幅' });
  await expect(slider).toHaveAttribute('aria-valuetext', /14:21 UTC.*QQQ.*\+1.06%.*SPY.*\+0.52%/);
  await expect(page).toHaveTitle('分时对比 · richman');
  await page.getByRole('group', { name: '分时对比时段' }).getByRole('button', { name: '常规' }).click();
  await expect(slider).toHaveAttribute('aria-valuetext', /14:50 UTC.*QQQ.*\+5.00%.*SPY.*\+2.50%/);
  await expect(page).toHaveURL(path([stock, spy], 'regular'));
  const count = reads.length;
  await page.getByRole('link', { name: '日线对比' }).click();
  await expect(page).toHaveURL(url => url.searchParams.get('reportId') === data.reportId && !url.searchParams.has('chart'));
  await expect(page.getByRole('heading', { name: '走势对比', exact: true })).toBeVisible();
  await expect(page).toHaveTitle('走势对比 · richman');
  expect(reads).toHaveLength(count);
});

test('共同分时点对齐美股与加密资产，最新价不改写比较区间，失败保留并恢复', async ({ page }) => {
  const { socket, sessions, reads } = await terminal(page);
  await page.goto(path([stock, btc]));
  const slider = page.getByRole('slider', { name: '查看共同分时点的涨跌幅' });
  await expect(slider).toHaveAttribute('aria-valuetext', /14:50 UTC.*QQQ.*\+5.00%.*BTC.*−10.00%/);
  await expect(slider).toHaveAttribute('aria-valuemax', '2');
  await expect(page.getByText(/虚线跨过 1 处/)).toBeVisible();
  await expect(slider.locator('[stroke-dasharray]')).toHaveCount(2);
  await expect(slider.locator('g[data-line] path').first()).not.toHaveCSS('stroke', 'none');
  const table = page.getByRole('table', { name: '最新行情与共同区间' });
  const btcLegend = page.getByRole('button', { name: /突出显示 BTC/ });
  const btcMove = table.getByRole('row', { name: /BTC/ }).locator('[data-direction="down"]').last();
  const ink = await btcMove.evaluate(node => getComputedStyle(node).color);
  await expect(btcLegend.locator('b')).toHaveCSS('color', ink);
  await expect(btcLegend.locator('.comparison-key')).not.toHaveCSS('background-color', ink);
  await slider.press('ArrowLeft');
  await expect(slider).toHaveAttribute('aria-valuetext', /14:40 UTC.*\+10.00%.*\+10.00%/);
  await expect(slider.locator('.comparison-guide')).toHaveAttribute('style', /33\.33/);
  await expect(btcLegend.locator('b')).toHaveAttribute('data-direction', 'up');
  await expect(btcLegend.locator('b')).not.toHaveCSS('color', ink);
  const qqq = table.getByRole('row', { name: /QQQ/ });
  await expect(qqq.getByRole('link')).toHaveAttribute('href', '/stocks/XNAS%3AQQQ?chart=regular');
  await expect.poll(() => socket.has(stock)).toBe(true);
  socket.get(stock)!.send(JSON.stringify({ price: 123.45, asOf: at('15:00'), source: 'yfinance', dayChangePct: 7.5 }));
  await expect(qqq).toContainText('123.45');
  await expect(qqq).toContainText('+7.50%');
  await expect(qqq).toContainText('+5.00%');
  await expect(slider).toHaveAttribute('aria-valuetext', /14:40 UTC/);
  sessions.delete(btc);
  const retry = page.getByRole('button', { name: '刷新分时' });
  await retry.click();
  await expect(page.getByText(/BTC.*分时刷新失败/)).toBeVisible();
  await expect(slider).toHaveAttribute('aria-valuetext', /14:50 UTC/);
  sessions.set(btc, { ...series(btc), points: series(btc).points.slice(0, 2) });
  await retry.click();
  await expect.poll(() => reads.length).toBe(6);
  await expect(retry).toBeEnabled();
  await expect(slider).toHaveAttribute('aria-valuetext', /14:50 UTC/);
  sessions.set(btc, series(btc));
  sessions.get(btc)!.points.push({ phase: 'utc', asOf: at('14:55'), price: 12 });
  sessions.get(stock)!.points.push({ phase: 'regular', asOf: at('14:55'), price: 120 });
  await page.clock.fastForward(61_000);
  await expect(slider).toHaveAttribute('aria-valuetext', /14:55 UTC.*\+20.00%.*\+20.00%/);
  await expect(page.getByText(/BTC.*分时刷新失败/)).toHaveCount(0);
  await page.getByRole('group', { name: '分时对比时段' }).getByRole('button', { name: '盘后' }).click();
  await expect(page.getByText('没有足够的共同分时点')).toBeVisible();
  await expect(slider).toHaveCount(0);
  await expect(qqq.getByRole('link')).toHaveAttribute('href', '/stocks/XNAS%3AQQQ?chart=afterhours');
});

test('没有归档日线的自选也能在手机选择分时对比，返回调整保留筛选', async ({ page }) => {
  await page.setViewportSize({ width: 320, height: 780 });
  await terminal(page, false);
  await page.goto('/screener?asset=equity');
  const first = page.getByRole('checkbox', { name: '对比 QQQ' });
  await first.check();
  await page.getByRole('checkbox', { name: '对比 SPY' }).check();
  const link = page.getByRole('link', { name: '分时对比', exact: true });
  await expect(link).toBeVisible();
  await link.click();
  await expect(page.getByRole('slider', { name: '查看共同分时点的涨跌幅' })).toHaveAttribute('aria-valuemax', '3');
  await expect(page.getByRole('link', { name: '日线对比' })).toHaveCount(0);
  await expect(page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).resolves.toBe(true);
  await page.getByRole('link', { name: '调整标的' }).click();
  await expect(first).toBeChecked();
  await expect(page).toHaveURL(url => !url.searchParams.has('chart') && url.searchParams.get('asset') === 'equity');
});

test('历史报告、未知标的、禁用最新报价时不请求分时数据', async ({ page }) => {
  const { reads, data } = await terminal(page);
  await page.goto(path([stock, spy]) + '&reportId=' + data.reportId);
  await expect(page.getByRole('heading', { name: '走势对比', exact: true })).toBeVisible();
  await page.goto(path([stock, 'FAKE']));
  await expect(page.getByText('请选择 2–4 个真实行情标的')).toBeVisible();
  await page.addInitScript(() => localStorage.setItem('richman.dashboard.quotes', 'false'));
  await page.goto(path([stock, spy]));
  await expect(page.getByRole('button', { name: '恢复最新报价' })).toBeVisible();
  expect(reads).toHaveLength(0);
  await page.getByRole('button', { name: '恢复最新报价' }).click();
  await expect(page.getByRole('slider', { name: '查看共同分时点的涨跌幅' })).toBeVisible();
});

test('手机对比操作栏限高，操作不折行，长标的可用键盘移除', async ({ page }) => {
  await terminal(page);
  await page.goto('/screener?compare=' + encodeURIComponent([stock, spy, btc].join(',')));
  const toolbar = page.getByRole('group', { name: '已选对比标的' });
  await expect(toolbar.getByRole('link', { name: '日线对比' })).toBeVisible();
  for (const width of [320, 360, 390, 480, 768]) {
    await page.setViewportSize({ width, height: 780 });
    await expect.poll(() => toolbar.evaluate(group => {
      const buttons = [...group.querySelectorAll('a')].map(link => link.getBoundingClientRect());
      return group.getBoundingClientRect().height <= 122 && buttons.length === 2 &&
        Math.abs(buttons[0].top - buttons[1].top) < 4 && buttons.every(b => b.height < 50) &&
        document.documentElement.scrollWidth <= innerWidth;
    })).toBe(true);
  }
  await page.setViewportSize({ width: 320, height: 780 });
  await toolbar.getByRole('button', { name: /移除 BTC/ }).press('Enter');
  await expect(page.getByRole('checkbox', { name: '对比 BTC/USD', exact: true })).not.toBeChecked();
  await toolbar.getByRole('button', { name: '清空对比' }).click();
  await expect(toolbar).toHaveCount(0);
});

test('定位分时突变，保留原始回撤，缩放按所见共同区间重算', async ({ page }) => {
  const { sessions, reads } = await terminal(page);
  for (const id of [stock, spy]) {
    sessions.get(id)!.points = ['13:00', '13:01', '13:03', '13:30', '13:50', '14:10', '14:20'].map((time, index) => ({
      phase: 'premarket', asOf: at(time), price: id === spy ? [100, 94, 100, 101, 102, 104, 103][index] : 200 + index,
    }));
  }
  await page.setViewportSize({ width: 320, height: 770 });
  await page.goto(path([stock, spy], 'premarket'));
  const slider = page.getByRole('slider', { name: '查看共同分时点的涨跌幅' });
  const spyRow = page.getByRole('table', { name: '最新行情与共同区间' }).getByRole('row', { name: /^SPY/ });
  const range = page.getByRole('combobox', { name: '分时显示范围' });
  await expect(slider).toHaveAttribute('aria-valuemax', '6');
  const initial = reads.length;
  await expect(spyRow).toContainText('−6.00%');
  const notice = page.getByText(/SPY 13:01 UTC 短时波动/);
  await notice.click();
  await expect(slider.locator('.reversal-marker')).toHaveCount(1);
  await expect(page.locator('.session-reversal')).toContainText('13:03 UTC100.00');
  await page.getByRole('button', { name: '定位 SPY 13:01 UTC' }).click();
  await expect(slider).toBeFocused();
  await expect(page.locator('.comparison-readout')).toBeInViewport({ ratio: 1 });
  expect((await page.locator('.comparison-readout').boundingBox())!.y).toBeGreaterThanOrEqual(56);
  await expect(slider).toBeInViewport({ ratio: 1 });
  await expect(slider).toHaveAttribute('aria-valuetext', /13:01 UTC.*SPY −6.00%/);
  await slider.press('ArrowRight');
  await expect(slider).toHaveAttribute('aria-valuetext', /13:03 UTC/);
  await range.selectOption('30');
  await expect(slider).toHaveAttribute('aria-valuemax', '2');
  await expect(slider).toHaveAttribute('aria-valuetext', /14:20 UTC.*SPY \+0.98%/);
  await expect(spyRow).toContainText('−0.96%');
  await expect(notice).toHaveCount(0);
  await expect(page.getByText('共 3 个共同点')).toBeVisible();
  await range.selectOption('0');
  await expect(notice).toBeVisible();
  await expect(spyRow).toContainText('−6.00%');
  expect(reads).toHaveLength(initial);
  expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(320);
});

test('固定对比时刻后继续刷新末价，取消固定回到新末点，滚动窗口不会把旧读数挪到新时间', async ({ page }) => {
  const { sessions } = await terminal(page);
  await page.setViewportSize({ width: 320, height: 720 });
  for (const id of [stock, spy]) {
    sessions.get(id)!.points = ['13:00', '13:20', '13:30', '13:55', '14:00'].map((time, i) => ({
      phase: 'premarket', asOf: at(time), price: (id === spy ? 200 : 100) + i,
    }));
  }
  await page.goto(path([stock, spy], 'premarket'));
  const chart = page.getByRole('slider', { name: '查看共同分时点的涨跌幅' });
  const unpin = page.getByRole('button', { name: '取消固定，返回区间末点' });
  const refresh = page.getByRole('button', { name: '刷新分时' });
  const append = (time: string, price: number) => {
    for (const id of [stock, spy]) sessions.get(id)!.points.push({ phase: 'premarket', asOf: at(time), price });
  };
  await chart.press('Enter');
  await expect(chart).toHaveAttribute('aria-valuetext', /14:00 UTC.*已固定/);
  append('14:05', 102);
  await refresh.click();
  await expect(chart).toHaveAttribute('aria-valuemax', '5');
  await expect(chart).toHaveAttribute('aria-valuetext', /14:00 UTC.*已固定/);
  await unpin.click();
  await expect(chart).toBeFocused();
  await expect(chart).toHaveAttribute('aria-valuetext', /14:05 UTC/);
  await chart.press('Home');
  await chart.press('Space');
  await expect(unpin).toBeVisible();
  await chart.press('Escape');
  await expect(chart).toHaveAttribute('aria-valuetext', /14:05 UTC/);
  await page.getByRole('combobox', { name: '分时显示范围' }).selectOption('30');
  await chart.press('Home');
  await chart.press('Enter');
  await expect(chart).toHaveAttribute('aria-valuetext', /13:55 UTC.*已固定/);
  append('14:26', 108);
  await refresh.click();
  await expect(chart).toHaveAttribute('aria-valuetext', /14:26 UTC/);
  await expect(unpin).toHaveCount(0);
  await chart.press('Home');
  await chart.press('End');
  append('14:27', 105);
  await page.clock.fastForward(61_000);
  await expect(chart).toHaveAttribute('aria-valuetext', /14:27 UTC/);
  await expect(unpin).toHaveCount(0);
  expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(320);
});
