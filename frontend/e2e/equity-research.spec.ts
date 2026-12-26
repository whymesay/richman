import { expect, test } from '@playwright/test';
import type { Page } from '@playwright/test';
import type { Overview } from '../src/stocks/contract';
import type { Company } from '../src/research/company/contract';
import type { EquityOpinion } from '../src/research/contract';

const apple = '/stocks/XNAS%3AAAPL';
// The existing company walkthrough persists its own AAPL valuation in this shared test archive.
const valuation = '/companies?instrument=XNAS%3AGOOGL&tab=valuation';
const notes = '/api/v1/research/equity-opinions';

async function fits(page: Page, width: number) {
  await page.setViewportSize({ width, height: 820 });
  await page.evaluate(() => document.fonts.ready);
  const cuts = await page.locator('html, .va-lab, .va-grid, .va-grid button, .va-grid th, .va-draft, .eq-record, .eq-filing-window, .eq-median-grid, .eq-window-list, .eq-starts, .rb-controls, .op-rolling, .co-trail, .ct-plot, .ct-bars, .co-comparison, .co-comparison td')
    .evaluateAll(nodes => nodes.filter(el => el.clientWidth > 0 && el.scrollWidth - el.clientWidth > 1)
      .map(el => [el.className, el.textContent?.slice(0, 32), el.scrollWidth, el.clientWidth]));
  expect(cuts, String(width)).toEqual([]);
}

test('跨期分歧筛选维持单次读取，价格核对、排序与详情切换至滚动口径', async ({ page }) => {
  const reads: string[] = [];
  page.on('request', req => { if (req.url().endsWith('/quality')) reads.push(req.url()); });
  await page.goto('/stocks?view=research');
  const table = page.getByRole('table', { name: '多空与经营对照' });
  await page.getByRole('button', { name: /^单季与近一年相反/ }).click();
  await expect(table.getByRole('rowheader')).toHaveCount(1);
  await expect(table).toContainText('经营分化');
  await expect(table).toContainText('收入单季降、近一年增');
  const focus = page.getByRole('combobox', { name: '经营周期' });
  await focus.selectOption('ttm');
  await expect(table).toContainText('经营改善');
  await expect(table).toContainText('价格与经营相反');
  await expect(table).toContainText('+8.03%');
  await page.getByRole('combobox', { name: '研究排序' }).selectOption('growth');
  await expect(page).toHaveURL(/co=period&basis=ttm&rank=growth/);
  expect(reads).toHaveLength(1);
  await fits(page, 320);
  await expect(page.getByRole('combobox', { name: '核对事项筛选' })).toHaveValue('period');
  const link = table.getByRole('link', { name: /AAPL · 经营改善/ });
  await link.click();
  await expect(page).toHaveURL(apple + '?study=quality&basis=ttm');
  const ttm = page.getByRole('group', { name: '近 12 个月经营对照' });
  await expect(ttm).toContainText('同一截止日的全年报表');
  await ttm.getByText('核对近 12 个月的计算和来源').click();
  await expect(ttm.getByRole('table')).toHaveCount(2);
  await expect(ttm.getByRole('table').first()).toContainText('403,000');
  for (const width of [320, 390, 768, 1280]) await fits(page, width);
  await page.getByRole('link', { name: '返回美股行情' }).click();
  await expect(focus).toHaveValue('ttm');
  await page.getByRole('button', { name: /^单季与近一年相反/ }).click();
  await page.getByRole('button', { name: /^利润与现金流相反/ }).click();
  await table.getByRole('link', { name: /^GOOGL ·/ }).filter({ hasText: '经营' }).click();
  await expect(ttm).toContainText('连续四个单季相加');
  await ttm.getByText('核对近 12 个月的计算和来源').click();
  await expect(ttm.getByRole('table').first().locator('tbody tr')).toHaveCount(4);
});

test('估值反推的期末盈利、折现值与保存后的三档草稿一致，价格和假设改动不发送请求', async ({ page }) => {
  await page.goto(valuation);
  const lab = page.getByRole('region', { name: '估值反推' });
  await expect(lab.getByLabel('参考价（美元）')).toHaveValue('193.98');
  await expect(lab).toContainText('样例收盘 2026-11-30');
  await expect(lab).toContainText('年度稀释 EPS · 期末 2025-12-31');
  const writes: string[] = [];
  page.on('request', req => { if (req.method() !== 'GET') writes.push(req.url()); });
  const matrix = lab.getByRole('table');
  for (const width of [320, 360, 390, 768, 1024, 1400]) await fits(page, width);
  await lab.getByLabel('期末市盈率（倍）').fill('93.4934210526');
  for (const width of [320, 375, 510]) await fits(page, width);
  await matrix.getByRole('button').first().click();
  await lab.getByRole('button', { name: '恢复初始假设' }).click();
  await expect(matrix.getByRole('button', { pressed: true })).toHaveAccessibleName(/^年增速 5%，市盈率 18 倍/);
  await lab.getByLabel('基期 EPS').fill('0');
  await expect(matrix).toHaveCount(0);
  await expect(lab.getByRole('status')).toContainText('亏损时不适用');
  await lab.getByLabel('基期 EPS').fill('5');
  await lab.getByLabel('参考价（美元）').fill('100');
  await lab.getByLabel('期末市盈率（倍）').fill('20');
  await lab.getByLabel('EPS 年增速').fill('10');
  await expect(lab.locator('.va-summary strong')).toHaveText('+10%');
  await expect(matrix.getByRole('button', { pressed: true })).toContainText('0%');
  await matrix.getByRole('button', { name: /^年增速 10%，市盈率 22 倍/ }).click();
  await expect(lab).toContainText('每股折现值$110');
  await expect(lab).toContainText('较参考价+10%');
  await lab.getByText(/拆解期末股价变化/).click();
  await expect(lab.getByRole('group').filter({ hasText: /拆解期末股价变化/ })).toContainText('盈利变化贡献 +$33.1');
  await expect(lab).toContainText('倍数变化贡献 +$13.31');
  await lab.getByRole('button', { name: '按倍数不变试算' }).click();
  await expect(lab.getByLabel('期末市盈率（倍）')).toHaveValue('20');
  await expect(matrix.getByRole('button', { pressed: true })).toHaveAccessibleName(/^年增速 10%，市盈率 20 倍/);
  await expect(lab).toContainText('股价年化变化+10%');
  await matrix.getByRole('button', { name: /^年增速 10%，市盈率 22 倍/ }).click();
  await lab.getByRole('button', { name: '生成三档估值草稿' }).click();
  const dialog = page.getByRole('dialog');
  await expect(dialog.getByLabel('基准期末市盈率')).toHaveValue('22');
  await expect(dialog.getByLabel('乐观年增速')).toHaveValue('15');
  await expect(dialog.getByLabel('保守期末市盈率')).toHaveValue('19.8');
  await expect(dialog.getByRole('row', { name: /基准/ })).toContainText('+10%');
  expect(writes).toEqual([]);
  await dialog.getByLabel('方案名称').fill('核对隐含增速与敏感性');
  await dialog.getByRole('button', { name: '保存估值情景' }).click();
  await expect(dialog).not.toBeVisible();
  await page.reload();
  await expect(page.getByText('核对隐含增速与敏感性')).toBeVisible();
  await expect(page.getByRole('row', { name: /基准/ })).toContainText('+10%');
  await lab.getByLabel('参考价（美元）').fill('90');
  await page.getByLabel('切换公司').selectOption('XNAS:MSFT');
  await expect(page).toHaveURL(/MSFT/);
  await expect(lab.getByLabel('参考价（美元）')).not.toHaveValue('90');
});

test('估值缺少可比盈利时留空，不从过期研究或跨模式行情代入', async ({ page }) => {
  await page.route('**/api/v1/research/companies?*', async route => {
    const response = await route.fetch();
    const data: Company = await response.json();
    for (const row of data.filings) if (row.period === 'annual') row.eps = -1;
    data.valuationInputs = { price: { value: 500, date: '2026-11-30', source: 'yahoo', url: null }, trailingEps: null };
    return route.fulfill({ json: data });
  });
  await page.goto(valuation);
  const lab = page.getByRole('region', { name: '估值反推' });
  await expect(lab.getByLabel('参考价（美元）')).toHaveValue('');
  await expect(lab.getByLabel('基期 EPS')).toHaveValue('');
  await expect(lab.getByRole('table')).toHaveCount(0);
});

test('提交时行情变化保留草稿，新版本只提交快照编号，列表隐藏行情和备注', async ({ page }) => {
  const stock = '/stocks/XNAS%3AMRVL?study=opinion';
  const path = notes + '/XNAS%3AMRVL';
  let refused = false;
  await page.route('**' + path, async route => {
    if (refused) return route.continue();
    refused = true;
    return route.fulfill({ status: 409, json: { detail: 'opinion_snapshot_changed' } });
  });
  await page.goto(stock);
  const label = page.getByRole('checkbox', { name: /^附上/ });
  const reason = page.getByRole('textbox', { name: /理由与失效条件/ });
  const save = page.getByRole('button', { name: '保存观点' });
  await expect(label).toBeChecked();
  await page.getByRole('group', { name: '选择个人方向' }).getByRole('button', { name: '看多' }).click();
  await reason.fill('股价与经营暂时背离');
  await save.click();
  await expect(page.getByRole('alert')).toContainText('行情快照已变化');
  await page.getByRole('button', { name: '更新行情并保留草稿' }).click();
  await expect(reason).toHaveValue('股价与经营暂时背离');
  const pending = page.waitForResponse(r => r.url().endsWith(path) && r.status() === 200);
  await save.click();
  const result = await pending;
  const entry: EquityOpinion = await result.json();
  expect(result.request().postDataJSON().snapshotId).toBe(entry.anchor?.snapshotId);
  expect(result.request().postDataJSON()).not.toHaveProperty('anchor');
  await expect(page.getByText('等待下一交易日收盘。')).toBeVisible();
  await page.reload();
  await expect(page.locator('.eq-record')).toContainText('当时趋势看空');
  const reference = page.locator('.eq-record').getByRole('button', { name: /收盘/ });
  await reference.click();
  await page.getByRole('button', { name: '返回多空研究' }).click();
  await expect(reference).toBeFocused();
  const listing = await (await page.request.get(notes)).json();
  expect(listing.entries.find((item: EquityOpinion) => item.instrumentId === entry.instrumentId))
    .toMatchObject({ direction: 'bullish', anchor: null, note: null });
  await page.getByRole('button', { name: '清除标记' }).click();
  await expect(page.getByText(/已清除标记，历史版本已保留/)).toBeVisible();
});

test('同源历史标记展示变化，基准收盘价修订则停止复盘', async ({ page }) => {
  const view: Overview = await (await page.request.get('/api/v1/instruments/XNAS%3AAAPL/overview')).json();
  const first = view.bars.at(-22)!;
  let corrected = false;
  await page.route('**/api/v1/research/equity-opinions?instrument=*', async route => {
    const signal = { ...view.outlook!.signal!, close: first.close + (corrected ? 1 : 0),
      sessionDate: first.sessionDate, nextSession: view.bars.at(-21)!.sessionDate };
    const entry: EquityOpinion = {
      direction: 'bearish', instrumentId: view.instrument.id, recordedAt: '2026-11-12T03:02:10Z', note: null, demo: true, revision: 2,
      anchor: { snapshotId: 'e'.repeat(64), source: 'demo', currency: 'USD', signal },
    };
    return route.fulfill({ json: { entries: [entry], readOnly: true, demo: true } });
  });
  await page.goto(apple + '?study=opinion');
  const record = page.locator('.eq-record');
  await expect(record).toContainText('21 个交易日');
  await expect(record).toContainText('第 20 日');
  await expect(record).toContainText('同期 SPY');
  await expect(record).toContainText('最大回撤');
  await fits(page, 320);
  corrected = true;
  await page.reload();
  await expect(record).toContainText('参考日收盘价已修订');
  await expect(record).not.toContainText('最大回撤');
});

test('报表后比较严格从下一收盘起算，核对日线后可返回，基准中途缺失保留个股', async ({ page }) => {
  const requests: string[] = [];
  page.on('request', r => { if (/\/instruments\/[^/]+\/(overview|daily)/.test(r.url())) requests.push(r.url()); });
  const path = apple + '?study=quality&basis=ttm';
  await page.goto(path);
  const section = page.getByRole('region', { name: '报表日期后的股价表现' });
  await expect(section).toContainText('最晚披露日 2026-11-03');
  await expect(section).toContainText('17 个交易日涨跌−3.91%');
  await expect(section).toContainText('同期 SPY +2.76%');
  await expect(section).toContainText('−6.68 个百分点');
  await expect(section).toContainText('20 日趋势包含基准收盘前的行情');
  await section.getByText('核对时间和价格').click();
  await expect(section).toContainText('129.90 → 124.82 美元');
  for (const width of [320, 390, 768, 1280]) await fits(page, width);
  const candle = section.getByRole('button', { name: /^2026-11-04 收盘/ });
  await candle.click();
  await expect(page.locator('#stock-reading-title')).toHaveText('2026-11-04 日 K');
  await page.getByRole('button', { name: '返回多空研究' }).click();
  await expect(candle).toBeFocused();
  expect(requests).toHaveLength(1);
  await page.route('**/api/v1/instruments/*/overview', async route => {
    const json: Overview = await (await route.fetch()).json();
    delete json.outlook!.relative!.closeByDate['2026-11-16'];
    return route.fulfill({ json });
  });
  await page.reload();
  await expect(section).toContainText('同期 SPY 日线不全');
  await expect(section).toContainText('17 个交易日涨跌−3.91%');
  await expect(section).not.toContainText('−6.68 个百分点');
});

test('历史检验平移起点揭示反向结果，逐段回到当日日 K，切换期限保持主样本独立', async ({ page }) => {
  const requests: string[] = [];
  page.on('request', req => { if (req.url().endsWith('/overview')) requests.push(req.url()); });
  await page.goto(apple + '?study=review');
  const study = page.getByRole('region', { name: '多空研究' });
  await expect(study).toContainText('看空样本7 段');
  const disclosure = study.locator('summary').filter({ hasText: '换个取样起点' });
  await expect(disclosure).toContainText('看空组中位数 −0.27% 至 +1.20%');
  await expect(disclosure).toContainText('正负都有');
  await disclosure.click();
  const offsets = study.getByRole('group', { name: '按取样起点查看股价涨跌中位数' }).getByRole('button');
  await expect(offsets).toHaveCount(5);
  await expect(offsets.first()).toContainText('原起点 · 7段');
  await expect(offsets.nth(3)).toContainText('+3日 · 8段');
  await offsets.nth(3).click();
  await expect(study).toContainText('2026-02-13 开始检查');
  await expect(study).toContainText('看空样本 8 段 · 中位数 +1.20%');
  await expect(study).toContainText('同起点不筛方向 +0.37%');
  const links = study.getByRole('group', { name: '所选起点的信号日和区间涨跌' }).getByRole('button');
  await expect(links).toHaveCount(8);
  const first = links.first();
  await first.click();
  await expect(page.locator('#stock-reading-title')).toHaveText('2026-02-23 日 K');
  await expect(page.locator('.stock-reading-trend')).toContainText('看空');
  await page.getByRole('button', { name: '返回多空研究' }).click();
  await expect(first).toBeFocused();
  await expect(study.getByRole('group', { name: /样本涨跌/ }).getByRole('button')).toHaveCount(7);
  await study.getByRole('button', { name: '20 个交易日' }).click();
  await disclosure.click();
  await expect(offsets).toHaveCount(20);
  await expect(study.getByRole('button', { name: /^历史检验/ })).toContainText('20 日 · 看空样本 2 段');
  await expect(offsets.first()).toHaveAttribute('aria-pressed', 'true');
  for (const width of [320, 375, 620, 992, 1440]) await fits(page, width);
  await study.getByRole('group', { name: '历史方向' }).getByRole('button', { name: '全部' }).click();
  await disclosure.click();
  await expect(study).toContainText('全部样本 10 段');
  await expect(study.getByRole('button', { name: /^历史检验/ })).toContainText('20 日 · 全部样本 10 段');
  await expect(study).not.toContainText('同起点不筛方向');
  await expect(study.getByRole('group', { name: /样本涨跌/ })).toHaveCount(1);
  await expect(study.getByRole('group', { name: /样本涨跌/ }).getByRole('button')).toHaveCount(10);
  expect(requests).toHaveLength(1);
});

test('真实模式只同步本页已配置且缺数据的公司，遇到额度限制停止并重新读取', async ({ page }) => {
  const board = await (await page.request.get('/api/v1/instruments/board?assetClass=equity')).json();
  const screen = await (await page.request.get('/api/v1/research/companies/quality')).json();
  board.dataMode = 'live';
  board.rows = board.rows.filter((r: { symbol: string }) => ['AAPL', 'MSFT', 'NVDA', 'AMZN', 'GOOGL'].includes(r.symbol));
  board.rows.forEach((r: { source: string }) => { r.source = 'alpaca'; });
  screen.demo = false;
  screen.secSyncIds = ['XNAS:AAPL', 'XNAS:NVDA', 'XNAS:MSFT', 'XNAS:AMZN'];
  for (const row of screen.rows) {
    row.demo = false;
    row.source = 'sec';
    if (row.instrumentId !== 'XNAS:AAPL') Object.assign(row, {
      status: 'missing', trend: null, end: null, period: null, source: null, bridge: null, rolling: null,
    });
  }
  let reads = 0;
  const calls: string[] = [];
  await page.route('**/api/v1/instruments/board?*', route => route.fulfill({ json: board }));
  await page.route('**/api/v1/research/companies/quality', route => {
    reads++;
    return route.fulfill({ json: screen });
  });
  let release!: () => void;
  const pending = new Promise<void>(resolve => { release = resolve; });
  await page.route('**/api/v1/research/companies/*/sync', async route => {
    const path = decodeURIComponent(new URL(route.request().url()).pathname);
    const id = path.split('/').at(-2)!;
    calls.push(id);
    expect(route.request().method()).toBe('POST');
    expect(route.request().headers()['x-richman-action']).toBe('research');
    if (calls.length === 2) return route.fulfill({ status: 429, json: { detail: 'company_sec_quota' } });
    if (calls.length === 3) {
      await pending;
      return route.fulfill({ json: { added: 2 } });
    }
    const row = screen.rows.find((item: { instrumentId: string }) => item.instrumentId === id);
    Object.assign(row, screen.rows.find((item: { instrumentId: string }) => item.instrumentId === 'XNAS:AAPL'), { instrumentId: id });
    return route.fulfill({ json: { added: 7 } });
  });
  await page.goto('/stocks?view=research&rank=symbol');
  const submit = page.getByRole('button', { name: '补齐本页 SEC 财报 · 3 家' });
  await expect(submit).toBeVisible();
  expect(calls).toEqual([]);
  await submit.click();
  await expect(page.getByText(/公开资料额度不足/)).toBeVisible();
  await expect(page.getByText(/成功 1 \/ 3 家/)).toBeVisible();
  await expect(page.getByRole('button', { name: '补齐本页 SEC 财报 · 2 家' })).toBeVisible();
  expect(calls).toEqual(['XNAS:AMZN', 'XNAS:MSFT']);
  expect(reads).toBe(2);
  await fits(page, 375);
  try {
    await page.getByRole('button', { name: '补齐本页 SEC 财报 · 2 家' }).click();
    await expect.poll(() => calls.length).toBe(3);
    await page.getByRole('combobox', { name: '经营周期' }).selectOption('ttm');
    await expect(page.getByText(/上一组公司 · 已停止/)).toBeVisible();
    await expect.poll(() => reads).toBe(3);
  } finally {
    release();
  }
  await expect(page.getByRole('button', { name: '补齐本页 SEC 财报 · 2 家' })).toBeVisible();
  expect(calls).toEqual(['XNAS:AMZN', 'XNAS:MSFT', 'XNAS:MSFT']);
});

test('历期经营对照按需加载，选期保留来源与日期，披露详情关闭时不渲染历史版本', async ({ page }) => {
  let reads = 0;
  page.on('request', req => { if (req.url().includes('/quality/history')) reads++; });
  await page.goto('/companies?instrument=XNAS%3AGOOGL&tab=financials');
  const versions = page.locator('.co-refs').filter({ hasText: '披露与修订' });
  const older = page.getByRole('button', { name: /显示更早期末/ });
  await expect(older).toBeVisible();
  const table = page.getByRole('region', { name: '各期财报指标' });
  await expect(table.getByRole('columnheader')).toHaveCount(13);
  await older.click();
  expect(await table.getByRole('columnheader').count()).toBeGreaterThan(13);
  await expect(versions.locator('section')).toHaveCount(0);
  await versions.locator('summary').click();
  await expect(versions.locator('section')).toHaveCount(10);
  await versions.getByRole('button', { name: /继续查看披露/ }).click();
  await expect(versions.locator('section')).toHaveCount(20);
  await versions.locator('summary').click();
  await expect(versions.locator('section')).toHaveCount(0);
  expect(reads).toBe(0);
  await page.getByLabel('报表来源').selectOption('demo');
  await page.getByRole('button', { name: '近 12 个月', exact: true }).click();
  const trail = page.getByRole('group', { name: '各期滚动同比变化' });
  await expect(trail.getByRole('button')).toHaveCount(8);
  await expect(page.locator('.ct-summary')).toContainText('均可比 8 期，变化方向相反 2 期');
  await expect(trail.getByRole('button', { pressed: true })).toHaveAccessibleName(/2026-09-30.*-2,715/);
  await trail.getByRole('button', { name: /^2025-12-31/ }).click();
  await expect(page).toHaveURL(/source=demo&period=ttm&end=2025-12-31/);
  await page.getByRole('button', { name: '利润率与现金流率' }).click();
  await expect(trail.getByRole('button', { pressed: true })).toHaveAccessibleName(/^2025-12-31.*利润率.*现金流率/);
  const comparison = page.getByRole('group', { name: '近 12 个月经营对照' });
  await comparison.getByText('核对近 12 个月的计算和来源').click();
  await expect(comparison.getByRole('table').first()).toContainText('2025-12-31');
  for (const width of [320, 390, 820, 1340]) await fits(page, width);
  expect(reads).toBe(1);
  await page.reload();
  await expect(trail.getByRole('button', { pressed: true })).toHaveAccessibleName(/^2025-12-31/);
  await page.getByRole('button', { name: '全年', exact: true }).click();
  await expect(trail).toHaveCount(0);
  await expect(page).not.toHaveURL(/end=/);
  expect(reads).toBe(2);
});

test('刷新失败保留上次财务数据，但暂停跨源比较，重试后才恢复', async ({ page }) => {
  let reads = 0, refreshes = 0;
  await page.route('**/api/v1/research/companies/quality', route => {
    reads++;
    return reads === 2 ? route.fulfill({ status: 503, json: { detail: 'offline' } }) : route.continue();
  });
  await page.route('**/api/v1/instruments/board?*', async route => {
    const data = await (await route.fetch()).json();
    data.freshnessCheckedAt = new Date(Date.parse(data.freshnessCheckedAt) + 1000 * ++refreshes).toISOString();
    return route.fulfill({ json: data });
  });
  await page.goto('/stocks?view=research&co=period&basis=ttm');
  const table = page.getByRole('table', { name: '多空与经营对照' });
  await expect(table).toContainText('价格与经营相反');
  await page.getByRole('button', { name: /^(刷新行情|重新读取日线)$/ }).click();
  await expect(page.getByText(/财报刷新失败/)).toBeVisible();
  await expect(table).toContainText('经营改善');
  await expect(table).toContainText('收入单季降、近一年增');
  await expect(table).not.toContainText('价格与经营相反');
  await page.getByRole('button', { name: '重新读取财报', exact: true }).click();
  await expect(table).toContainText('价格与经营相反');
  await expect(page.getByText(/财报刷新失败/)).toHaveCount(0);
  expect(reads).toBe(3);
});

test('同行显示可核对的细小差额，手机直达页面保留选中栏目', async ({ page }) => {
  await page.setViewportSize({ width: 375, height: 838 });
  await page.goto('/companies?instrument=XNAS%3AAAPL&peer=XNAS%3AMSFT&tab=peers&period=ttm');
  await expect(page.getByRole('link', { name: '竞争与产业链', exact: true })).toBeInViewport({ ratio: .99 });
  const table = page.getByRole('region', { name: '同行经营比较' });
  const purchases = table.getByRole('row', { name: /^购置支出/ }).getByRole('cell');
  await expect(purchases).toHaveText(['4.7%', '4.7005%', '-0.0005 个百分点']);
  for (const width of [320, 375, 780, 1400]) await fits(page, width);
  await table.getByRole('link').nth(1).click();
  await expect(page).toHaveURL(/instrument=XNAS%3AMSFT&tab=financials&period=ttm&source=demo&end=2026-09-30/);
  await expect(page.getByRole('group', { name: '各期滚动同比变化' })).toBeVisible();
});

test('同行按相近期末比较滚动现金流率，口径不同时保留原值并暂停差值', async ({ page }) => {
  let reads = 0;
  const url = '/companies?instrument=XNAS%3AAAPL&peer=XNAS%3AGOOGL&tab=peers';
  let mismatch = false;
  await page.route('**/api/v1/research/companies?*', async route => {
    reads++;
    const response = await route.fetch();
    if (!mismatch) return route.fulfill({ response });
    const json: Company = await response.json();
    json.peerQuality!.rolling!.purchaseBasis = 'productivePurchases';
    return route.fulfill({ json });
  });
  await page.goto(url);
  const table = page.getByRole('region', { name: '同行经营比较' });
  await expect(table).toContainText('GOOGL');
  await page.getByRole('combobox', { name: '对比口径' }).selectOption('ttm');
  await expect(page).toHaveURL(/period=ttm/);
  await expect(page.getByText(/每 100 美元收入产生的自由现金流，AAPL/)).toBeVisible();
  const gap = table.getByRole('row', { name: /^自由现金流率/ }).getByRole('cell');
  await expect(gap.nth(2)).toContainText('个百分点');
  await expect(table.getByRole('link')).toHaveCount(2);
  await expect(table.getByRole('link').nth(1)).toHaveAttribute('href', /GOOGL&tab=financials&period=ttm&source=demo&end=2026-09-30/);
  for (const width of [320, 375, 700, 820, 1024]) {
    await fits(page, width);
    await expect(page.getByRole('link', { name: '竞争与产业链', exact: true })).toBeInViewport({ ratio: .99 });
    await expect(gap).toHaveCount(3);
    expect(await gap.evaluateAll(cells => {
      const box = cells[0].closest('table')!.getBoundingClientRect();
      return cells.every(el => el.getBoundingClientRect().left >= box.left - 1 && el.getBoundingClientRect().right <= box.right + 1);
    })).toBe(true);
  }
  expect(reads).toBe(1);
  mismatch = true;
  await page.reload();
  await expect(page.getByText(/资产购置口径不同/)).toBeVisible();
  await expect(gap.nth(0)).toContainText('%');
  await expect(gap.nth(1)).toContainText('%');
  await expect(gap.nth(2)).toHaveText('—');
  await expect(page.getByText(/每 100 美元收入产生的自由现金流，AAPL/)).toHaveCount(0);
  await expect(table.getByRole('row', { name: /^经营现金流率/ })).toContainText('个百分点');
});
