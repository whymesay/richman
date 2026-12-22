import { expect, test } from '@playwright/test';
import type { Report } from '../src/research/contract';

test('keeps selected cards and first panel in this browser without editing the archive', async ({ page }) => {
  const writes: string[] = [];
  page.on('request', request => {
    if (request.method() !== 'GET' && request.url().includes('/api/v1/')) writes.push(request.url());
  });
  await page.goto('/?period=weekly');
  const cards = page.getByRole('list', { name: '主要市场观察' });
  const config = page.getByRole('button', { name: '自定义看板' });
  await config.click();
  const dialog = page.getByRole('dialog', { name: '自定义看板' });
  const choice = (name: string) => dialog.getByRole('button', { name, exact: true });
  await expect(choice('SOXX')).toBeDisabled();
  await choice('SPY').click();
  await choice('SOXX').click();
  await choice('净资产').click();
  await dialog.getByRole('button', { name: /保存选择/ }).click();
  const finance = page.getByRole('heading', { name: /开始记录净资产|净资产 · CNY/ });
  await expect(finance).toBeVisible();
  await expect(cards.getByRole('listitem')).toHaveCount(4);
  await expect(cards.getByRole('listitem').last()).toContainText('SOXX');
  expect((await finance.boundingBox())!.y).toBeLessThan((await cards.boundingBox())!.y);
  await page.reload();
  await expect(finance).toBeVisible();
  await expect(cards.getByRole('listitem').last()).toContainText('SOXX');
  await config.click();
  await choice('恢复默认').click();
  await choice('保存并使用默认卡片').click();
  await expect(cards.getByRole('listitem').nth(1)).toContainText('SPY');
  await expect(finance).toHaveCount(0);
  expect(writes).toEqual([]);
});

test('switches between frozen OHLC candles and line, and rejects a mismatched archive', async ({ page }) => {
  let mismatched = true;
  await page.route('**/api/v1/research/chart/**', async route => {
    const response = await route.fetch();
    const data = await response.json();
    if (mismatched) data.bars.at(-1).close += 5;
    await route.fulfill({ response, json: data });
  });
  await page.goto('/?period=weekly');
  const trend = page.getByRole('region', { name: '行情走势' });
  const candles = trend.getByRole('button', { name: 'K 线图', exact: true });
  const retry = trend.getByRole('button', { name: '重试完整日线' });
  await expect(retry).toBeVisible();
  await expect(candles).toBeDisabled();
  await expect(trend.getByRole('button', { name: '全部' })).toHaveAttribute('aria-pressed', 'true');
  mismatched = false;
  await retry.click();
  await candles.click();
  await trend.getByRole('button', { name: '60日', exact: true }).click();
  await expect(trend.locator('.trend-candles rect')).toHaveCount(61);
  await expect(trend.locator('.trend-volume i')).toHaveCount(61);
  const plot = trend.getByRole('slider');
  await plot.press('Home');
  await expect(plot).toHaveAttribute('aria-valuenow', '0');
  await plot.press('End');
  await expect(plot).toHaveAttribute('aria-valuenow', '60');
  await expect(plot).toHaveAttribute('aria-valuetext', /2026-11-30.*297.72 USD/);
  await trend.getByRole('button', { name: '展开图表' }).click();
  await expect(trend.getByRole('button', { name: '还原图表' })).toBeVisible();
  await trend.getByRole('button', { name: '折线图' }).click();
  await expect(trend.locator('.trend-candles')).toHaveCount(0);
  await expect(page).toHaveURL('/?period=weekly&chart=line&days=60');
});

test('converts locally, reverses the rate and clears a failed currency without reusing the last quote', async ({ page }) => {
  const queries: string[] = [];
  let block = true;
  await page.route('**/api/v1/research/fx?*', async route => {
    const url = new URL(route.request().url());
    queries.push(url.search);
    if (block && url.searchParams.get('quote') === 'JPY') {
      return route.fulfill({ status: 503, json: { detail: 'fx_unavailable' } });
    }
    return route.continue();
  });
  await page.goto('/?period=weekly');
  const fx = page.getByRole('region', { name: '汇率换算' });
  const input = fx.getByRole('textbox');
  await input.fill('321.45');
  await expect(fx.getByLabel('换算结果（CNY）')).toHaveText('2,290.17');
  await fx.getByRole('button', { name: '交换换算方向' }).click();
  await expect(fx.getByLabel('换算结果（USD）')).toHaveText('45.12');
  expect(queries).toEqual(['?quote=CNY']);
  await fx.getByLabel('换算币种').selectOption('JPY');
  await expect(fx).toContainText('汇率暂不可用');
  await expect(fx.getByLabel('换算结果（USD）')).toHaveText('—');
  block = false;
  await fx.getByRole('button', { name: '重试' }).click();
  await expect(fx.getByLabel('换算结果（USD）')).not.toHaveText('—');
  await input.fill('-2');
  await expect(input).toHaveAttribute('aria-invalid', 'true');
  await expect(fx.getByLabel('换算结果（USD）')).toHaveText('—');
  expect(queries).toEqual(['?quote=CNY', '?quote=JPY', '?quote=JPY']);
});

test('carries an estimate into the editor, computes cost, and leaves the ledger untouched', async ({ page }) => {
  await page.route('**/api/v1/research/portfolio', async route => {
    const response = await route.fetch();
    const data = await response.json();
    data.positions = [];
    data.analysis.positions = [];
    data.analysis.byCurrency = {};
    data.analysis.demoByCurrency = {};
    await route.fulfill({ response, json: data });
  });
  let writes = 0;
  page.on('request', request => {
    if (request.method() !== 'GET' && request.url().includes('/portfolio')) writes++;
  });
  await page.goto('/?period=weekly');
  await page.getByLabel('试算标的').selectOption('XNAS:QQQ');
  await page.getByLabel('试算数量').fill('2.5');
  await expect(page.getByLabel('试算市值')).toContainText('744.30');
  await page.getByRole('button', { name: '隐藏试算金额' }).click();
  await expect(page.getByLabel('试算数量')).toHaveCount(0);
  await expect(page.getByLabel('换算金额（USD）')).toHaveCount(0);
  await page.getByRole('button', { name: '显示试算金额' }).click();
  await expect(page.getByLabel('试算数量')).toHaveValue('2.5');
  await page.getByRole('link', { name: '带入录入页' }).click();
  const editor = page.getByRole('region', { name: '录入或编辑持仓' });
  await expect(editor.getByRole('combobox', { name: '标的', exact: true })).toHaveValue('XNAS:QQQ');
  await expect(editor.getByLabel('持有数量')).toHaveValue('2.5');
  await editor.getByLabel('单位成本').fill('122.60');
  await expect(editor.getByRole('status')).toContainText('306.50 USD');
  expect(writes).toBe(0);
});

test('finds a Chinese alias in table mode and preserves watchlist filters on reload', async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 844 });
  await page.goto('/watchlist');
  await page.getByRole('button', { name: '表格视图' }).click();
  await page.getByRole('group', { name: '市场筛选' }).getByRole('button', { name: '加密货币' }).click();
  await page.getByLabel('自选排序').selectOption('gain');
  await page.getByRole('searchbox', { name: '筛选自选标的' }).fill('比特币');
  const table = page.getByRole('table', { name: '自选行情' });
  await expect(table.getByRole('rowheader')).toHaveCount(1);
  await expect(table.getByRole('link', { name: 'BTC/USD', exact: true })).toBeVisible();
  const query = new URL(page.url()).searchParams;
  expect([query.get('asset'), query.get('sort'), query.get('q')]).toEqual(['crypto', 'gain', '比特币']);
  await page.reload();
  await expect(table.getByRole('rowheader')).toHaveCount(1);
  await expect(page.getByRole('searchbox', { name: '筛选自选标的' })).toHaveValue('比特币');
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true);
});

test('switches personal panels before the first report and keeps the selected period in the URL', async ({ page }) => {
  const reports: string[] = [];
  await page.route('**/api/v1/research/overview*', route => {
    reports.push(route.request().url());
    return route.fulfill({ status: 200, contentType: 'application/json', body: 'null' });
  });
  await page.setViewportSize({ width: 320, height: 740 });
  await page.goto('/?period=premarket');
  const mode = page.getByRole('combobox', { name: '切换首页视图' });
  await mode.selectOption('wealth');
  await expect(page).toHaveURL(/period=premarket&view=wealth/);
  await expect(page.getByRole('heading', { name: '财务总览', exact: true })).toBeVisible();
  await expect(page.getByRole('region', { name: '本月收支' })).toBeVisible();
  await expect(page.getByRole('heading', { name: '暂无盘前报告' })).toBeVisible();
  await expect(page.getByRole('link', { name: '查看最新报告' })).toHaveAttribute('href', '/?view=wealth');
  await mode.selectOption('portfolio');
  await expect(page.getByRole('heading', { name: '持仓总览', exact: true })).toBeVisible();
  await expect(page.getByRole('region', { name: '汇率换算' })).toBeVisible();
  await expect(page.getByRole('region', { name: '本月收支' })).toHaveCount(0);
  expect(reports).toHaveLength(1);
  await page.getByRole('button', { name: '自定义看板' }).click();
  await page.getByRole('button', { name: '保存看板', exact: true }).click();
  await expect(page).toHaveURL('/?period=premarket');
  await page.reload();
  await expect(mode).toHaveValue('portfolio');
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true);
});

test('follows a background first report without blocking the ledger or starting a duplicate run', async ({ page }) => {
  await page.clock.install();
  let active = true;
  let posts = 0;
  await page.route('**/api/v1/research/run', route => { posts++; return route.abort(); });
  await page.route('**/api/v1/research/status*', route => route.fulfill({ json: {
    reportId: null, runningPeriod: active ? 'intraday' : null,
    freshnessCheckedAt: '2026-12-01T12:00:00Z', markStatuses: {},
  } }));
  await page.route('**/api/v1/research/overview*', route => route.fulfill({
    status: 200, contentType: 'application/json', body: 'null',
  }));
  await page.setViewportSize({ width: 360, height: 740 });
  await page.goto('/?view=wealth');
  const main = page.getByRole('main');
  await expect(main.getByRole('heading', { name: '正在生成盘中报告' })).toBeVisible();
  await expect(main.getByRole('button', { name: '正在研究…' })).toBeDisabled();
  await expect(main.getByRole('button', { name: '记一笔', exact: true })).toBeEnabled();
  await main.getByRole('button', { name: '盘后', exact: true }).click();
  await expect(main.getByRole('heading', { name: '暂无盘后报告' })).toBeVisible();
  await expect(main.getByText(/正在生成盘中报告，完成后/)).toBeVisible();
  await expect(main.getByRole('button', { name: '正在研究…' })).toBeDisabled();
  active = false;
  await page.clock.fastForward(6_000);
  await expect(main.getByRole('button', { name: '生成研究', exact: true })).toBeEnabled();
  expect(posts).toBe(0);
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true);
});

test('jumps to a specific home view with the keyboard without changing the saved layout', async ({ page }) => {
  await page.goto('/macro');
  const dialog = page.getByRole('dialog', { name: '快速跳转' });
  const input = dialog.getByRole('searchbox');
  for (const [query, key, label] of [['我的财务', 'wealth', '财务总览'], ['持仓看板', 'portfolio', '持仓总览'], ['市场总览', 'market', '市场总览']]) {
    await page.getByRole('button', { name: '快速跳转' }).click();
    await input.fill(query);
    await input.press('Enter');
    await expect(page).toHaveURL('/?view=' + key);
    await expect(page.getByRole('heading', { name: label, exact: true })).toBeVisible();
    await expect(page).toHaveTitle(label + ' · richman');
    await page.keyboard.press('Control+k');
    await expect(dialog.getByRole('button', { name: label })).toHaveAttribute('data-current', 'true');
    await input.press('Escape');
  }
  await page.goto('/');
  await expect(page.getByRole('combobox', { name: '切换首页视图' })).toHaveValue('market');
});

test('reorders cards with the keyboard and keeps the draft and unavailable favorites through a background refresh', async ({ page }) => {
  const original: Report = await (await page.request.get('/api/v1/research/overview?period=weekly')).json();
  let report = original;
  await page.clock.install();
  await page.route('**/api/v1/research/overview*', route => route.fulfill({ json: report }));
  await page.route('**/api/v1/research/status*', route => route.fulfill({ json: {
    reportId: report.id, runningPeriod: null, freshnessCheckedAt: report.createdAt, markStatuses: {},
  } }));
  await page.setViewportSize({ width: 320, height: 740 });
  await page.goto('/?period=weekly');
  const config = page.getByRole('button', { name: '自定义看板' });
  await config.click();
  const dialog = page.getByRole('dialog', { name: '自定义看板' });
  const choice = (name: string) => dialog.getByRole('button', { name, exact: true });
  await choice('上移 SPY').press('Enter');
  await expect(choice('上移 SPY')).toHaveAttribute('aria-disabled', 'true');
  await expect(choice('SPY')).toHaveAccessibleDescription('第 1 位');
  await choice('个人持仓').click();
  report = { ...original, id: 'next-archive', marks: original.marks.filter(mark => mark.name !== 'SPY') };
  await page.clock.fastForward(6_000);
  await expect(dialog.getByText('本期无报价，已保留')).toBeVisible();
  await expect(choice('个人持仓')).toHaveAttribute('aria-pressed', 'true');
  expect(await dialog.evaluate(element => element.scrollWidth <= element.clientWidth)).toBe(true);
  await dialog.getByRole('button', { name: /保存选择/ }).click();
  const cards = page.getByRole('list', { name: '主要市场观察' }).getByRole('listitem');
  await expect(cards).toHaveCount(3);
  await config.click();
  await expect.poll(() => dialog.locator('.ui-dialog-body').evaluate(element => element.scrollTop)).toBe(0);
  await expect(choice('SPY')).toHaveAccessibleDescription('第 1 位，本期无报价');
  await choice('市场行情').click();
  await dialog.getByRole('button', { name: /保存选择/ }).click();
  report = original;
  await page.reload();
  await expect(cards).toHaveCount(4);
  await expect(cards.first()).toContainText('SPY');
  await config.click();
  await choice('下移 SPY').click();
  await dialog.press('Escape');
  await expect(cards.first()).toContainText('SPY');
});

test('keeps the closing line, candles, cursor and volume in the same five-day columns', async ({ page }) => {
  await page.goto('/?period=weekly');
  const panel = page.getByRole('region', { name: '行情走势' });
  await panel.getByRole('button', { name: '5日', exact: true }).click();
  const plot = panel.getByRole('slider');
  const columns = plot.locator('.trend-volume i');
  await expect(columns).toHaveCount(6);
  for (const width of [1280, 320]) {
    await page.setViewportSize({ width, height: 820 });
    const centers = await columns.evaluateAll(nodes => nodes.map(node => {
      const rect = node.getBoundingClientRect();
      return rect.left + rect.width / 2;
    }));
    const points = await plot.locator('.trend-line polyline').evaluate((node: SVGPolylineElement) => {
      const matrix = node.getScreenCTM()!;
      return Array.from(node.points, point => point.matrixTransform(matrix).x);
    });
    expect(points.length).toBe(centers.length);
    const labels = await plot.locator('.trend-date:visible').evaluateAll(nodes => nodes.map(node => {
      const rect = node.getBoundingClientRect();
      return rect.left + rect.width / 2;
    }));
    expect(Math.abs(labels[0] - centers[0])).toBeLessThan(4);
    expect(Math.abs(labels.at(-1)! - centers.at(-1)!)).toBeLessThan(4);
    const area = (await plot.boundingBox())!;
    for (const [index, center] of centers.entries()) {
      expect(Math.abs(points[index] - center)).toBeLessThan(1);
      await plot.hover({ position: { x: Math.round(center - area.x), y: 28 } });
      await expect(plot).toHaveAttribute('aria-valuenow', String(index));
    }
    await panel.getByRole('button', { name: 'K 线图' }).click();
    const candles = plot.locator('.trend-candles rect');
    await expect(candles).toHaveCount(6);
    const alignment = await candles.evaluateAll(nodes => nodes.map(node => {
      const rect = node.getBoundingClientRect();
      return rect.left + rect.width / 2;
    }));
    alignment.forEach((center, index) => expect(Math.abs(center - centers[index])).toBeLessThan(1));
    await panel.getByRole('button', { name: '折线图' }).click();
  }
});
