import { readFile } from 'node:fs/promises';
import { expect, test } from '@playwright/test';
import type { Page } from '@playwright/test';
import type { JudgmentPage } from '../src/stocks/contract';

const base = '/api/v1/research/companies';
const board = '/stocks?view=judgment';
const apple = '/stocks/XNAS%3AAAPL?study=judgment';
const detail = base + '/XNAS%3AAAPL/judgment';
const panel = (page: Page) => page.getByRole('region', { name: '综合研究' });

async function fits(page: Page) {
  await page.evaluate(() => document.fonts.ready);
  expect(await page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth)).toBeLessThanOrEqual(1);
  const clipped = await page.locator('.md-filters, .cj, .cj-panel, .cj-summary, .cj-years, .cj-scenarios, .cj-outcome, .cj-line, .cj-toggle, .cj-track, .cj-table tbody tr > *')
    .evaluateAll(items => items.filter(el => el.clientWidth && el.scrollWidth - el.clientWidth > 1)
      .map(el => [el.className, el.scrollWidth - el.clientWidth, el.textContent?.slice(0, 42)]));
  expect(clipped).toEqual([]);
}

test('综合目录按多空筛选，样例标明口径，切换时段不随筛选改写全目录结果', async ({ page }) => {
  const paths: string[] = [];
  page.on('request', req => paths.push(req.method() + ' ' + new URL(req.url()).pathname));
  await page.goto('/stocks');
  expect(paths.some(path => path.endsWith('/judgments'))).toBe(false);
  await page.getByRole('button', { name: '综合判断', exact: true }).click();
  await expect(page).toHaveURL(board);
  const table = page.getByRole('table', { name: '综合判断与历史验证' });
  await expect(table.getByRole('rowheader')).toHaveCount(16);
  await expect(table.getByRole('link', { name: 'JPM · 综合看多' })).toBeVisible();
  await expect(table.getByRole('link', { name: 'ALAB · 综合看空' })).toBeVisible();
  expect(paths.filter(s => s.endsWith('/judgments'))).toHaveLength(1);
  expect(paths.some(s => /judgment$|\/overview$|\/prices$|\/sync$/.test(s))).toBe(false);
  const all = page.locator('.cj-global');
  await all.locator('summary').first().click();
  await expect(all).toContainText('同日始终看多');
  await expect(all).toContainText('变更采样起点');
  await all.getByRole('button', { name: '2022 年起' }).click();
  const summary = await all.locator('summary').first().innerText();
  const filter = page.getByRole('group', { name: '综合判断筛选' });
  await filter.getByRole('button', { name: /^看空/ }).click();
  await expect(page).toHaveURL(board + '&cohort=recent&call=bearish');
  await expect(table.getByRole('rowheader')).toHaveCount(1);
  expect(await all.locator('summary').first().innerText()).toEqual(summary);
  await table.getByRole('link', { name: 'ALAB · 查看综合依据' }).click();
  await expect(page).toHaveURL('/stocks/XNAS%3AALAB?study=judgment&cohort=recent');
  await expect(panel(page)).toContainText('ALAB 以往看空');
  await expect(panel(page)).toContainText('同方向样本不足');
  await expect(panel(page).getByRole('button', { name: /留存本次|更新个股|同步 SEC/ })).toHaveCount(0);
  await panel(page).getByText('判断规则与数据限制').click();
  await expect(panel(page)).toContainText('合成日线和报表');
  await page.getByRole('link', { name: '返回美股行情' }).click();
  await expect(page).toHaveURL(board + '&cohort=recent&call=bearish');
  await page.getByRole('button', { name: '列表', exact: true }).click();
  await expect(page).toHaveURL('/stocks');
});

test('先按日期和结论核对，再导出同一批未命中明细，切换验证周期不改变当前判断', async ({ page }) => {
  const data: JudgmentPage = await (await page.request.get(detail + '?horizon=20')).json();
  const samples = data.validation!.samples.filter(s => s.correct === false);
  expect(samples.length).toBeGreaterThan(0);
  await page.goto(apple);
  const root = panel(page);
  await root.getByText(/核对涨跌、技术趋势/).click();
  await expect(root).toContainText('实际下跌中判断正确');
  await root.getByLabel('判断结果').selectOption('wrong');
  const checks = root.getByRole('group', { name: '历史判断依据' });
  await expect(checks.getByLabel('判断日期').locator('option')).toHaveCount(samples.length);
  await expect(checks).toContainText('未命中');
  await checks.getByText('查看当日四项依据与原始申报').click();
  await checks.getByText(/核对财报与市盈率计算/).click();
  await expect(checks).toContainText(samples[0].call.financialDate!);
  await expect(checks).toContainText(samples[0].entryDate);
  await expect(checks).toContainText(samples[0].endDate);
  const pending = page.waitForEvent('download');
  await root.getByRole('button', { name: /导出 .* 段 CSV/ }).click();
  const download = await pending;
  expect(download.suggestedFilename()).toBe('AAPL-demo-20d-full-wrong.csv');
  const csv = (await readFile(await download.path(), 'utf8')).trim().split('\r\n');
  expect(csv.slice(1).map(s => s.split(',')[0])).toEqual(samples.map(s => s.call.sessionDate));
  expect(csv.slice(1).every(s => s.endsWith(',否'))).toBe(true);
  expect(csv.join()).not.toContain('http');
  await checks.getByRole('button', { name: '较早一段' }).click();
  await expect(checks).toContainText(samples[1].endDate);
  await root.getByRole('button', { name: '2022 年前' }).click();
  await expect(root).toContainText('此筛选下暂无样本');
  await expect(root.getByRole('button', { name: /导出/ })).toBeDisabled();
  for (const h of [5, 60]) {
    const response = page.waitForResponse(r => r.url().includes('/judgment?horizon=' + h + '&brief=false'));
    await root.getByRole('button', { name: h + ' 日', exact: true }).click();
    const other: JudgmentPage = await (await response).json();
    expect(other.row.current).toEqual(data.row.current);
    await expect(root).toContainText('第 ' + h + ' 个交易日收盘');
    await expect(root.getByLabel('判断结果')).toBeVisible();
  }
});

test('拒绝错标的、未来披露和错误模式的数据，重试可恢复并且不干扰主图', async ({ page }) => {
  let attempt = 0;
  await page.route('**/companies/XNAS%3AAAPL/judgment?*', async route => {
    const response = await route.fetch();
    const json: JudgmentPage = await response.json();
    if (attempt === 0) json.row.instrumentId = 'XNAS:NVDA';
    if (attempt === 1) json.validation!.samples[0].call.financialDate = '2099-06-01';
    if (attempt === 2) json.demo = false;
    attempt++;
    await route.fulfill({ response, json });
  });
  await page.goto(apple);
  for (let i = 0; i < 3; i++) {
    const error = page.locator('.cj').getByRole('alert');
    await expect(error).toContainText('暂时无法核对综合判断');
    await expect(panel(page)).toHaveCount(0);
    await error.getByRole('button', { name: '重新读取' }).click();
    await expect.poll(() => attempt).toBe(i + 2);
  }
  await expect(panel(page)).toContainText('历史方向检验');
});

test('从窄屏到宽屏，表格、证据和逐段检查均可读', async ({ page }) => {
  await page.goto(board);
  await page.locator('.cj-global > summary').click();
  await page.getByText(/逐年核对 ·/).click();
  await expect(page.getByRole('table', { name: '每年综合判断与始终看多' })).toContainText('2026');
  await page.getByText(/经营与估值同向时/).click();
  await expect(page.getByRole('table', { name: '经营估值确认前后的价格方向命中' })).toContainText('未确认');
  await page.locator('.cj-breakdown summary').click();
  for (const width of [320, 375, 720, 960, 1140, 1440]) {
    await page.setViewportSize({ width, height: 850 });
    await fits(page);
    if (width < 720) await expect(page.getByRole('link', { name: 'ALAB · 综合看空' }).getByText('447.82')).toBeVisible();
  }
  await page.getByRole('link', { name: 'JPM · 综合看多' }).click();
  await panel(page).getByText(/经营与估值同向时/).click();
  await panel(page).getByText(/核对涨跌、技术趋势/).click();
  await panel(page).getByText(/查看当日四项依据/).click();
  await panel(page).getByText(/收盘价或每股盈利变动/).click();
  await page.getByRole('button', { name: '切换至浅色模式' }).click();
  await expect(page.locator('html')).toHaveCSS('color-scheme', 'light');
  for (const summary of await panel(page).locator('.cj-filing summary').all()) await summary.click();
  for (const width of [320, 375, 720, 960, 1140, 1440]) {
    await page.setViewportSize({ width, height: 850 });
    await fits(page);
  }
});


test('历史逐项匹配按四项标签筛选，可复用链接，中性窗口不计命中', async ({ page }) => {
  const data: JudgmentPage = await (await page.request.get(detail)).json();
  const current = data.row.current!;
  const matches = data.validation!.samples.filter(s => s.call.trend === current.trend &&
    s.call.operations === current.operations && s.call.valuation === current.valuation && s.call.strength === current.strength);
  expect(matches.length).toBeGreaterThan(0);
  expect(matches.every(m => m.correct === null)).toBe(true);
  await page.goto(apple);
  const root = panel(page);
  await expect(root.locator('.cj-match')).toContainText('中性不计命中');
  await root.getByRole('button', { name: '只看匹配窗口' }).click();
  await expect(page).toHaveURL(apple + '&outcome=matched');
  await page.reload();
  await expect(root.getByLabel('判断结果')).toHaveValue('matched');
  expect(await root.getByLabel('判断日期').locator('option').allTextContents()).toEqual(matches.map(m => m.call.sessionDate));
  await expect(root.getByRole('button', { name: '导出 ' + matches.length + ' 段 CSV' })).toBeEnabled();
  await root.getByRole('button', { name: '2022 年前' }).click();
  await expect(root).toContainText('没有与本次四项方向完全相同');
  await expect(root.getByRole('button', { name: /导出/ })).toBeDisabled();
  await root.getByRole('button', { name: '全期' }).click();
  await root.getByRole('button', { name: '恢复全部判断' }).click();
  await expect(page).toHaveURL(apple);
});

test('目录与个股共享周期和时段，敏感性试算不会改变留档、当前方向或历史命中', async ({ page }) => {
  const writes: string[] = [];
  page.on('request', r => { if (r.method() !== 'GET') writes.push(r.url()); });
  await page.goto(board);
  await page.getByRole('group', { name: '目录检验周期' }).getByRole('button', { name: '5 日', exact: true }).click();
  await expect(page).toHaveURL(board + '&horizon=5');
  await page.locator('.cj-global > summary').click();
  await page.getByRole('group', { name: '目录验证时段' }).getByRole('button', { name: '2022 年起' }).click();
  await expect(page.getByRole('columnheader', { name: /5 日命中.*2022 年起/ })).toBeVisible();
  await page.getByRole('link', { name: 'JPM · 综合看多' }).click();
  await expect(page).toHaveURL('/stocks/XNYS%3AJPM?study=judgment&horizon=5&cohort=recent');
  const root = panel(page);
  await expect(root.getByRole('button', { name: '5 日', exact: true })).toHaveAttribute('aria-pressed', 'true');
  await expect(root.getByRole('button', { name: '2022 年起' })).toHaveAttribute('aria-pressed', 'true');
  const initial = await page.locator('.cj-toggle').innerText();
  const record = await root.locator('.cj-summary').innerText();
  await root.getByText(/收盘价或每股盈利变动/).click();
  const matrix = root.getByRole('table', { name: '假设价格和盈利下的综合判断' });
  await expect(matrix.getByRole('button')).toHaveCount(25);
  const center = matrix.getByRole('button', { name: '收盘 当前，EPS 当前，看多' });
  await expect(center).toHaveAttribute('aria-pressed', 'true');
  await matrix.getByRole('button').first().click();
  await expect(center).toHaveAttribute('aria-pressed', 'false');
  await expect(root.locator('.cj-scenarios [aria-live]')).toContainText('假设情景');
  expect(await page.locator('.cj-toggle').innerText()).toEqual(initial);
  expect(await root.locator('.cj-summary').innerText()).toEqual(record);
  expect(writes.filter(s => s.includes('/judgment'))).toEqual([]);
  await root.getByLabel('判断结果').selectOption('wrong');
  await expect(page).toHaveURL(/cohort=recent&outcome=wrong/);
  await page.reload();
  await expect(panel(page).getByLabel('判断结果')).toHaveValue('wrong');
  await page.getByRole('link', { name: '返回美股行情' }).click();
  await expect(page).toHaveURL(board + '&horizon=5&cohort=recent');
});

test('正式模式只在用户操作后依次补行情，限额后停止，重读缓存并排除已同步的公司', async ({ page }) => {
  const data = await (await page.request.get('/api/v1/instruments/board?assetClass=equity')).json();
  const book = await (await page.request.get(base + '/judgments')).json();
  data.dataMode = 'live';
  data.watched = [];
  data.rows = data.rows.filter((r: { symbol: string }) => ['AAPL', 'MSFT', 'NVDA'].includes(r.symbol));
  book.demo = false;
  book.canUpdatePrices = true;
  book.secSyncIds = ['XNAS:AAPL', 'XNAS:MSFT'];
  for (const r of book.rows) {
    r.current = null;
    r.residualVol63Pct = null;
    r.financials = null;
    r.accuracy = null;
    r.recent = null;
    r.syncedAt = r.instrumentId === 'XNAS:MSFT' ? book.checkedAt : null;
  }
  book.accuracy = book.recent = null;
  const calls: string[] = [];
  let reads = 0;
  await page.route('**/instruments/board?*', r => r.fulfill({ json: data }));
  await page.route('**/companies/judgments', r => {
    reads++;
    return r.fulfill({ json: book });
  });
  await page.route('**/companies/*/judgment/prices', route => {
    const req = route.request();
    expect(req.method()).toBe('POST');
    expect(req.headers()['x-richman-action']).toBe('research');
    const id = decodeURIComponent(new URL(req.url()).pathname).split('/').at(-3)!;
    calls.push(id);
    return calls.length === 2
      ? route.fulfill({ status: 429, json: { detail: 'equity_history_quota' } })
      : route.fulfill({ json: { [id]: true, 'ARCX:SPY': true } });
  });
  await page.goto(board);
  const update = page.getByRole('button', { name: '补齐本页长日线 · 3 家及 SPY' });
  await expect(update).toBeVisible();
  await expect(page.getByRole('button', { name: '同步本页 SEC 财报 · 1 家' })).toHaveAttribute('title', 'AAPL');
  expect(calls).toEqual([]);
  await update.click();
  await expect(page.getByText(/MSFT · 公开资料额度不足/)).toBeVisible();
  await expect(page.getByText(/成功 1 \/ 3 家/)).toBeVisible();
  expect(calls).toEqual(['XNAS:AAPL', 'XNAS:MSFT']);
  await expect.poll(() => reads).toBe(2);
});

test('风险读数不得脱离当日个股与 SPY，空值不产生方向或数值', async ({ page }) => {
  const book = await (await page.request.get(base + '/judgments')).json();
  const sample = book.rows.find((r: JudgmentPage['row']) => r.residualVol63Pct != null);
  expect(sample).toBeTruthy();
  sample.current = null;
  sample.financials = null;
  await page.route('**/companies/judgments', r => r.fulfill({ json: book }));
  await page.goto(board);
  await expect(page.getByText('无法核对综合判断')).toBeVisible();
  for (const row of book.rows) row.residualVol63Pct = null;
  await page.getByRole('button', { name: '重新读取', exact: true }).click();
  const table = page.getByRole('table', { name: '综合判断与历史验证' });
  await expect(table).toBeVisible();
  await expect(table).not.toContainText('特有波动');
  await expect(table).toContainText('待数据');
});

test('开盘前只提交当前版本与周期，服务端拒绝过期版本就重读，不覆盖旧判断', async ({ page }) => {
  const endpoint = base + '/XNYS%3AJPM/judgment';
  const data: JudgmentPage = await (await page.request.get(endpoint)).json();
  data.demo = false;
  data.forward = { state: 'open', deadline: '2026-12-01T14:30:00Z', entries: [] };
  const payloads: unknown[] = [];
  await page.route('**/instruments/XNYS%3AJPM/overview', async route => {
    const json = await (await route.fetch()).json();
    json.marketMeta.source = 'yfinance';
    await route.fulfill({ json });
  });
  await page.route('**/companies/XNYS%3AJPM/judgment?*', r => r.fulfill({ json: data }));
  await page.route('**/companies/XNYS%3AJPM/judgment/forward', route => {
    const req = route.request();
    payloads.push(req.postDataJSON());
    expect(req.headers()['x-richman-action']).toBe('research');
    if (payloads.length === 1) {
      data.row.version = 'a'.repeat(64);
      return route.fulfill({ status: 409, json: { detail: 'equity_study_changed' } });
    }
    return route.fulfill({ status: 201, json: {
      state: 'recorded', deadline: '2026-12-01T14:30:00Z',
      entries: [{
        status: 'waiting', entryDate: '2026-12-01', endDate: '2026-12-29',
        correct: null, returnPct: null, spyReturnPct: null, entryOpen: null, endClose: null,
        saved: { instrumentId: data.row.instrumentId, version: data.row.version, recordedAt: '2026-11-30T21:30:00Z',
          rule: data.rule, call: data.row.current, financials: data.row.financials, spyClose: 300 },
      }],
    } });
  });
  const before = data.row.version;
  await page.goto('/stocks/XNYS%3AJPM?study=judgment');
  const area = page.getByRole('region', { name: '开盘前留档' });
  const record = area.getByRole('button', { name: '留存本次综合判断' });
  await record.click();
  await expect(area).toContainText('行情或财报版本已变化');
  await area.getByRole('button', { name: '重新读取' }).click();
  await record.click();
  await expect(area).toContainText('该收盘日已留档');
  await expect(record).toHaveCount(0);
  expect(payloads).toEqual([{ version: before, horizon: 20 }, { version: data.row.version, horizon: 20 }]);
  await area.getByText(/已留存 1 次/).click();
  await expect(area).toContainText('尚未到期');
});

test('复核个股看空错因，逐笔核对次日跳空、买卖与借券费用，保留原命中数', async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 844 });
  const path = '/stocks/XNAS%3AALAB?study=judgment';
  const data: JudgmentPage = await (await page.request.get(base + '/XNAS%3AALAB/judgment?horizon=20')).json();
  const misses = data.validation!.samples.filter(s => s.call.direction === 'bearish' && s.returnPct >= 0);
  expect(misses.length).toBeGreaterThan(0);
  await page.goto(path);
  const root = panel(page);
  const original = await root.locator('.cj-summary').innerText();
  await root.locator('.cj-shorts summary').click();
  const missed = root.getByRole('button', { name: /看空后未跌/ });
  await expect(missed).toContainText(misses.length + ' 段');
  await missed.click();
  await expect(page).toHaveURL(path + '&outcome=bearMiss');
  await expect(root.getByLabel('判断日期').locator('option')).toHaveCount(misses.length);
  await expect(root.locator('.cj-gap')).toContainText('未计股息');
  await expect(root.locator('.cj-gap')).toContainText('次日开盘相对判断收盘');
  await expect(root.locator('.cj-gap')).toContainText('看空后未跌');
  const [download] = await Promise.all([page.waitForEvent('download'), root.getByRole('button', { name: /导出/ }).click()]);
  const lines = (await readFile(await download.path(), 'utf8')).trim().split(/\r?\n/);
  expect(lines[0]).toContain('下跌未抵标准费用');
  expect(lines.length).toBe(misses.length + 1);
  await fits(page);
  await missed.click();
  await expect(root.getByLabel('判断结果')).toHaveValue('bearish');
  expect(await root.locator('.cj-summary').innerText()).toEqual(original);
});
