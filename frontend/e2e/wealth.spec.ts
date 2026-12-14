import { readFile } from 'node:fs/promises';
import { expect, test } from '@playwright/test';
import type { Page } from '@playwright/test';
import type { WealthLine, WealthOverview, WealthValuation } from '../src/research/wealth/contract';

const path = '/api/v1/research/wealth';
const version = '1'.repeat(64);
const cash: WealthLine = {
  id: '1'.repeat(32), name: '日常备用金', category: 'cash', amount: 16800.45, value: 16800.45, currency: 'CNY',
  updatedAt: '2026-11-26T09:15:00Z', source: 'manual', excluded: null,
};
const debt: WealthLine = {
  ...cash, id: '2'.repeat(32), name: '信用卡待还', category: 'liability', amount: 2200.45, value: 2200.45,
};
const current: WealthValuation = {
  currency: 'CNY', demo: true, items: [cash, debt], revision: 2, positionRevision: 0,
  rates: [], totals: { assets: 16800.45, liabilities: 2200.45, netWorth: 14600 },
};
const point = {
  id: 'f'.repeat(32), recordedAt: '2026-11-29T17:00:00Z', assets: 13000, liabilities: 2000, netWorth: 11000,
};
const history = [{ ...point, id: 'e'.repeat(32), recordedAt: '2026-11-28T17:00:00Z', assets: 12000, netWorth: 10000 }, point];

async function overview(page: Page, data: () => WealthOverview) {
  await page.route(`**${path}?*`, route => route.fulfill({ json: data() }));
}

test('enters a balance from an empty book, handles a concurrent edit and confirms removal', async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 844 });
  const requests: unknown[] = [];
  let saved = false;
  await overview(page, () => ({ version, history: [], current: {
    ...current, revision: saved ? 1 : 0, items: saved ? [cash] : [],
    totals: saved ? { assets: 16800.45, liabilities: 0, netWorth: 16800.45 } : null,
  } }));
  await page.route(`**${path}/balances**`, async route => {
    const request = route.request();
    if (request.method() === 'DELETE') {
      requests.push(new URL(request.url()).search);
      saved = false;
    } else {
      requests.push(request.postDataJSON());
      if (request.method() === 'PUT') return route.fulfill({ status: 409, json: { detail: 'wealth_changed' } });
      saved = true;
    }
    return route.fulfill({ status: 204 });
  });
  await page.goto('/wealth');
  await expect(page.getByRole('heading', { name: '记录第一笔余额' })).toBeVisible();
  await page.getByLabel('名称', { exact: true }).fill('日常备用金');
  await page.getByLabel('当前余额').fill('16800.45');
  await page.getByRole('button', { name: '保存余额' }).click();
  const totals = page.getByRole('region', { name: '资产与负债', exact: true });
  await expect(totals).toContainText('16,800.45');
  const ledger = page.getByRole('region', { name: '当前资产与负债' });
  await expect(ledger.getByRole('rowheader')).toContainText('日常备用金');
  await expect.poll(() => ledger.evaluate(el => el.scrollWidth - el.clientWidth)).toBe(0);
  expect(requests[0]).toEqual({ revision: 0, amount: 16800.45, category: 'cash', name: cash.name, currency: 'CNY' });
  await page.getByRole('button', { name: '编辑 日常备用金' }).click();
  expect(await ledger.evaluate(el => el.scrollLeft)).toBe(0);
  const dialog = page.getByRole('dialog');
  await dialog.getByLabel('当前余额').fill('18000');
  await dialog.getByRole('button', { name: '保存余额' }).click();
  await expect(dialog).toContainText('余额、持仓或行情已更新');
  await expect(dialog.getByLabel('当前余额')).toHaveValue('18000');
  await dialog.getByRole('button', { name: '取消' }).click();
  await expect(totals).toContainText('16,800.45');
  await page.getByRole('button', { name: '移除 日常备用金' }).click();
  await expect(dialog).toContainText('历史快照会保留');
  await dialog.getByRole('button', { name: '确认移除' }).click();
  await expect(page.getByRole('heading', { name: '记录第一笔余额' })).toBeVisible();
  expect(requests[1]).toMatchObject({ amount: 18000, revision: 1 });
  expect(requests[2]).toEqual('?revision=1');
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true);
});

test('separates debts, opens frozen snapshots and synchronizes hidden amounts across the home and wealth pages', async ({ page }) => {
  await overview(page, () => ({ version, history, current }));
  await page.route(`**${path}/snapshots/${point.id}`, route => route.fulfill({ json: {
    id: point.id, recordedAt: point.recordedAt, valuation: { ...current, totals: point,
      items: [{ ...cash, amount: 13000, value: 13000 }, { ...debt, amount: 2000, value: 2000 }] },
  } }));
  const saves: unknown[] = [];
  await page.route(`**${path}/snapshots`, async route => {
    saves.push(route.request().postDataJSON());
    return route.fulfill({ json: { id: 'a'.repeat(32), recordedAt: '2026-11-30T18:00:00Z', valuation: current } });
  });
  await page.goto('/wealth');
  const main = page.getByRole('main');
  const table = page.getByRole('table', { name: '当前资产与负债' });
  await expect(main).toContainText('14,600.00');
  await expect(table.getByRole('row', { name: /信用卡/ })).toContainText('−2,200.45');
  await page.getByRole('group', { name: '资产筛选' }).getByRole('button', { name: '负债' }).click();
  await expect(page).toHaveURL(/show=liabilities/);
  await expect(table.getByRole('rowheader')).toHaveCount(1);
  const plot = page.getByRole('slider', { name: '查看历史净资产' });
  await plot.press('Home');
  await expect(plot).toHaveAttribute('aria-valuetext', /2026-11-28.*10,000.00/);
  await page.getByRole('button', { name: /2026-11-29.*11,000/ }).click();
  const snapshot = page.getByRole('dialog', { name: '已记录的净资产' });
  await expect(snapshot).toContainText('13,000.00 CNY');
  await expect(snapshot).not.toContainText('16,800.45');
  await snapshot.getByRole('button', { name: '关闭' }).click();
  await page.getByRole('button', { name: '记录快照' }).click();
  await expect(main).toContainText('已保存净资产快照');
  expect(saves).toEqual([{ currency: 'CNY', version }]);
  await page.getByRole('button', { name: '隐藏净资产金额' }).click();
  await expect(plot).toHaveCount(0);
  await expect(main).not.toContainText('2,200.45');
  await expect(main).not.toContainText('14,600.00');
  await expect(page.getByRole('button', { name: '记录快照' })).toBeDisabled();
  await page.goto('/?period=weekly');
  await page.getByRole('button', { name: '自定义看板' }).click();
  const config = page.getByRole('dialog', { name: '自定义看板' });
  await config.getByRole('button', { name: '净资产', exact: true }).click();
  await config.getByRole('button', { name: /保存选择/ }).click();
  const summary = page.getByRole('region', { name: '资产与负债' });
  await expect(summary).toContainText('••••••');
  await expect(summary).not.toContainText('14,600.00');
  await summary.getByRole('button', { name: '显示净资产金额' }).click();
  await expect(summary).toContainText('14,600.00');
  await summary.getByRole('link', { name: '资产明细' }).click();
  await expect(table.getByRole('rowheader')).toHaveCount(2);
});

test('withholds totals when conversion is unavailable and keeps currency after navigation', async ({ page }) => {
  await page.route(`**${path}?*`, route => {
    const currency = new URL(route.request().url()).searchParams.get('currency');
    return route.fulfill({ json: { version, history: [], current: currency === 'USD'
      ? { ...current, currency, totals: null, items: [{ ...cash, value: null, excluded: 'missing_fx' }] }
      : current } });
  });
  await page.goto('/wealth');
  await page.getByLabel('净资产显示币种').selectOption('USD');
  await expect(page).toHaveURL(/currency=USD/);
  await expect(page.getByRole('main')).toContainText('缺少有效汇率');
  await expect(page.getByRole('button', { name: '记录快照' })).toBeDisabled();
  await expect(page.getByRole('region', { name: '资产与负债', exact: true })).toContainText('待估值');
  await page.goto('/wealth');
  await expect(page.getByLabel('净资产显示币种')).toHaveValue('USD');
  await expect(page.getByRole('main')).not.toContainText('14,600.00');
});

test('opens a dated wealth overview from a link, jumps to the chart and keeps local defaults unchanged', async ({ page }) => {
  const today = new Date().toISOString();
  const yesterday = new Date(Date.now() - 86_400_000).toISOString();
  await overview(page, () => ({ version, current, history: [
    { ...history[0], recordedAt: yesterday }, { ...point, netWorth: 14600, recordedAt: today },
  ] }));
  await page.goto('/?view=wealth&period=weekly');
  const summary = page.getByRole('region', { name: '资产与负债' });
  await expect(summary).toContainText(yesterday.slice(0, 10));
  await expect(summary).toContainText('+4,600.00');
  await summary.getByRole('link', { name: '查看净资产历史' }).click();
  await expect(page).toHaveURL(/wealth\?currency=CNY#wealth-history/);
  await expect(page.getByRole('slider', { name: '查看历史净资产' })).toBeInViewport();
  await page.goto('/?period=weekly');
  await expect(page.getByRole('region', { name: '汇率换算' })).toBeVisible();
  await expect(summary).toHaveCount(0);
  await page.goto('/?period=weekly&view=wealth');
  await page.getByRole('button', { name: '自定义看板' }).click();
  const config = page.getByRole('dialog');
  await config.getByRole('button', { name: '市场行情' }).click();
  await config.getByRole('button', { name: /保存选择/ }).click();
  await expect(page).toHaveURL('/?period=weekly');
  await expect(summary).toHaveCount(0);
});

test('compares assets and debts using saved valuations, even when current FX is unavailable', async ({ page }) => {
  const third = { ...point, id: 'd'.repeat(32), recordedAt: '2026-11-30T19:15:00Z',
    assets: 13234.56, liabilities: 2256.78, netWorth: 10977.78 };
  await overview(page, () => ({ version, history: [...history, third], current: {
    ...current, totals: null, items: [{ ...cash, value: null, excluded: 'missing_fx' }] } }));
  await page.setViewportSize({ width: 390, height: 844 });
  await page.goto('/wealth#wealth-history');
  const change = page.getByRole('group', { name: '净资产变动明细' });
  await expect(change).toContainText('资产增加+234.56');
  await expect(change).toContainText('负债增加−256.78');
  await expect(change).toContainText('净变动−22.22');
  const start = page.getByRole('combobox', { name: '对比起点' });
  const end = page.getByRole('combobox', { name: '对比终点' });
  await expect(end.getByRole('option', { name: '当前估值' })).toHaveCount(0);
  await start.selectOption(history[0].id);
  await expect(change).toContainText('净变动+977.78');
  await end.selectOption(history[1].id);
  await expect(change).toContainText('负债不变0.00');
  await expect(change).toContainText('净变动+1,000.00');
  await expect(start.getByRole('option')).toHaveCount(1);
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true);
  await page.getByRole('button', { name: '隐藏净资产金额' }).click();
  await expect(change).toHaveCount(0);
  await expect(start).toHaveCount(0);
});

test('downloads only the selected assets and keeps historical values, debt signs and exclusions intact', async ({ page }) => {
  const extra: WealthLine = { ...cash, id: '3'.repeat(32), name: '=账户, "美元"', amount: 120, currency: 'USD', value: 852 };
  const pending: WealthLine = { ...cash, id: 'CRYPTO:BTC-USDT', name: 'BTC-USDT', category: 'crypto',
    source: 'okx', currency: 'USDT', amount: 31.04, value: null, excluded: 'unsupported_currency' };
  await overview(page, () => ({ version, history, current: { ...current, items: [debt, extra, pending],
    totals: null, rates: [{ quote: 'CNY', rate: 7.1, day: '2026-11-25', source: 'demo' }] } }));
  await page.route(`**${path}/snapshots/${point.id}`, route => route.fulfill({ json: {
    id: point.id, recordedAt: point.recordedAt, valuation: { ...current, items: [{ ...cash, amount: 13000, value: 13000 },
      { ...debt, amount: 2000, value: 2000 }], totals: point },
  } }));
  const read = async (label: string, file: string) => {
    const download = page.waitForEvent('download');
    await page.getByRole('button', { name: label, exact: true }).click();
    const csv = await download;
    expect(csv.suggestedFilename()).toBe('richman-' + file + '-CNY.csv');
    return readFile(await csv.path(), 'utf8');
  };
  await page.setViewportSize({ width: 320, height: 740 });
  await page.goto('/wealth');
  const all = await read('导出 3 项 CSV', 'assets');
  expect(all).toContain('\ufeff名称,类别,原币金额,原币,折合净值');
  expect(all).toContain(`"'=账户, ""美元""",活期与现金,120,USD,852,CNY,已计入`);
  expect(all).toContain('USD/CNY 7.1 · 2026-11-25 · 本地样例');
  expect(all).toContain('"BTC-USDT",加密货币,31.04,USDT,,CNY,暂不折算此币种');
  await page.getByRole('group', { name: '资产筛选' }).getByRole('button', { name: '负债' }).click();
  const filtered = await read('导出 1 项 CSV', 'assets');
  expect(filtered).toContain('"信用卡待还",负债,2200.45,CNY,-2200.45,CNY');
  expect(filtered).not.toContain('账户');
  expect(filtered).not.toContain('USDT');
  const daily = await read('导出全部 2 个记录日 CSV', 'net-worth');
  expect(daily).toContain('2026-11-29T17:00:00Z,CNY,13000,2000,11000,本地样例');
  expect(daily).not.toContain('2200.45');
  await page.getByRole('button', { name: /2026-11-29.*11,000/ }).click();
  const frozen = await read('导出快照明细 CSV', 'snapshot-2026-11-29');
  expect(frozen).toContain('"信用卡待还",负债,2000,CNY,-2000,CNY');
  expect(frozen).toContain('2026-11-29T17:00:00Z,本地样例');
  await page.getByRole('dialog').press('Escape');
  await page.getByRole('button', { name: '隐藏净资产金额' }).click();
  await expect(page.getByRole('button', { name: /导出.*CSV/ })).toHaveCount(0);
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true);
});

test('masking in a second tab closes a balance editor without saving or reopening it', async ({ context, page }) => {
  const other = await context.newPage();
  let writes = 0;
  for (const tab of [page, other]) {
    await overview(tab, () => ({ version, current, history: [] }));
    await tab.route(`**${path}/balances**`, route => { writes++; return route.abort(); });
    await tab.goto('/wealth');
  }
  await page.getByRole('button', { name: '编辑 日常备用金' }).click();
  const dialog = page.getByRole('dialog', { name: '编辑余额' });
  await expect(dialog.getByLabel('当前余额')).toHaveValue('16800.45');
  await other.getByRole('button', { name: '隐藏净资产金额' }).click();
  await expect(dialog).toHaveCount(0);
  await expect(page.getByRole('button', { name: '添加余额' })).toBeDisabled();
  await expect(page.getByRole('main')).not.toContainText('16,800.45');
  await other.getByRole('button', { name: '显示净资产金额' }).click();
  await expect(page.getByRole('button', { name: '添加余额' })).toBeEnabled();
  await expect(dialog).toHaveCount(0);
  await expect(page.getByRole('main')).toContainText('16,800.45');
  expect(writes).toBe(0);
  await other.close();
});
