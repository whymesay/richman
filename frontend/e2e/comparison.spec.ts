import { expect, test } from '@playwright/test';
import type { Screener } from '../src/research/contract';

const pair = 'XNAS:QQQ,CRYPTO:BTC-USD';

test('keeps a pair across filters and reopens the same comparison with an editable research question', async ({ page }) => {
  let reads = 0;
  page.on('request', (request) => {
    if (new URL(request.url()).pathname === '/api/v1/research/screener') reads++;
  });
  await page.goto('/screener');
  const search = page.getByRole('searchbox', { name: '搜索标的' });
  const qqq = page.getByRole('checkbox', { name: '对比 QQQ' });
  const btc = page.getByRole('checkbox', { name: '对比 BTC/USD', exact: true });
  await search.fill('QQQ');
  await qqq.check();
  await search.fill('BTC/USD');
  await expect(qqq).toHaveCount(0);
  await btc.check();
  await page.getByRole('button', { name: '清除筛选' }).click();
  await expect(qqq).toBeChecked();
  await expect(btc).toBeChecked();
  await search.fill('QQQ');
  await expect(page).toHaveURL((url) => url.searchParams.get('compare') === pair && url.searchParams.get('q') === 'QQQ');
  expect(reads).toBe(1);
  const report = await page.getByRole('link', { name: '查看原报告' }).getAttribute('href');
  await page.getByRole('link', { name: '对比走势', exact: true }).click();
  await expect(page.getByRole('heading', { name: '走势对比', level: 1 })).toBeVisible();
  await expect(page).toHaveURL((url) => url.pathname === '/screener/compare' && `/history/${url.searchParams.get('reportId')}` === report);
  await expect(page.getByRole('button', { name: '20 期', exact: true })).toHaveAttribute('aria-pressed', 'true');
  const five = page.getByRole('button', { name: '5 期', exact: true });
  await five.click();
  await expect(page).toHaveURL((url) => url.searchParams.get('range') === '5');
  await page.reload();
  await expect(five).toHaveAttribute('aria-pressed', 'true');
  await page.getByRole('link', { name: '调整标的' }).click();
  await expect(search).toHaveValue('QQQ');
  await expect(qqq).toBeChecked();
  await page.getByRole('link', { name: '对比走势', exact: true }).click();
  await page.getByRole('link', { name: '研究相关性' }).click();
  await expect(page).toHaveURL((url) => url.pathname === '/workspace'
    && url.searchParams.get('left') === 'XNAS:QQQ' && url.searchParams.get('right') === 'CRYPTO:BTC-USD');
  await expect(page.getByRole('textbox', { name: '研究问题' })).toHaveValue(/QQQ.*BTC.*相关性/);
});

test('limits the selection to four instruments and releases the slot when unchecked', async ({ page }) => {
  await page.goto('/screener');
  const checkbox = (symbol: string) => page.getByRole('checkbox', { name: `对比 ${symbol}`, exact: true });
  for (const symbol of ['QQQ', 'SPY', 'MU', 'TLT']) await checkbox(symbol).check();
  await expect(checkbox('SOXX')).toBeDisabled();
  await checkbox('QQQ').uncheck();
  await checkbox('SOXX').check();
  await expect(checkbox('QQQ')).toBeDisabled();
});

test('steps through shared closing dates and rebases both returns on the same day on mobile', async ({ page, request }) => {
  const data: Screener = await (await request.get('/api/v1/research/screener')).json();
  const equity = data.rows.find((row) => row.instrumentId === 'XNAS:QQQ')!;
  const crypto = data.rows.find((row) => row.instrumentId === 'CRYPTO:BTC-USD')!;
  const date = (day: number) => `2026-11-${day}`;
  equity.closeHistory = [20, 23, 24, 25, 27, 30].map((day, i) => ({ sessionDate: date(day), close: 100 + 2 * i }));
  crypto.closeHistory = [15, 50, 88, 99, 45, 52, 54, 56, 58, 60, 62, 60].map((close, i) => ({ sessionDate: date(19 + i), close }));
  await page.route('**/api/v1/research/screener*', (route) => route.fulfill({ json: data }));
  await page.setViewportSize({ width: 390, height: 844 });
  await page.goto(`/screener/compare?${new URLSearchParams({ compare: pair, range: '5', reportId: data.reportId! })}`);
  const slider = page.getByRole('slider', { name: '查看共同日期的涨跌幅' });
  await slider.press('Home');
  await expect(slider).toHaveAttribute('aria-valuetext', /2026-11-20.*QQQ.*0\.00%.*BTC.*0\.00%/);
  await slider.press('ArrowRight');
  await expect(slider).toHaveAttribute('aria-valuetext', /2026-11-23.*QQQ.*\+2\.00%.*BTC.*[−-]10\.00%/);
  await slider.press('End');
  await expect(slider).toHaveAttribute('aria-valuetext', /2026-11-30.*QQQ.*\+10\.00%.*BTC.*\+20\.00%/);
  await slider.press('ArrowLeft');
  await expect(slider).toHaveAttribute('aria-valuetext', /2026-11-27/);
  const summary = page.getByRole('table', { name: '区间表现' });
  await expect(summary.getByRole('row', { name: /BTC\/USD/ })).toContainText('−10.00%');
  await page.getByRole('button', { name: '60 期', exact: true }).click();
  await expect(page.getByText('共同日线不足 60 期，已显示全部 5 期。')).toBeVisible();
  const highlight = page.getByRole('button', { name: '突出显示 QQQ' });
  await highlight.click();
  await expect(highlight).toHaveAttribute('aria-pressed', 'true');
  await page.getByText('逐日收盘价与累计涨跌幅', { exact: true }).click();
  const samples = page.getByRole('table', { name: '共同日期的收盘价与累计涨跌幅' });
  await expect(samples.getByRole('row')).toHaveCount(7);
  await expect(samples.getByRole('row', { name: /2026-11-23/ })).toContainText('45.00 (−10.00%)');
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth)).toBe(true);
});

test('keeps the original report when comparing a pair, reading evidence or choosing a benchmark', async ({ page, request }) => {
  const { reportId }: Screener = await (await request.get('/api/v1/research/screener')).json();
  await page.goto(`/history/${reportId}`);
  await page.getByRole('link', { name: '对比 QQQ 与 BTC-USD 的走势' }).click();
  await expect(page).toHaveURL((url) => url.searchParams.get('reportId') === reportId && url.searchParams.get('compare') === pair);
  const evidence = page.getByRole('table', { name: '区间表现' }).getByRole('link', { name: '证据 1' }).first();
  await expect(evidence).toHaveAttribute('href', new RegExp(`reportId=${reportId}$`));
  await page.getByRole('link', { name: '调整标的' }).click();
  await expect(page.getByRole('button', { name: '查看最新筛选' })).toBeVisible();
  const qqq = page.getByRole('row', { name: /QQQ/ });
  await qqq.getByRole('link', { name: '与基准 SPY 对比走势' }).click();
  await expect(page).toHaveURL((url) => url.searchParams.get('reportId') === reportId && url.searchParams.get('compare') === 'XNAS:QQQ,ARCX:SPY');
  await page.getByRole('link', { name: '调整标的' }).click();
  await page.getByRole('button', { name: '查看最新筛选' }).click();
  await expect(page).toHaveURL((url) => !url.searchParams.has('reportId'));
  await expect(page.getByRole('checkbox', { name: '对比 SPY' })).toBeChecked();
});

test('does not overlay demo and live data from a mixed report', async ({ page, request }) => {
  const data: Screener = await (await request.get('/api/v1/research/screener')).json();
  data.rows.find((row) => row.instrumentId === 'XNAS:QQQ')!.source = 'yfinance';
  await page.route('**/api/v1/research/screener*', (route) => route.fulfill({ json: data }));
  await page.goto(`/screener/compare?${new URLSearchParams({ compare: pair, reportId: data.reportId! })}`);
  await expect(page.getByText('样例与真实行情不能一起对比')).toBeVisible();
  await expect(page.getByRole('slider')).toHaveCount(0);
});

test('首页带入 120 日与所属报告，长区间校验整组归档，重试后可用全部共同收盘点', async ({ page }) => {
  await page.goto('/?period=weekly&instrument=XNAS%3AQQQ&chart=line&days=120');
  const panel = page.getByRole('region', { name: '行情走势' });
  await expect(panel.getByRole('slider')).toHaveAttribute('aria-valuemax', '120');
  const link = panel.getByRole('link', { name: '对比 QQQ 与 SPY' });
  const url = new URL((await link.getAttribute('href'))!, page.url());
  expect(url.searchParams.get('range')).toBe('120');
  expect(url.searchParams.get('reportId')).toBeTruthy();
  const requests: string[] = [];
  let mismatch = true;
  await page.route('**/api/v1/research/chart/**', async route => {
    const request = new URL(route.request().url());
    const id = decodeURIComponent(request.pathname.split('/').at(-1)!);
    requests.push(id);
    expect(request.searchParams.get('reportId')).toBe(url.searchParams.get('reportId'));
    if (!mismatch || id !== 'ARCX:SPY') return route.continue();
    const chart = await (await route.fetch()).json();
    // The final 100 rows still match. A duplicated date earlier in the series is enough to reject the entire extension.
    chart.bars[0].sessionDate = chart.bars[1].sessionDate;
    await route.fulfill({ json: chart });
  });
  await link.click();
  const range = page.getByRole('group', { name: '对比区间' });
  const slider = page.getByRole('slider', { name: '查看共同日期的涨跌幅' });
  await expect(range.getByRole('button', { name: '120 期' })).toHaveAttribute('aria-pressed', 'true');
  await expect(page.getByText(/未能核对完整日线，保留已加载的 99 期/)).toBeVisible();
  await expect(slider).toHaveAttribute('aria-valuemax', '99');
  mismatch = false;
  await page.getByRole('button', { name: '重试完整日线' }).click();
  await expect(slider).toHaveAttribute('aria-valuemax', '120');
  await range.getByRole('button', { name: '全部' }).click();
  await expect(slider).toHaveAttribute('aria-valuemax', '251');
  await expect(page.getByText(/共同日线不足/)).toHaveCount(0);
  await page.setViewportSize({ width: 320, height: 790 });
  await expect.poll(() => page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(320);
  await expect.poll(() => range.evaluate(el => el.scrollWidth <= el.clientWidth + 1)).toBe(true);
  await range.getByRole('button', { name: '5 期', exact: true }).click();
  await expect(slider).toHaveAttribute('aria-valuemax', '5');
  await range.getByRole('button', { name: '120 期' }).click();
  await expect(slider).toHaveAttribute('aria-valuemax', '120');
  expect(requests.sort()).toEqual(['ARCX:SPY', 'ARCX:SPY', 'XNAS:QQQ', 'XNAS:QQQ']);
  await page.goBack();
  await expect(panel.getByRole('slider')).toHaveAttribute('aria-valuemax', '120');
});

test('行情基准优先同币种大盘，SPY 与 BTC 的默认对比不随列表排序变化', async ({ page }) => {
  await page.route('**/api/v1/research/screener*', async route => {
    const data: Screener = await (await route.fetch()).json();
    data.rows.sort((a, b) => Number(b.symbol === 'MU') - Number(a.symbol === 'MU'));
    await route.fulfill({ json: data });
  });
  await page.setViewportSize({ width: 320, height: 740 });
  await page.goto('/?view=market&period=weekly&instrument=ARCX%3ASPY&chart=line');
  const panel = page.getByRole('region', { name: '行情走势' });
  const link = panel.locator('.trend-compare');
  const ticker = panel.getByRole('combobox', { name: '走势标的' });
  await expect(ticker).toHaveValue('ARCX:SPY');
  await expect(link).toHaveAccessibleName('对比 SPY 与 QQQ');
  await expect(panel.locator('.trend-caption')).toContainText(/截至 \d{4}-\d{2}-\d{2}/);
  await ticker.selectOption('CRYPTO:BTC-USD');
  await expect(link).toHaveAttribute('href', /compare=CRYPTO%3ABTC-USD%2CCRYPTO%3AETH-USD/);
  await ticker.selectOption('XNAS:MU');
  await expect(link).toHaveAccessibleName('对比 MU 与 SPY');
  await expect.poll(() => page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(320);
});
