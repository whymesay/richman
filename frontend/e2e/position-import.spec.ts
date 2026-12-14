import { readFile } from 'node:fs/promises';
import { expect, test } from '@playwright/test';
import type { Page } from '@playwright/test';

const path = '/api/v1/research/portfolio/import';
const csv = 'instrumentId,quantity,entryPrice\nXNAS:MU,2,\nARCX:SPY,1.5,350.6';
async function select(page: Page, content: string | Buffer) {
  await page.getByLabel('选择持仓 CSV').setInputFiles({
    name: '本人持仓.csv', mimeType: 'text/csv', buffer: typeof content === 'string' ? Buffer.from(content) : content,
  });
  await page.getByRole('button', { name: '预览更改' }).click();
}

test('validates a UTF-8 file with the real preview API and cancels without committing it', async ({ page }) => {
  const requests: string[] = [];
  page.on('request', request => {
    if (request.method() === 'POST' && request.url().includes(path)) requests.push(new URL(request.url()).pathname);
  });
  await page.goto('/portfolio#position-import');
  await select(page, Buffer.from([0xff, 0xff, 0xff]));
  await expect(page.getByText(/另存为 UTF-8/)).toBeVisible();
  expect(requests).toEqual([]);
  await select(page, 'instrumentId,quantity\nXNAS:MU,2\nXNAS:MU,4');
  await expect(page.getByText(/CSV 第 3 行/)).toBeVisible();
  await select(page, csv);
  const dialog = page.getByRole('dialog', { name: '核对持仓更改' });
  await expect(dialog.getByText('1.5', { exact: true })).toBeVisible();
  await expect(dialog.getByText('350.6 USD')).toBeVisible();
  await expect(dialog.getByRole('button', { name: '确认导入 2 笔' })).toBeEnabled();
  await dialog.press('Escape');
  await expect(dialog).not.toBeVisible();
  await expect(page.getByText('本人持仓.csv')).toBeVisible();
  expect(requests).toEqual([path + '/preview', path + '/preview']);
});

test('shows cost resets, blocks stale changes and uses only the newly reviewed revision on mobile', async ({ page }) => {
  const before = { instrumentId: 'XNAS:MU', quantity: 1, entryPrice: 88.32, sector: '科技', leverage: 1, thesisId: null };
  const after = { ...before, quantity: 2, entryPrice: null };
  const spy = { ...after, instrumentId: 'ARCX:SPY', entryPrice: 350.6, quantity: 1.5 };
  let previews = 0;
  const revisions: string[] = [];
  await page.route('**' + path + '/preview', async route => {
    expect(route.request().postDataJSON()).toEqual({ csv });
    const revision = ++previews;
    await route.fulfill({ json: { revision, rows: [
      { action: 'update', before: { ...before, quantity: revision === 1 ? 1 : 9 }, after, currency: 'USD' },
      { action: 'unchanged', before: spy, after: spy, currency: 'USD' },
    ] } });
  });
  await page.route('**' + path + '?revision=*', async route => {
    expect(route.request().postDataJSON()).toEqual({ csv });
    revisions.push(new URL(route.request().url()).search);
    if (revisions.length === 1) return route.fulfill({ status: 409, json: { detail: 'portfolio_changed' } });
    await route.fulfill({ json: [after, spy] });
  });
  await page.setViewportSize({ width: 360, height: 780 });
  await page.goto('/portfolio#position-import');
  await select(page, csv);
  const dialog = page.getByRole('dialog', { name: '核对持仓更改' });
  const confirm = dialog.getByRole('button', { name: '确认导入 1 笔' });
  await expect(dialog).toContainText('88.32 USD');
  await expect(dialog).toContainText('未设置');
  await expect(dialog).toContainText('不变');
  expect(await dialog.evaluate(el => el.scrollWidth <= el.clientWidth && el.getBoundingClientRect().width === innerWidth)).toBe(true);
  await confirm.click();
  await expect(dialog.getByText(/持仓在预览后发生了变化/)).toBeVisible();
  await expect(confirm).toHaveCount(0);
  await dialog.getByRole('button', { name: '重新核对' }).click();
  await expect(dialog.getByText('9', { exact: true })).toBeVisible();
  await confirm.click();
  await expect(dialog).toBeHidden();
  await expect(page.getByText(/已导入 1 笔持仓/)).toBeVisible();
  expect(revisions).toEqual(['?revision=1', '?revision=2']);
});

test('does not offer to commit a file that produces no change', async ({ page }) => {
  const position = { instrumentId: 'XNAS:MU', quantity: 2, entryPrice: null, sector: '科技', leverage: 1, thesisId: null };
  await page.route('**' + path + '/preview', route => route.fulfill({ json: { revision: 1, rows: [
    { action: 'unchanged', before: position, after: position, currency: 'USD' },
  ] } }));
  await page.goto('/portfolio#position-import');
  await select(page, 'instrumentId,quantity\nXNAS:MU,2');
  const dialog = page.getByRole('dialog', { name: '核对持仓更改' });
  await expect(dialog).toContainText('无需导入');
  await expect(dialog.getByRole('button', { name: /确认导入/ })).toHaveCount(0);
  await dialog.getByRole('button', { name: '返回' }).click();
  await expect(dialog).not.toBeVisible();
});

test('exports the selected holdings as an importable local CSV, including formula-safe sector names', async ({ page }) => {
  const position = { instrumentId: 'XNAS:MU', quantity: 1.25, entryPrice: null, sector: '=行业, "科技"', leverage: 1.5, thesisId: null };
  const other = { ...position, instrumentId: 'ARCX:SPY', sector: '指数' };
  await page.route('**/api/v1/research/portfolio', async route => {
    const base = await (await route.fetch()).json();
    await route.fulfill({ json: { ...base, positions: [position, other], freshnessCheckedAt: '2026-11-29T19:00:00Z',
      analysis: { ...base.analysis, positions: [{ ...position, status: 'missing' }, { ...other, status: 'demo' }],
        missingPositionCount: 1, demoPositionCount: 1, byCurrency: {}, demoByCurrency: {} } } });
  });
  await page.setViewportSize({ width: 360, height: 740 });
  await page.goto('/portfolio?holdings=missing');
  const download = page.waitForEvent('download');
  await page.getByRole('button', { name: '导出 1 笔持仓 CSV' }).click();
  const file = await download;
  expect(file.suggestedFilename()).toBe('richman-holdings-2026-11-29.csv');
  const contents = await readFile(await file.path());
  expect(contents.toString()).toBe(`\ufeffinstrumentId,quantity,entryPrice,sector,leverage,thesisId\r\nXNAS:MU,1.25,,"'=行业, ""科技""",1.5,\r\n`);
  const preview = page.waitForResponse(response => response.url().endsWith(path + '/preview'));
  await select(page, contents);
  expect((await (await preview).json()).rows[0].after).toEqual(position);
  const dialog = page.getByRole('dialog', { name: '核对持仓更改' });
  await dialog.press('Escape');
  await page.getByRole('button', { name: '隐藏持仓金额' }).click();
  await expect(page.getByRole('button', { name: /导出.*CSV/ })).toHaveCount(0);
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true);
});

test('keeps live, sample and unquoted rows separate when sorting and exports in the displayed order', async ({ page }) => {
  let reads = 0;
  const row = (instrumentId: string, status: string, currency: string, value: number | null, gain: number | null) => ({
    instrumentId, status, currency, quantity: 1, marketValue: value, unrealizedReturnRatio: gain, day: null,
    entryPrice: null, leverage: 1, unrealizedPnl: null, priceAt: null, sector: '测试', thesisId: null,
  });
  const positions = [
    row('XNAS:QQQ', 'demo', 'USD', 9000, 0.5), row('XNAS:AAPL', 'missing', 'USD', null, null),
    row('XNAS:MU', 'stale', 'USD', 30, -0.2), row('ARCX:SPY', 'fresh', 'USD', 300, 0.1),
    row('CRYPTO:BTC-USDT', 'fresh', 'USDT', 30000, null),
  ];
  await page.route('**/api/v1/research/portfolio', async route => {
    reads++;
    const base = await (await route.fetch()).json();
    await route.fulfill({ json: { ...base, positions, analysis: { ...base.analysis, positions,
      missingPositionCount: 1, demoPositionCount: 1, byCurrency: {}, demoByCurrency: {} } } });
  });
  await page.setViewportSize({ width: 320, height: 740 });
  await page.goto('/portfolio');
  const ledger = page.getByRole('region', { name: '个人持仓与每日收益贡献' });
  const tickers = ledger.getByRole('rowheader').getByRole('link');
  await expect(tickers).toHaveText(['SPY', 'MU', 'BTC/USDT', 'QQQ', 'AAPL']);
  const order = page.getByRole('combobox', { name: '持仓排序' });
  await order.selectOption('loss');
  await expect(tickers).toHaveText(['MU', 'SPY', 'BTC/USDT', 'QQQ', 'AAPL']);
  await page.getByRole('button', { name: /实际行情 3/ }).click();
  await expect(page).toHaveURL('/portfolio?sort=loss&holdings=live');
  await expect(tickers).toHaveText(['MU', 'SPY', 'BTC/USDT']);
  expect(reads).toBe(1);
  await page.reload();
  await expect(order).toHaveValue('loss');
  const download = page.waitForEvent('download');
  await page.getByRole('button', { name: '导出 3 笔持仓 CSV' }).click();
  const csv = await readFile(await (await download).path(), 'utf8');
  expect(csv.trim().split('\r\n').slice(1).map(line => line.split(',')[0])).toEqual(['XNAS:MU', 'ARCX:SPY', 'CRYPTO:BTC-USDT']);
  await order.selectOption('profit');
  await expect(tickers).toHaveText(['SPY', 'MU', 'BTC/USDT']);
  await order.selectOption('symbol');
  await expect(tickers).toHaveText(['BTC/USDT', 'MU', 'SPY']);
  await order.selectOption('value');
  await expect(page).toHaveURL('/portfolio?holdings=live');
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true);
});
