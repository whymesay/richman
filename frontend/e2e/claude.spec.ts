import { createHash } from 'node:crypto';
import { readFile } from 'node:fs/promises';
import { expect, test } from '@playwright/test';
import type { Page } from '@playwright/test';
import type { ClaudeResult, PublicFact, ResearchPreview } from '../src/research/claude/contract';

const stamp = '2026-10-29T12:00:00Z';
const model = 'local/example-model';
const reading = { text: '观察当期变化。', refs: ['E1'] };
const result: ClaudeResult = {
  id: '12345', createdAt: stamp, model, estimatedUsd: 0.025, inputTokens: 124, outputTokens: 60, cached: false,
  reading: { observation: reading, counterpoint: { ...reading, text: '还需核对样本。' }, nextCheck: reading },
};
const fact = (year: string, value: number): PublicFact => ({
  source: 'microsoft_ir', url: 'https://www.microsoft.com/', basis: '微软公告 · 单季 · 未审计',
  date: year + '-09-30', start: year + '-07-01', filed: '2026-10-28', label: '营业收入', value, unit: 'USD',
});
const route = '/workspace/claude?focus=quality&instrument=XNAS%3AMSFT';

function preview(): ResearchPreview {
  return {
    packet: { focus: 'quality', subject: 'XNAS:MSFT', facts: [fact('2026', 111000000), fact('2025', 100000000)], demo: false },
    monthlyHistory: null, appleCash: null, meetingWindows: null, etfHistory: null, reserveHistory: null, rateFetchedAt: null, realRateHistory: null, rateHistory: null, flowHistory: null, positionHistory: null, positionWindows: null,
    provider: 'microsoft_ir', packetId: 'a'.repeat(64), refreshId: 'c'.repeat(64),
    prompt: 'visible public data', instructions: '仅使用证据',
    question: '分析营收', promptBytes: 210, companies: ['XNAS:MSFT'], feedState: 'ok', fetchedAt: stamp,
    nextAttempt: null, checkedAt: stamp, previousSync: null, refreshable: true, eligible: true, notices: [], cached: null, related: [],
    publicUsage: { ledgerValid: true, dailyLimit: 24, requestsToday: 4, requestsThisMonth: 14, monthlyLimit: null, pendingThisMonth: 0, remaining: 20, pendingRequests: 0, sourceRequestsToday: 1, bodyBytesToday: 1234, minRequests: 1, maxRequests: 2 },
    budget: { ledgerValid: true, month: null, enabled: true, configured: true, installed: true, callsToday: 0, successesToday: 0,
      failedToday: 0, pendingToday: 0, reservedUsd: 0, estimatedTodayUsd: 0, unpricedToday: 0,
      dailyLimitUsd: .5, callLimitUsd: .1, model, profile: 'local_gateway' },
  };
}

async function intercept(page: Page, stale = false) {
  const view = preview();
  const sent: unknown[] = [];
  await page.route('**/api/v1/research/claude/**', async request => {
    const url = new URL(request.request().url());
    if (url.pathname.endsWith('/analyze')) {
      expect(request.request().headers()['x-richman-action']).toBe('research');
      sent.push(request.request().postDataJSON());
      if (stale) {
        view.packetId = 'b'.repeat(64);
        return request.fulfill({ status: 409, json: { detail: 'claude_packet_changed' } });
      }
      view.cached = { ...result, cached: true };
      view.budget.callsToday++;
      view.budget.successesToday++;
      view.budget.estimatedTodayUsd = .025;
      view.budget.reservedUsd = .1;
      return request.fulfill({ json: result });
    }
    if (url.pathname.endsWith('/history')) return request.fulfill({ json: [] });
    if (url.pathname.endsWith('/history/12345')) return request.fulfill({ json: { packet: view.packet, result } });
    return request.fulfill({ json: view });
  });
  return { sent, view };
}

test('opens complete related paragraphs with two independent citation maps without spending', async ({ page }) => {
  await page.setViewportSize({ width: 320, height: 840 });
  const { view, sent } = await intercept(page);
  view.related = [{ id: '12345', focus: 'cash', createdAt: stamp, model: 'older/actual-model',
    claims: [{ part: 'counterpoint', original: { text: '还需核对原指标。', refs: ['E7'] }, currentRefs: ['E2'] }] }];
  await page.goto(route + '#related');
  const panel = page.locator('#related');
  await expect(panel.getByText('还需核对原指标。')).toBeVisible();
  await expect(panel).toContainText('实际模型 older/actual-model');
  await expect(panel.getByRole('link', { name: '原 E7' })).toHaveAttribute('href', '/workspace/claude/12345#fact-E7');
  await expect(panel.getByRole('link', { name: '本页 E2' })).toHaveAttribute('href', '#fact-E2');
  await panel.getByText('核对本段 1 条依据').click();
  await expect(panel.getByText('1 亿美元')).toBeVisible();
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true);
  expect(sent).toEqual([]);
});

test('a stale manual sync posts only the previewed source version and rereads without retrying', async ({ page }) => {
  const { view, sent } = await intercept(page);
  const posts: unknown[] = [];
  await page.route('**/api/v1/research/claude/refresh', async request => {
    posts.push(request.request().postDataJSON());
    view.refreshable = false;
    view.refreshId = null;
    return request.fulfill({ status: 409, json: { detail: 'claude_source_changed' } });
  });
  await page.goto(route);
  const button = page.getByRole('button', { name: '同步微软公告' });
  await button.click();
  await expect(page.getByText(/本次没有发起下载/)).toBeVisible();
  await expect(button).toBeDisabled();
  expect(posts).toEqual([{ focus: 'quality', instrument: 'XNAS:MSFT', refreshId: 'c'.repeat(64) }]);
  expect(sent).toEqual([]);
});

test('demo opens from workspace and cannot submit or refresh real data', async ({ page }) => {
  await page.goto('/workspace');
  await page.getByRole('link', { name: 'Claude 公开数据研判' }).click();
  const main = page.getByRole('main');
  await expect(main).toContainText('离线样例不会读取正式归档或调用模型');
  await expect(main.getByText(/数据源与同步用量/)).toHaveCount(0);
  await main.getByRole('button', { name: '通胀与就业' }).click();
  await expect(page).toHaveURL(/focus=inflation/);
  await expect(main.getByRole('button', { name: /生成一次研判|同步月度数据/ })).toHaveCount(0);
});

test('reads source clocks on demand and links to the cached issuer without spending data or model quota', async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 844 });
  const { sent, view } = await intercept(page);
  view.publicUsage.pendingRequests = 1;
  view.publicUsage.pendingThisMonth = 1;
  view.publicUsage.monthlyLimit = 18;
  view.publicUsage.remaining = 3;
  let reads = 0;
  await page.route('**/api/v1/research/claude/sources', async route => {
    reads++;
    expect(route.request().method()).toBe('GET');
    return route.fulfill({ json: [
      { provider: 'micron_ir', focus: 'quality', subject: 'XNAS:MU', state: 'ok', availability: 'cooldown',
        fetchedAt: stamp, checkedAt: stamp, nextAttempt: '2026-10-30T12:00:00Z', latestDates: ['2026-09-03'],
        minRequests: 2, maxRequests: 2, requestsToday: 2, bodyBytesToday: 4096 },
    ] });
  });
  await page.goto(route);
  const main = page.getByRole('main');
  await expect(main).toContainText('完成同步预计 1–2 次数据请求');
  expect(reads).toBe(0);
  await expect(main).toContainText('在途公告另预留');
  await expect(main).toContainText('本月公开数据请求14 / 18 次');
  await main.getByText('数据源与同步用量 · 今日剩余 3 次请求').click();
  const table = main.getByRole('table', { name: '公开数据源与同步用量' });
  await expect(table).toContainText('2026-09-03');
  await expect(table).toContainText('2 次 / 4.0 KiB');
  await expect(table).toContainText('冷却中');
  await expect(table.getByRole('link', { name: '美光公告' })).toHaveAttribute('href', /focus=quality&instrument=XNAS%3AMU/);
  expect(reads).toBe(1);
  expect(sent).toHaveLength(0);
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true);
});

test('mobile reviews the exact payload, consents once, then reopens a frozen reading for free', async ({ page }) => {
  const { sent } = await intercept(page);
  await page.setViewportSize({ width: 390, height: 844 });
  await page.goto(route);
  const main = page.getByRole('main');
  await expect(main.getByRole('table', { name: /单季财报对比/ })).toContainText('+11%');
  await main.getByText('查看完整研究提示词').click();
  await expect(main).toContainText('visible public data');
  const send = main.getByRole('button', { name: '生成一次研判' });
  await expect(send).toBeDisabled();
  await main.getByRole('checkbox').check();
  expect(sent).toEqual([]);
  await send.click();
  await expect(main).toContainText('本次生成');
  expect(sent).toEqual([{ focus: 'quality', instrument: 'XNAS:MSFT', packetId: 'a'.repeat(64) }]);
  await expect(send).toHaveCount(0);
  await page.reload();
  await expect(main).toContainText('已复用 · 无新调用');
  await expect(main).toContainText('$0.025');
  await main.getByRole('link', { name: '打开留档' }).click();
  await expect(main).toContainText('原始归档');
  await main.getByText('核对本段 1 条依据').first().click();
  await expect(main.locator('.claude-citations').first()).toContainText('1.11 亿美元');
  await expect(main.locator('.claude-citations').first()).toContainText('2026-07-01 至 2026-09-30');
  for (const format of ['研判 TXT', '证据 CSV']) {
    const download = page.waitForEvent('download');
    await main.getByRole('button', { name: '导出' + format }).click();
    const file = await download;
    const text = await readFile(await file.path(), 'utf8');
    expect(text).toContain('111000000');
    expect(text).toContain('https://www.microsoft.com/');
    expect(text).not.toContain('visible public data');
    if (format.endsWith('TXT')) {
      expect(text).toContain(model);
      expect(text).toContain('依据  E1');
      expect(text).toContain(result.reading.counterpoint.text);
    } else {
      expect(text).toContain('观测日');
      expect(text).not.toContain(model);
    }
  }
  await main.getByRole('link', { name: '查阅证据 E1' }).first().click();
  await expect(page).toHaveURL(/#fact-E1$/);
  await expect(main.locator('#fact-E1')).toBeInViewport();
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true);
  expect(sent).toHaveLength(1);
});

test('changed evidence clears consent and exhausted budget prevents another request', async ({ page }) => {
  const { sent, view } = await intercept(page, true);
  await page.goto(route);
  const main = page.getByRole('main');
  await main.getByRole('checkbox').check();
  await main.getByRole('button', { name: '生成一次研判' }).click();
  await expect(main).toContainText('数据、网关、模型或预算已变化');
  await expect(main.getByRole('checkbox')).not.toBeChecked();
  view.budget.reservedUsd = .5;
  await main.getByRole('button', { name: '重读本地数据' }).click();
  await expect(main).toContainText('今日剩余额度不足');
  await expect(main.getByRole('checkbox')).toHaveCount(0);
  expect(sent).toHaveLength(1);
});

test('switches futures position charts locally and keeps contract direction', async ({ page }) => {
  const { sent, view } = await intercept(page);
  view.provider = 'cftc';
  view.packet = { subject: '金融期货持仓', focus: 'positions', facts: [], demo: false };
  view.eligible = false;
  view.positionHistory = ['标普 500 E-mini', '比特币'].map((name, i) => ({
    name, contractCode: String(i), breaks: [], observations: [
      { date: '2026-12-01', openInterest: 100, managers: 35, leveraged: -35 },
      { date: '2026-12-08', openInterest: 100, managers: 30 + i, leveraged: -40 - i },
    ],
  }));
  await page.goto('/workspace/claude?focus=positions');
  const main = page.getByRole('main');
  await expect(main).toContainText('资管机构 30.00%');
  await main.getByRole('button', { name: '比特币' }).click();
  await expect(main).toContainText('杠杆资金 -41.00%');
  await main.getByText('查看 2 期持仓明细').click();
  await expect(main.getByRole('table', { name: '比特币各期合约张数' })).toContainText('-41');
  expect(sent).toEqual([]);
});

test('splits CFTC share changes and exports gaps as missing without changing evidence', async ({ page }) => {
  const { sent, view } = await intercept(page);
  view.provider = 'cftc';
  view.packet = { subject: '金融期货持仓', focus: 'positions', facts: [], demo: false };
  view.positionHistory = [{
    name: '十年期', contractCode: '043602', breaks: ['2026-12-16'], observations: [
      { date: '2026-12-01', openInterest: 100, managers: 40, leveraged: -40,
        sides: { managersLong: 55, managersShort: 15, leveragedLong: 25, leveragedShort: 65 } },
      { date: '2026-12-08', openInterest: 200, managers: 60, leveraged: -60,
        sides: { managersLong: 80, managersShort: 20, leveragedLong: 10, leveragedShort: 70 } },
      { date: '2026-12-16', openInterest: 180, managers: 30, leveraged: -12 },
    ],
  }];
  await page.setViewportSize({ width: 320, height: 850 });
  await page.goto('/workspace/claude?focus=positions');
  const main = page.getByRole('main');
  await main.getByText('拆解净仓占比变化 · 十年期').click();
  await expect(main).toContainText('暂停该区间拆解');
  await main.getByRole('button', { name: '张数与占比反向 1' }).click();
  await expect(main.getByLabel('持仓报告区间')).toHaveValue('2026-12-08');
  await expect(main).toContainText('杠杆资金净仓张数与占比方向相反');
  const sides = main.getByRole('table', { name: '十年期多空持仓变化' });
  await expect(sides.locator('tbody tr').last().locator('td')).toHaveText(['-15', '+5', '-20', '多减空增']);
  const table = main.getByRole('table', { name: '十年期净仓占比变化分解' });
  await expect(table.locator('tbody tr').first().locator('td')).toHaveText(['+20', '40.0000%', '30.0000%', '+15', '-25', '-10']);
  const file = page.waitForEvent('download');
  await main.getByRole('button', { name: '导出全部区间 CSV' }).click();
  const csv = await readFile(await (await file).path(), 'utf-8');
  expect(csv).toContain('不可比",,,,,,,,');
  expect(csv).toContain(',-15,5,"多减空增"');
  expect(csv).toContain('"043602"');
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true);
  expect(sent).toEqual([]);
});

test('compares matched periods locally and distinguishes a rollover from a revision', async ({ page }) => {
  const { sent, view } = await intercept(page);
  await page.route('**/api/v1/research/claude/history', r => r.fulfill({ json: [{
    id: 'old', createdAt: stamp, model, estimatedUsd: .023, focus: 'quality', subject: view.packet.subject,
  }] }));
  await page.route('**/api/v1/research/claude/history/old', r => r.fulfill({ json: {
    result: { ...result, id: 'old' },
    packet: { ...view.packet, facts: [fact('2025', 99500000), fact('2024', 80000000)] },
  } }));
  await page.goto(route);
  const main = page.getByRole('main');
  await expect(main).toContainText('同期间数值变化 1 项');
  await main.getByText('跟进留档的核查项 · 1 / 1 项有新一期').click();
  const follow = main.getByRole('table', { name: '留档核查项的后续观测' });
  await expect(follow).toContainText('2025-09-30');
  await expect(follow).toContainText('2026-09-30');
  await main.getByText('核对 3 项变化').click();
  const changes = main.getByRole('table', { name: '两次研判证据变化' });
  await expect(changes).toContainText('本次新增');
  await expect(changes).toContainText('本次未列');
  await changes.getByRole('link', { name: '99,500,000 USD' }).click();
  await expect(page).toHaveURL(/old#fact-E1$/);
  await expect(main.locator('#fact-E1')).toBeInViewport();
  expect(sent).toEqual([]);
});

test('TIC distinguishes flows from valuation and converts millions to hundreds of millions locally', async ({ page }) => {
  const { sent, view } = await intercept(page);
  view.provider = 'tic';
  view.packet = { subject: '美国跨境证券资金', focus: 'flows', facts: [], demo: false };
  view.eligible = false;
  view.flowHistory = ['10', '09', '08'].map((month, i) => ({
    month: '2026-' + month + '-01', segments: [],
    categories: [
      { name: '合计', netPurchases: 10000, holdings: 99000, valuationChange: -12 },
      { name: '美国股票', netPurchases: i ? 500 : -250, holdings: 27000, valuationChange: -3000 },
    ],
  }));
  await page.setViewportSize({ width: 390, height: 844 });
  await page.goto('/workspace/claude?focus=flows');
  const main = page.getByRole('main');
  const table = main.getByRole('table', { name: /美国长期证券境外买卖/ });
  await expect(table).toContainText('-2.50');
  await expect(table).toContainText('+7.50');
  await expect(table).toContainText('-30.00');
  await main.getByLabel('月度净买入').selectOption('1');
  await expect(main.getByRole('list', { name: /美国股票近月/ })).toContainText('+5.00');
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true);
  expect(sent).toEqual([]);
});

test('issuer statements keep quarter and year, gross capex and adjusted cash flow distinct', async ({ page }) => {
  const { sent, view } = await intercept(page);
  view.provider = 'apple_ir';
  view.companies = ['XNAS:AAPL', 'XNAS:MU'];
  view.packet.subject = 'XNAS:AAPL';
  const quarter = { ...fact('2026', 20000000), basis: '苹果公告 · 单季 · 未审计', start: null, source: 'apple_ir' };
  const annual = { ...quarter, basis: '苹果公告 · 全年 · 未审计', value: 80000000 };
  view.packet.facts = [quarter, annual, { ...annual, label: '经营现金流', value: 44000000 }];
  await page.goto(route.replace('MSFT', 'AAPL'));
  const main = page.getByRole('main');
  await expect(main.getByRole('button', { name: '同步苹果财报' })).toBeVisible();
  const highlights = main.getByRole('group', { name: '关键公开数据' });
  await expect(highlights).toContainText('单季收入');
  await expect(highlights).not.toContainText('全年');
  await expect(highlights.getByRole('link', { name: /单季收入/ })).toHaveAttribute('href', '#fact-E1');
  const quarterTable = main.getByRole('table', { name: /单季财报对比/ });
  await expect(quarterTable).toContainText('20');
  await expect(quarterTable).not.toContainText('经营现金流');
  await expect(main.getByRole('table', { name: /全年财报对比/ })).toContainText('经营现金流');
  view.packet.focus = 'cash';
  await main.getByRole('button', { name: '现金流与资本开支' }).click();
  await expect(highlights).toContainText('全年经营现金流');
  await expect(highlights).not.toContainText('单季');
  await expect(highlights.getByRole('link', { name: /全年经营现金流/ })).toHaveAttribute('href', '#fact-E3');
  view.packet.focus = 'quality';
  view.provider = 'micron_ir';
  view.packet.subject = 'XNAS:MU';
  view.packet.facts = [
    { ...quarter, basis: '美光公告 · 单季', source: 'micron_ir', label: '自由现金流（经营现金流减购置固定资产支出）' },
    { ...quarter, basis: '美光公告 · 单季 · 非 GAAP', source: 'micron_ir', label: '公司调整后自由现金流', value: 24000000 },
  ];
  await main.getByLabel('财报标的').selectOption('XNAS:MU');
  await expect(main.getByRole('button', { name: '同步美光公告' })).toBeVisible();
  await expect(quarterTable.getByRole('row', { name: /^自由现金流 / })).toContainText('20');
  await expect(quarterTable.getByRole('row', { name: /公司调整后自由现金流/ })).toContainText('24');
  await expect(main).toContainText('4 / 24 次');
  expect(sent).toEqual([]);
});

test('NVIDIA cash reconciliation keeps principal payments separate and uses the company definition', async ({ page }) => {
  const { view, sent } = await intercept(page);
  view.provider = 'nvidia_ir';
  view.companies = ['XNAS:NVDA'];
  const values = { 营业收入: 100, 净利润: 55, 经营现金流: 50, 购置固定资产和无形资产支出: 5,
    固定资产和无形资产本金偿付: 2, 公司披露自由现金流: 43 };
  view.packet = { subject: 'XNAS:NVDA', focus: 'cash', demo: false,
    facts: Object.entries(values).map(([label, value]) => ({
      ...fact('2026', value * 1e6), source: 'nvidia_ir', date: '2026-10-25', start: null,
      basis: label === '公司披露自由现金流' ? '英伟达公告 · 单季 · 非 GAAP' : '英伟达公告 · 单季', label,
    })) };
  await page.goto('/workspace/claude?focus=cash&instrument=XNAS%3ANVDA');
  const main = page.getByRole('main');
  await expect(main).toContainText('经营现金流 50 − 购置支出 5 − 本金偿付 2');
  const table = main.getByRole('table', { name: /单季财报对比/ });
  await expect(table).not.toContainText('购置固定资产支出');
  await expect(table.getByRole('row', { name: /公司口径自由现金流率/ })).toContainText('43.00%');
  await main.getByRole('button', { name: '核对证据与比率' }).click();
  await expect(table.getByRole('row', { name: /公司披露自由现金流 \/ 净利润/ })).toContainText('E6 / E2');
  expect(sent).toEqual([]);
});

test('stock, earnings calendar and macro links keep the selected research topic without calling a model', async ({ page }) => {
  const writes: string[] = [];
  page.on('request', request => {
    if (request.url().includes('/research/claude/') && request.method() !== 'GET') writes.push(request.url());
  });
  await page.goto('/stocks/XNAS%3AAAPL');
  await page.getByRole('link', { name: '查看 AAPL 财报对比' }).click();
  const main = page.getByRole('main');
  await expect(main.getByRole('combobox', { name: '财报标的' })).toHaveValue('XNAS:AAPL');
  await expect(main.getByRole('link', { name: '查看行情' })).toHaveAttribute('href', '/stocks/XNAS%3AAAPL');
  await main.getByRole('link', { name: '财报日历', exact: true }).click();
  await expect(main.getByRole('combobox', { name: '日历标的' })).toHaveValue('XNAS:AAPL');
  await main.getByRole('link', { name: '本公司财报对比' }).click();
  await expect(page).toHaveURL(/focus=quality&instrument=XNAS%3AAAPL/);
  await page.goto('/macro');
  await main.getByRole('link', { name: '通胀与就业研判' }).click();
  await expect(main.getByRole('button', { name: '通胀与就业' })).toHaveAttribute('aria-pressed', 'true');
  expect(writes).toEqual([]);
});

test('reviews and exports the previous public version before spending any model budget', async ({ page }) => {
  const { sent, view } = await intercept(page);
  view.checkedAt = '2026-11-01T10:00:00Z';
  view.previousSync = { fetchedAt: '2026-10-28T13:00:00Z', facts: [fact('2026', 110123456), fact('2025', 100000000)] };
  await page.setViewportSize({ width: 390, height: 844 });
  await page.goto(route);
  const main = page.getByRole('main');
  await expect(main).toContainText('已核验公告未更新');
  await expect(main).toContainText('同期间数值变化 1 项');
  await main.getByText('核对 1 项变化').click();
  const table = main.getByRole('table', { name: '两版公开数据变化' });
  await expect(table).toContainText('110,123,456 USD');
  await expect(table).toContainText('111,000,000 USD');
  const downloaded = page.waitForEvent('download');
  await main.getByRole('button', { name: '导出上一版 CSV' }).click();
  const csv = await readFile(await (await downloaded).path(), 'utf8');
  expect(csv).toContain('110123456');
  expect(csv).not.toContain('111000000');
  await expect(main.getByRole('checkbox')).not.toBeChecked();
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true);
  expect(sent).toHaveLength(0);
});

test('keeps topic titles intact and focuses the evidence, cost and consent headings without spending', async ({ page }) => {
  const { sent } = await intercept(page);
  await page.goto(route);
  const main = page.getByRole('main');
  const group = main.getByRole('group', { name: '研究方向', exact: true });
  const buttons = group.getByRole('button');
  await expect(buttons).toHaveCount(17);
  for (const width of [1366, 1301, 768, 390, 320]) {
    await page.setViewportSize({ width, height: 850 });
    const wrapped = await buttons.evaluateAll(controls => controls.filter(control => {
      const node = document.createRange();
      node.selectNodeContents(control);
      return control.clientWidth < 42 || control.scrollWidth > control.clientWidth + 1 ||
        new Set(Array.from(node.getClientRects(), r => r.top)).size > 1;
    }).map(control => control.getAttribute('aria-label')));
    expect(wrapped).toEqual([]);
  }
  const nav = main.getByRole('navigation', { name: '本页研判导航' });
  const requests: string[] = [];
  page.on('request', req => { if (req.url().includes('/api/')) requests.push(req.url()); });
  for (const [link, id] of [['证据表', 'evidence'], ['模型费用', 'costs'], ['核对输入', 'input']]) {
    await nav.getByRole('link', { name: new RegExp(link) }).click();
    await expect(main.locator('#claude-' + id)).toBeFocused();
  }
  await expect(main.getByRole('checkbox')).not.toBeChecked();
  expect(requests).toEqual([]);
  expect(sent).toEqual([]);
});

test('changes local yield spread intervals without changing the model input', async ({ page }) => {
  const { sent, view } = await intercept(page);
  view.provider = 'treasury';
  view.packet = { subject: '美国国债', focus: 'curve', facts: [], demo: false };
  view.eligible = false;
  view.rateHistory = Array.from({ length: 61 }, (_, i) => ({
    sessionDate: new Date(Date.UTC(2026, 7, 1 + i)).toISOString().slice(0, 10),
    twoYearPct: 4, tenYearPct: 3.8 + i * .01, threeMonthPct: null, fiveYearPct: null, thirtyYearPct: null,
  }));
  await page.goto('/workspace/claude');
  const main = page.getByRole('main');
  await expect(main).toContainText('最近 60 个观测间隔变化 +60 bp');
  await expect(main).toContainText('倒挂 20 / 61');
  await main.getByRole('button', { name: '近 20 期' }).click();
  await expect(main).toContainText('倒挂 0 / 21');
  await main.getByText('查看 21 日利差明细').click();
  await expect(main.getByRole('table', { name: '美债利差与收益率' })).toContainText('+40 bp');
  await main.getByText('查看完整研究提示词').click();
  await expect(main).toContainText(view.prompt);
  expect(sent).toEqual([]);
});

test('compares five tenors locally and does not fill missing intervals', async ({ page }) => {
  await page.setViewportSize({ width: 320, height: 820 });
  const { sent, view } = await intercept(page);
  view.provider = 'treasury';
  view.packet = { subject: '美国国债', focus: 'curve', facts: [], demo: false };
  view.rateHistory = Array.from({ length: 21 }, (_, i) => ({
    sessionDate: new Date(Date.UTC(2026, 7, 1 + i)).toISOString().slice(0, 10),
    threeMonthPct: i ? 4.1 : null, twoYearPct: 4, fiveYearPct: 4.25, tenYearPct: 4.05, thirtyYearPct: 4.1 + i * .01,
  }));
  await page.goto('/workspace/claude');
  const main = page.getByRole('main');
  await main.getByLabel('利差口径').selectOption('1');
  await expect(main).toContainText('暂停累计变化');
  await expect(main).toContainText('倒挂 20 / 20');
  await main.getByLabel('利差口径').selectOption('2');
  await expect(main).toContainText('最近 20 个观测间隔变化 +20 bp');
  await main.getByText('比较两日收益率曲线 · 5 个期限').click();
  const table = main.getByRole('table', { name: '期限收益率对照' });
  await expect(table).toContainText('—');
  await main.getByLabel('曲线基准日').selectOption('19');
  await expect(table).toContainText('+1 bp');
  await expect(table).not.toContainText('—');
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true);
  expect(sent).toEqual([]);
});

test('FOMC windows distinguish announcement dates from incomplete later observations', async ({ page }) => {
  const { view, sent } = await intercept(page);
  view.packet = { subject: '美联储议息窗口', focus: 'policy', facts: [], demo: false };
  view.provider = 'fomc';
  view.eligible = false;
  view.rateFetchedAt = stamp;
  view.meetingWindows = [
    { statementDate: '2026-12-09', statementUrl: 'https://www.federalreserve.gov/newsevents/pressreleases/monetary20261209a.htm',
      baseDate: '2026-12-08', sameDay: { through: '2026-12-09', twoYearBp: -3, tenYearBp: 2, spreadBp: 5, realTenYearBp: null, compensationBp: null },
      afterFive: null, followingFive: null, decision: null, decisionRefreshable: true, decisionRetryAt: null },
    { statementDate: '2026-10-28', statementUrl: 'https://www.federalreserve.gov/newsevents/pressreleases/monetary20261028a.htm',
      baseDate: '2026-10-27', sameDay: { through: '2026-10-28', twoYearBp: 2, tenYearBp: 3, spreadBp: 1, realTenYearBp: 1, compensationBp: 2 },
      afterFive: { through: '2026-11-04', twoYearBp: 3, tenYearBp: 1, spreadBp: -2, realTenYearBp: 4, compensationBp: -3 },
      followingFive: { through: '2026-11-04', twoYearBp: 1, tenYearBp: -2, spreadBp: -3, realTenYearBp: 3, compensationBp: -5 },
      decision: { dateOfStatement: '2026-10-28', lowerBp: 375, upperBp: 400, changeBp: 0 },
      decisionRefreshable: false, decisionRetryAt: null },
  ];
  await page.goto('/workspace/claude?focus=policy');
  const main = page.getByRole('main');
  const table = main.getByRole('table', { name: '议息声明窗口的美债收益率及期限利差变化' });
  await expect(table).toContainText('+5 bp');
  await expect(table.getByRole('link', { name: /2026-12-09/ })).toHaveAttribute('href', view.meetingWindows[0].statementUrl);
  await main.getByRole('button', { name: '后续第 5 次观测' }).click();
  await expect(table).toContainText('观测不足');
  await expect(table).toContainText('-2 bp');
  await expect(main).toContainText('已配对 1 / 2 次');
  await expect(table).toContainText('维持不变');
  await expect(table).toContainText('3.75% – 4.00%');
  await main.getByRole('button', { name: '仅看随后五次' }).click();
  await expect(table).toContainText('2026-10-28 → 2026-11-04');
  await expect(table).toContainText('-5 bp');
  const file = page.waitForEvent('download');
  await main.getByRole('button', { name: '导出窗口 CSV' }).click();
  const csv = await readFile(await (await file).path(), 'utf8');
  expect(csv).toContain('"2026-10-28",0,"2026-10-28","2026-11-04",1,-2,-3,3,-5');
  expect(csv).toContain('"2026-12-09",,"2026-12-09",,,,,,,');
  expect(sent).toEqual([]);
  await page.route('**/api/v1/research/claude/decision', async route => {
    expect(route.request().postDataJSON()).toEqual({ statementDate: '2026-12-09' });
    Object.assign(view.meetingWindows![0], {
      decision: { dateOfStatement: '2026-12-09', lowerBp: 400, upperBp: 425, changeBp: 25 },
      decisionRefreshable: false,
    });
    await route.fulfill({ json: view });
  });
  await table.getByRole('button', { name: /提取 2026-12-09/ }).click();
  await expect(table).toContainText('4.00% – 4.25%');
  await expect(table.getByRole('button')).toHaveCount(0);
  expect(sent).toEqual([]);
});

test('reconciles the free cash flow change with capex and follows ratio operands to the source rows', async ({ page }) => {
  const { view, sent } = await intercept(page);
  const entries = ['净利润', '经营现金流', '购置固定资产支出', '自由现金流（经营现金流减购置固定资产支出）'];
  const period = (year: string, numbers: number[]) => numbers.map((n, index) => ({
    ...fact(year, n * 1000000), label: entries[index],
  }));
  view.packet.facts = [...period('2026', [40, 50, 20, 30]), ...period('2025', [20, 25, 10, 15])];
  await page.goto(route);
  const main = page.getByRole('main');
  await expect(main).toContainText('自由现金流同比增减 +15 百万美元');
  await expect(main).toContainText('购置固定资产支出变化贡献 -10');
  const conversion = main.getByRole('row', { name: /自由现金流 \/ 净利润/ });
  await expect(conversion).toContainText('75.00%');
  await main.getByRole('button', { name: '核对证据与比率' }).click();
  await expect(conversion).toContainText('E4 / E1');
  await expect(conversion).toContainText('E8 / E5');
  await conversion.getByRole('link', { name: 'E8' }).click();
  await expect(main.locator('#fact-E8')).toBeInViewport();
  expect(sent).toEqual([]);
});

test('monthly cap blocks new runs and exports local aggregate costs without report contents', async ({ page }) => {
  const { view, sent } = await intercept(page);
  view.budget.month = {
    month: '2026-11', limitUsd: .2, estimatedUsd: .024, reservedUsd: .2,
    days: [
      { day: '2026-11-02', calls: 1, requests: 4, successes: 0, bytesRead: 831, unpriced: 1, reservedUsd: .1, estimatedUsd: 0 },
      { day: '2026-11-01', calls: 1, requests: 3, successes: 1, bytesRead: 325, unpriced: 0, reservedUsd: .1, estimatedUsd: .024 },
    ],
  };
  await page.setViewportSize({ width: 390, height: 844 });
  await page.goto(route);
  const main = page.getByRole('main');
  await expect(main).toContainText('本月剩余额度不足');
  await expect(main.getByRole('checkbox')).toHaveCount(0);
  await main.getByText('2026-11 用量 · 数据 7 次 · 模型 2 次').click();
  await expect(main.getByRole('table', { name: /本月公开研判用量/ })).toContainText('$0.024');
  const downloaded = page.waitForEvent('download');
  await main.getByRole('button', { name: '导出本月用量 CSV' }).click();
  const csv = await readFile(await (await downloaded).path(), 'utf8');
  expect(csv).toContain('"2026-11-01",3,325,1,1,0,0.1,0.024');
  expect(csv).not.toContain('XNAS:MSFT');
  expect(csv).not.toContain(view.prompt);
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true);
  expect(sent).toHaveLength(0);
});

test('TIC selection reconciles balances without bridging gaps or changing the public prompt', async ({ page }) => {
  const { view, sent } = await intercept(page);
  view.packet = { subject: '美国跨境证券资金', focus: 'flows', facts: [], demo: false };
  view.provider = 'tic';
  view.eligible = false;
  view.flowHistory = ['10', '09', '08', '07'].map((month, i) => ({
    month: '2026-' + month + '-01',
    categories: [{ name: '合计', netPurchases: 5500, holdings: 30100, valuationChange: 600 }],
    segments: i === 2 ? [] : [{ code: '42609', name: '日本', categories: [
      { name: '合计', netPurchases: 1100, holdings: 15000 - i * 1000, valuationChange: -300 },
    ] }],
  }));
  await page.goto('/workspace/claude?focus=flows');
  const main = page.getByRole('main');
  await main.getByLabel('统计范围').selectOption('42609');
  const table = main.getByRole('table', { name: /日本美国长期证券境外买卖/ });
  await expect(table).toContainText('+11.00');
  await expect(table).toContainText('—');
  await main.getByText(/核对持仓余额变化/).click();
  const balances = main.getByRole('table', { name: /持仓余额与交易/ });
  await expect(balances.getByRole('row', { name: /2026-10/ })).toContainText('+2.00');
  await expect(balances.getByRole('row', { name: /2026-09/ })).toContainText('—');
  await main.getByText('查看完整研究提示词').click();
  await expect(main).toContainText(view.prompt);
  const download = page.waitForEvent('download');
  await main.getByRole('button', { name: '导出月度明细 CSV' }).click();
  const csv = await readFile(await (await download).path(), 'utf8');
  expect(csv).toContain('"日本","合计","2026-10",15000,1000,1100,-300,200');
  expect(csv).toContain('"日本","合计","2026-08",,,,,');
  expect(sent).toEqual([]);
});

test('matches rates to futures report dates without changing consent or fetching new observations', async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 844 });
  const { sent, view } = await intercept(page);
  view.provider = 'cftc';
  view.packet = { subject: '美债收益率与期货净仓', focus: 'positionRates', facts: [], demo: false };
  const base = { openInterestChange: 1234, managersChange: 24, managersSharePp: -.12,
    leveragedChange: -250, leveragedSharePp: -.01 };
  view.positionWindows = [
    { ...base, start: '2026-12-14', end: '2026-12-16', tenYearBp: 2 },
    { ...base, start: '2026-12-08', end: '2026-12-14', tenYearBp: null },
  ];
  const traffic: string[] = [];
  page.on('request', req => { if (req.url().includes('/api/')) traffic.push(req.url()); });
  await page.goto('/workspace/claude?focus=positionRates');
  const main = page.getByRole('main');
  await expect(main).toContainText('同日配对 1 / 2');
  await expect(main).toContainText('资管机构净仓张数与占比变化方向相反');
  const range = main.getByRole('slider', { name: '逐期对照美债与期货净仓' });
  await expect(range).toHaveAttribute('aria-valuetext', /2026-12-16/);
  const requests = traffic.length;
  await range.press('Home');
  await expect(range).toHaveAttribute('aria-valuetext', /2026-12-08/);
  await main.getByText('核对 2 期变化').click();
  const table = main.getByRole('table', { name: '十年期国债及期货净仓变化' });
  await expect(table).toContainText('缺观测');
  await expect(table).toContainText('+2 bp');
  await expect(table).toContainText('-0.12 百分点');
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true);
  expect(traffic).toHaveLength(requests);
  expect(sent).toEqual([]);
});

test('reviews the attribution operands locally and reopens the same bridge from a frozen report', async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 844 });
  const { view, sent } = await intercept(page);
  view.provider = 'local';
  view.refreshable = false;
  view.publicUsage.minRequests = view.publicUsage.maxRequests = 0;
  const block = (symbol: string) => [
    '营业收入', '毛利润', '营业利润', '营业收入', '毛利润', '营业利润',
    '收入规模贡献', '毛利率贡献', '费用率贡献', '营业利润同比增减',
  ].map((label, i) => ({
    ...fact(i < 3 ? '2025' : '2026', 1e6 * [100, 60, 30, 120, 78, 48, 6, 6, 6, 18][i]),
    label: symbol + ' · ' + label, source: symbol === 'MU' ? 'micron_ir' : 'apple_ir',
  }));
  view.packet = { subject: '单季营业利润分解', focus: 'profitBridge', demo: false, facts: [...block('AAPL'), ...block('MU')] };
  await page.goto('/workspace/claude?focus=profitBridge');
  const main = page.getByRole('main');
  await expect(main.getByRole('button', { name: /^同步/ })).toHaveCount(0);
  await expect(main.getByRole('table', { name: '各公司营业利润单季同比变化' })).toContainText('+18');
  await main.getByRole('button', { name: 'MU', exact: true }).click();
  const table = main.getByRole('table', { name: 'MU 单季分解原始金额' });
  await expect(table).toContainText('+10 pp');
  await expect(table.getByRole('link', { name: /证据 E16$/ })).toHaveAttribute('href', '#fact-E16');
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true);
  await page.goto('/workspace/claude/12345');
  await expect(main.getByRole('table', { name: 'AAPL 单季分解原始金额' })).toContainText('+20%');
  expect(sent).toEqual([]);
});

test('finds the last issuer reading beyond the global page and selects an older comparison for free', async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 844 });
  const { sent, view } = await intercept(page);
  const row = { createdAt: stamp, model, estimatedUsd: .023, focus: 'quality', subject: view.packet.subject };
  await page.route(/\/claude\/history(\?.*)?$/, request => {
    const params = new URL(request.request().url()).searchParams;
    if (!params.has('focus')) return request.fulfill({ json: Array.from({ length: 30 }, (_, i) =>
      ({ ...row, id: 'other' + i, subject: 'XNAS:MU' })) });
    expect(params.get('instrument')).toBe('XNAS:MSFT');
    if (params.get('limit') === '1') return request.fulfill({ json: [{ ...row, id: 'latest' }] });
    return request.fulfill({ json: [{ ...row, id: 'latest' }, { ...row, id: 'older' }] });
  });
  await page.route(/\/claude\/history\/(latest|older)$/, request => {
    const id = request.request().url().split('/').pop()!;
    return request.fulfill({ json: {
      result: { ...result, id },
      packet: { ...view.packet, facts: [fact('2026', id === 'latest' ? 105000000 : 97000000)] },
    } });
  });
  await page.goto(route);
  const main = page.getByRole('main');
  await expect(main.getByRole('link', { name: '打开上次留档' })).toHaveAttribute('href', /latest$/);
  await main.getByRole('link', { name: '只看当前主题' }).click();
  await expect(page).toHaveURL(/archive=topic#claude-history/);
  await main.getByRole('link', { name: '对照当前证据' }).last().click();
  await expect(page).toHaveURL(/compare=older#claude-comparison/);
  await expect(main.getByRole('link', { name: '打开指定留档' })).toHaveAttribute('href', /older$/);
  await main.getByText('核对 2 项变化').click();
  await expect(main.getByRole('table', { name: '两次研判证据变化' })).toContainText('97,000,000 USD');
  await main.getByRole('link', { name: '恢复默认对照' }).click();
  await expect(main.getByRole('link', { name: '打开上次留档' })).toHaveAttribute('href', /latest$/);
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true);
  expect(sent).toEqual([]);
});

test('mobile balance sheet distinguishes dates and signs and links directly to source evidence', async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 844 });
  const { sent, view } = await intercept(page);
  const labels = ['现金及现金等价物', '应收账款净额', '存货', '流动资产合计', '流动负债合计', '资产总计', '负债合计', '权益合计',
    '营运资金', '流动比率', '负债占资产比重', '应收与存货占流动资产比重'];
  view.packet.focus = 'balance';
  view.packet.facts = ['2026-09-30', '2026-06-30'].flatMap((date, i) => {
    const values = i === 0 ? [1, 2, 3, 8, 4, 10, 5, 5, 4, 2, 50, 62.5] : [3, 2, 2, 10, 12, 20, 14, 6, -2, 0.8333, 70, 40];
    return labels.map((label, index) => ({
      ...fact('2026', values[index] * (index < 9 ? 1e8 : 1)), label, date, start: null,
      basis: '微软公告 · 期末余额 · 未审计', unit: index < 9 ? 'USD' : index === 9 ? '倍' : '%',
    }));
  });
  await page.goto(route.replace('quality', 'balance'));
  const main = page.getByRole('main');
  await expect(main.getByRole('button', { name: '资产负债表' })).toHaveAttribute('aria-pressed', 'true');
  await expect(main).toContainText('两期相隔 92 天');
  await expect(main).toContainText('营运资金净变化 +6 亿美元');
  const table = main.getByRole('table', { name: '资产负债表两时点对照' });
  await expect(table).toContainText('-20 个百分点');
  await table.getByRole('link', { name: '-2 E21' }).click();
  await expect(main.locator('#fact-E21')).toBeInViewport();
  await expect(main.locator('#fact-E21')).toContainText('2026-06-30');
  await expect(main.locator('#fact-E21')).toContainText('营运资金');
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true);
  expect(sent).toEqual([]);
});

test('decomposes real yield changes with identical dates and exports all local points without sending them', async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 844 });
  const { sent, view } = await intercept(page);
  view.packet = { subject: '十年期美债利率分解', focus: 'realRates', facts: [], demo: false };
  view.provider = 'tips';
  view.realRateHistory = Array.from({ length: 21 }, (_, i) => ({
    sessionDate: new Date(Date.UTC(2026, 9, 2 + i)).toISOString().slice(0, 10),
    nominalPct: 4 + i * .02, realPct: 2 - i * .01, compensationPct: 2 + i * .03, connected: i > 0,
  }));
  view.rateFetchedAt = stamp;
  await page.goto('/workspace/claude?focus=realRates');
  const main = page.getByRole('main');
  await expect(main).toContainText('名义变化 +40 bp');
  await expect(main).toContainText('实际变化 -20 bp');
  await expect(main).toContainText('通胀补偿变化 +60 bp');
  await main.getByRole('button', { name: '近 60 期' }).click();
  await expect(main).toContainText('暂停计算累计变化');
  await main.getByRole('button', { name: '近 5 期' }).click();
  await expect(main).toContainText('名义变化 +10 bp');
  await main.getByText('核对 6 日配对值').click();
  const table = main.getByRole('table', { name: '实际利率与通胀补偿明细' });
  await expect(table.getByRole('row')).toHaveCount(7);
  const pending = page.waitForEvent('download');
  await main.getByRole('button', { name: '导出 21 日 CSV' }).click();
  const file = await pending;
  const text = await readFile(await file.path(), 'utf8');
  expect(text).toContain('2026-10-02');
  expect(text).toContain('2026-10-22');
  expect(text).not.toContain('visible public data');
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true);
  expect(sent).toEqual([]);
});

test('a prior-year citation alone cannot mark an old observation as a new period', async ({ page }) => {
  const { view, sent } = await intercept(page);
  await page.route('**/api/v1/research/claude/history', r => r.fulfill({ json: [{
    id: 'older', createdAt: stamp, model, estimatedUsd: .025, focus: 'quality', subject: view.packet.subject,
  }] }));
  await page.route('**/api/v1/research/claude/history/older', r => r.fulfill({ json: {
    result: { ...result, id: 'older', reading: { ...result.reading, nextCheck: { text: '观察上期对照。', refs: ['E2'] } } },
    packet: { ...view.packet, facts: [fact('2026', 130000000), fact('2025', 110000000)] },
  } }));
  await page.goto(route);
  const main = page.getByRole('main');
  await main.getByText('跟进留档的核查项 · 0 / 1 项有新一期').click();
  const follow = main.getByRole('table', { name: '留档核查项的后续观测' });
  await expect(follow).toContainText('同期间数值变化');
  await expect(follow.getByRole('link', { name: '1.3 亿美元' })).toHaveAttribute('href', /older#fact-E1$/);
  await expect(follow.getByRole('link', { name: '1.11 亿美元' })).toHaveAttribute('href', '#fact-E1');
  expect(sent).toEqual([]);
});

test('loads monthly reconciliation only when expanded, switches UTC months, and exports no prompts', async ({ page }) => {
  const { view, sent } = await intercept(page);
  view.budget.month = { month: '2026-12', limitUsd: .3, reservedUsd: .2, estimatedUsd: .024, days: [] };
  const reads: string[] = [];
  await page.route('**/api/v1/research/claude/usage?*', async route => {
    const month = new URL(route.request().url()).searchParams.get('month')!;
    reads.push(month);
    expect(route.request().method()).toBe('GET');
    return route.fulfill({ json: {
      month, models: month === '2026-12' ? [{
        model: 'provider/actual', calls: 1, successes: 1, unpriced: 0, inputTokens: 90, outputTokens: 41,
        incompleteTokens: 0, reservedUsd: .1, estimatedUsd: .024, overLimit: 0,
      }, {
        model: null, calls: 1, successes: 0, unpriced: 1, inputTokens: 0, outputTokens: 0,
        incompleteTokens: 1, reservedUsd: .1, estimatedUsd: 0, overLimit: 0,
      }] : [], topics: month === '2026-12' ? [{
        outcome: 'saved', focus: 'quality', calls: 1, successes: 1, unpriced: 0, inputTokens: 90, outputTokens: 41,
        incompleteTokens: 0, reservedUsd: .1, estimatedUsd: .024, overLimit: 0,
        cacheReadTokens: 420, cacheWriteTokens: 0, incompleteCache: 0,
      }, {
        outcome: 'timeout', focus: 'quality', calls: 1, successes: 0, unpriced: 1, inputTokens: null, outputTokens: null,
        incompleteTokens: 1, reservedUsd: .1, estimatedUsd: 0, overLimit: 0,
        cacheReadTokens: null, cacheWriteTokens: null, incompleteCache: 1,
      }] : [], sources: month === '2026-12' ? [{ source: 'tips', requests: 1, bytesRead: 2048 }] : [],
    } });
  });
  await page.setViewportSize({ width: 390, height: 844 });
  await page.goto(route);
  const main = page.getByRole('main');
  await expect(main.getByText('按预留额度今日最多还可调用').locator('..')).toContainText('1 次');
  expect(reads).toEqual([]);
  await main.getByText('按实际模型和数据来源核账').click();
  await expect(main).toContainText('provider/actual');
  await expect(main).toContainText('费用未知 1 次');
  await expect(main.getByRole('table', { name: '各来源月度实际数据用量' })).toContainText('TIPS 实际利率');
  const file = page.waitForEvent('download');
  await main.getByRole('button', { name: '导出核账明细 CSV' }).click();
  const csv = await readFile(await (await file).path(), 'utf8');
  expect(csv).toContain('"provider/actual",1,,1,90,41');
  expect(csv).not.toContain(view.prompt);
  expect(csv).not.toContain('XNAS:MSFT');
  await main.getByText(/按主题与结果核对 · 1 次无可核对留档/).click();
  const table = main.getByRole('table', { name: '按研究主题与结果汇总的实际用量' });
  await expect(table).toContainText('盈利质量');
  await expect(table).toContainText('420 / 0');
  await expect(table).toContainText('调用超时');
  await expect(table.getByRole('row', { name: /调用超时/ })).toContainText('盈利质量');
  await expect(table.getByRole('row', { name: /调用超时/ })).toContainText('— / —');
  const usageFile = page.waitForEvent('download');
  await main.getByRole('button', { name: '导出主题用量 CSV' }).click();
  const topicCsv = await readFile(await (await usageFile).path(), 'utf8');
  expect(topicCsv).toContain('"盈利质量","已留档",1,0.1,0.024,0,0,90,41,0,420,0,0');
  expect(topicCsv).toContain('"盈利质量","调用超时",1,0.1,');
  expect(topicCsv).not.toContain('provider/actual');
  expect(topicCsv).not.toContain('XNAS:MSFT');
  await main.getByLabel('月份 UTC').fill('2026-11');
  await expect(main).toContainText('该月暂无计量记录');
  await expect(page).toHaveURL(/usageMonth=2026-11/);
  await expect(main).not.toContainText('provider/actual');
  await main.getByRole('button', { name: '回到本月' }).click();
  await expect(main).toContainText('provider/actual');
  expect(reads).toEqual(['2026-12', '2026-11', '2026-12']);
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true);
  expect(sent).toEqual([]);
});

test('keeps macro observations, later yield windows and a verified hold separate in the local combined view', async ({ page }) => {
  const { view, sent } = await intercept(page);
  const labels = ['美国 CPI（季调）', '美国 CPI 环比变化', '美国 CPI 近三个月变化', '美国失业率', '美国失业率环比变化', '美国失业率近三个月变化',
    '10 年期名义收益率', '10 年期实际收益率', '10 年期通胀补偿代理', '10 年期名义收益率', '10 年期实际收益率', '10 年期通胀补偿代理',
    '10 年期名义收益率变化', '10 年期实际收益率变化', '10 年期通胀补偿代理变化', '联邦基金目标区间下限', '联邦基金目标区间上限', '联邦基金目标区间调整幅度'];
  const values = [215, -.1, .4, 4.1, -.1, .3, 4.5, 2.1, 2.4, 4.4, 2.15, 2.25, 10, -5, 15, 4, 4.25, 0];
  view.packet = { subject: '通胀、就业与利率', focus: 'macroBrief', demo: false, facts: labels.map((label, i) => ({
    label, value: values[i], url: null, source: i < 6 ? 'fred:test' : 'treasury', basis: '测试口径', filed: null,
    date: i < 6 ? '2026-11-01' : i >= 15 ? '2026-12-09' : i >= 9 && i <= 11 ? '2026-12-10' : '2026-12-17',
    start: i >= 12 && i <= 14 ? '2026-12-10' : null,
    unit: i === 0 ? '指数点' : i === 4 || i === 5 ? '个百分点' : (i >= 12 && i < 15) || i === 17 ? 'bp' : '%',
  })) };
  view.provider = 'local';
  view.publicUsage.minRequests = view.publicUsage.maxRequests = 0;
  await page.setViewportSize({ width: 390, height: 844 });
  await page.goto('/workspace/claude?focus=macroBrief');
  const main = page.getByRole('main');
  await expect(main.getByRole('button', { name: /同步/ })).toHaveCount(0);
  await expect(main).toContainText('2026-11 · 美国季调月度观测');
  await expect(main).toContainText('2026-12-09 · 已核对的美联储决定');
  await expect(main).toContainText('调整幅度 0 bp');
  await main.getByRole('table', { name: '同日美债利率分解' }).getByRole('link', { name: '-5 bp E14' }).click();
  await expect(main.locator('#fact-E14')).toBeInViewport();
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true);
  expect(sent).toEqual([]);
});

test('checks the latest public research per topic locally and keeps hypotheses tied to the original report', async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 844 });
  const { sent, view } = await intercept(page);
  let calls = 0;
  await page.route('**/api/v1/research/claude/review*', request => {
    calls++;
    expect(request.request().method()).toBe('GET');
    return request.fulfill({ json: [{
      ...result.reading, createdAt: result.createdAt, id: result.id, model, focus: 'quality', subject: 'XNAS:MSFT',
      evidence: 'changed', checks: [{ previous: view.packet.facts[0], previousRef: 'E1',
        current: fact('2026', 123000000), change: 'revision' }],
    }] });
  });
  await page.goto('/workspace');
  const main = page.getByRole('main');
  await main.getByRole('link', { name: '研判复核' }).click();
  await expect(main).toContainText('CLI 返回模型 · ' + model);
  await expect(main).toContainText('1.23 亿美元');
  await expect(main).toContainText('同期间数值变化');
  await page.evaluate(() => { window.print = () => window.dispatchEvent(new Event('beforeprint')); });
  await main.getByRole('button', { name: '打印复核简报 · 1 份' }).click();
  await page.emulateMedia({ media: 'print' });
  const paper = page.locator('.review-print');
  await expect(paper.locator('article')).toHaveCount(1);
  await expect(paper).toBeVisible();
  await expect(main).toBeHidden();
  await expect(paper).toContainText('Claude Code 回执模型 ' + model);
  await expect(paper).toContainText('1.23 亿美元');
  await expect(paper).toContainText('同期间数值变化');
  await expect(paper).toContainText('留档 12345');
  await expect(paper.getByRole('link').first()).toHaveAttribute('href', 'https://www.microsoft.com/');
  await page.evaluate(() => window.dispatchEvent(new Event('afterprint')));
  await page.emulateMedia({ media: 'screen' });
  await expect(paper).toHaveCount(0);
  await expect(main).toBeVisible();
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true);
  await main.getByRole('link', { name: '证据未变 0' }).click();
  await expect(page).toHaveURL(/state=unchanged/);
  await expect(main).toContainText('当前筛选下没有研判');
  await expect(main.getByRole('button', { name: /打印复核简报/ })).toHaveCount(0);
  await main.getByRole('link', { name: '证据有变化 1' }).click();
  await main.getByText('回看原判断与反向解释').click();
  await expect(main).toContainText('还需核对样本');
  expect(calls).toBe(1);
  await expect(main.getByRole('link', { name: '逐项对照变化' })).toHaveAttribute('href', route + '&compare=12345#claude-comparison');
  await main.getByRole('link', { name: '核对后续核查的原始证据 E1' }).click();
  await expect(page).toHaveURL(/claude\/12345#fact-E1/);
  await expect(main.locator('#fact-E1')).toContainText('营业收入');
  await main.getByRole('link', { name: '跟进这份研判' }).click();
  await expect(page).toHaveURL(/review\?recordId=12345$/);
  await expect(main).toContainText('指定留档');
  await expect(main.getByRole('navigation', { name: '按证据变化筛选' })).toHaveCount(0);
  await main.getByRole('link', { name: '查看各主题最新研判' }).click();
  await expect(main.getByRole('navigation', { name: '按证据变化筛选' })).toBeVisible();
  expect(calls).toBe(3);
  expect(sent).toEqual([]);
});

test('offline review has no live data or actions', async ({ page }) => {
  await page.goto('/workspace/claude/review');
  await expect(page.getByRole('main')).toContainText('尚无可核对的研判留档');
});

test('reconciles reserves with signed balance changes and exports the underlying weekly units locally', async ({ page }) => {
  const { view, sent } = await intercept(page);
  view.provider = 'h41';
  const date = '2026-12-16';
  const labels = ['联储总资产', '银行准备金', '财政部一般账户', '逆回购协议总额', '联储券净额', '其余负债及资本'];
  const stats = (values: number[], weeks: number, start: string) => values.map((value, i) => ({
    date, start, value, unit: '百万美元', source: 'fred:series', url: null, filed: null,
    label: labels[i] + '变化', basis: 'H.4.1 · ' + weeks + ' 周变化 · 周三余额 · 未季调',
  }));
  view.packet = { subject: '美联储资产负债与银行准备金', focus: 'reserves', demo: false, facts: [
    ...stats([6572, -123437, 101374, 9581, 5969, 13085], 1, '2026-12-09'),
    ...stats([8227, -82317, 32089, 22415, 29101, 6939], 4, '2026-11-18'),
  ] };
  view.reserveHistory = [
    { asOf: '2026-12-09', assets: 6743107, reserves: 3042910, treasury: 823025, repos: 329877, notes: 2468934 },
    { asOf: date, assets: 6749679, reserves: 2919473, treasury: 924399, repos: 339458, notes: 2474903 },
  ];
  await page.setViewportSize({ width: 390, height: 844 });
  await page.goto('/workspace/claude?focus=reserves');
  const main = page.getByRole('main');
  const table = main.getByRole('table', { name: '银行准备金变动的各科目贡献' });
  await expect(main.getByRole('group', { name: '关键公开数据' })).toContainText('2026-12-16 · E2');
  await expect(table).toContainText('-1,234.37');
  const tga = table.getByRole('row', { name: /财政部一般账户/ });
  await expect(tga).toContainText('+1,013.74');
  await expect(tga).toContainText('-1,013.74');
  await expect(tga.getByRole('link')).toHaveAttribute('href', '#fact-E3');
  await main.getByRole('button', { name: '近 4 周' }).click();
  await expect(table).toContainText('-823.17');
  await expect(tga.getByRole('link')).toHaveAttribute('href', '#fact-E9');
  await main.getByRole('button', { name: '逆回购协议总额' }).click();
  await expect(main.getByRole('img', { name: /逆回购协议总额周三余额/ })).toBeVisible();
  const file = page.waitForEvent('download');
  await main.getByRole('button', { name: '导出周度 CSV' }).click();
  expect(await readFile(await (await file).path(), 'utf8')).toContain('"2026-12-16",6749679,2919473,924399,339458,2474903');
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true);
  expect(sent).toEqual([]);
});

test('identifies earlier issuer releases and keeps principal in both cash bridges', async ({ page }) => {
  const { sent } = await intercept(page);
  const conversion = { quarter: '2026-07-26', prior: '2025-07-27', profit: 100e6, cash: 37e6,
    operating: 90e6, capex: 50e6, principal: 3e6, priorOperating: 60e6, priorCapex: 50e6, priorPrincipal: 4e6,
    operandRefs: ['E5', 'E6', 'E7', 'E8', 'E9', 'E10'],
    priorCash: 6e6, priorProfit: 50e6, refs: ['E1', 'E2', 'E3', 'E4'] };
  await page.route('**/api/v1/research/claude/review?*', request => request.fulfill({ json: [{
    ...result.reading, createdAt: result.createdAt, id: result.id, model, focus: 'quality', subject: 'XNAS:NVDA',
    evidence: 'changed', checks: [], cashBaseline: conversion, nextQuarter: {
      ...conversion, quarter: '2026-10-25', prior: '2025-10-26', refs: [], operandRefs: [], origin: 'imported',
      url: 'https://nvidianews.nvidia.com/news/quarter',
    },
  }] }));
  await page.setViewportSize({ width: 320, height: 820 });
  await page.goto('/workspace/claude/review?recordId=12345');
  const main = page.getByRole('main');
  await expect(main).toContainText('只用本机留存的相邻季度核查');
  await expect(main.getByRole('link', { name: '本机导入' })).toHaveAttribute('href', /nvidianews/);
  for (const key of ['原研判', '下一季']) await main.getByText('拆解' + key + '的转化率变化').click();
  const parts = main.getByRole('table', { name: /单季自由现金流转化率的同比变化来源/ });
  await expect(parts).toHaveCount(2);
  await expect(parts.nth(0).getByRole('link', { name: 'E10 ·' })).toHaveAttribute('href', '/workspace/claude/12345#fact-E10');
  await expect(parts.nth(1).getByRole('link')).toHaveCount(0);
  await expect(parts.nth(1).locator('tbody tr td:last-child')).toHaveText(['-30 个百分点', '+50 个百分点', '+5 个百分点']);
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true);
  expect(sent).toEqual([]);
});

test('keeps fixed horizons separate from rolling quotations and rechecks cash conversion in the archive', async ({ page }) => {
  const { sent } = await intercept(page);
  const base = { ...result.reading, createdAt: result.createdAt, id: result.id, model, focus: 'quality', subject: 'XNAS:MSFT',
    evidence: 'changed', checks: [{ previous: fact('2025', 100000000), previousRef: 'E2',
      current: fact('2026', 110000000), change: 'new_period' }] };
  const conversion = { quarter: '2026-09-30', prior: '2025-09-30', profit: 100000000, cash: 40000000,
    operating: 90000000, capex: 50000000, priorOperating: 60000000, priorCapex: 50000000,
    operandRefs: ['E5', 'E6', 'E7', 'E8'],
    priorCash: 10000000, priorProfit: 50000000, refs: ['E1', 'E2', 'E3', 'E4'] };
  const pending = { anchor: '2026-12-16', status: 'waiting', observations: 1, followingPairs: null,
    originalPairs: ['09', '10', '11', '14', '15', '16'].map((day, i) => ({
      sessionDate: '2026-12-' + day, nominalPct: 5 + i * .02, realPct: 3 + i * .03, compensationPct: 2 - i * .01,
    })),
    points: [{ sessionDate: '2026-12-16', twoYearPct: 4.1, tenYearPct: 5.1 },
      { sessionDate: '2026-12-17', twoYearPct: 4.2, tenYearPct: 5.2 }], changes: [] };
  await page.route('**/api/v1/research/claude/review', route => route.fulfill({ json: [
    { ...base, cashBaseline: conversion, nextQuarter: null },
    { ...base, id: 'rates', focus: 'curve', subject: '美国国债', nextCurve: pending },
  ] }));
  await page.setViewportSize({ width: 390, height: 844 });
  await page.goto('/workspace/claude/review');
  const main = page.getByRole('main');
  const table = main.getByRole('table', { name: '利润现金转化率同比复核' });
  await expect(table).toContainText('+20 个百分点');
  await expect(table.getByRole('link', { name: '40.00' })).toHaveAttribute('href', '/workspace/claude/12345#fact-E1');
  await expect(main).toContainText('尚无可核对的下一季');
  await main.getByText('拆解原研判的转化率变化').click();
  const parts = main.getByRole('table', { name: '留档单季自由现金流转化率的同比变化来源' });
  await expect(parts.getByRole('link', { name: 'E7 ·' })).toHaveAttribute('href', '/workspace/claude/12345#fact-E7');
  await expect(parts.locator('tbody tr td:last-child')).toHaveText(['-30 个百分点', '+50 个百分点']);
  await expect(main).toContainText('首个完整窗口 · 1 / 5');
  await main.getByText('试算长端上行且利差扩大的条件').click();
  const estimate = main.getByText(/全窗口情景/);
  await expect(estimate).toContainText('十年期此后变动至少为 +1 bp');
  await expect(estimate).toContainText('未同时满足');
  await main.getByRole('slider', { name: /此后十年期变动/ }).press('ArrowRight');
  await expect(estimate).toContainText('满足两项条件');
  await expect(estimate).toContainText('利差变化 +1 bp');
  const values = main.getByRole('table', { name: '单笔远期现金流折现敏感度' });
  await expect(values.locator('tbody tr')).toHaveCount(4);
  await main.getByRole('button', { name: '重置折现假设' }).click();
  await expect(estimate).toContainText('未同时满足');
  const pairs = main.getByRole('table', { name: '原窗口与后续窗口的十年期名义及实际利率' });
  await expect(pairs.locator('tbody td')).toHaveText(['2026-12-09 至 2026-12-16', '+10 bp', '+15 bp', '-5 bp']);
  await main.getByText('核对各窗口起止值').click();
  await expect(main).toContainText('2.00% → 1.95%');
  await main.getByText('查看起点及已收录报价').click();
  await expect(main.getByRole('table', { name: '留档后固定窗口美债报价' })).toContainText('5.20%');
  pending.status = 'complete';
  pending.observations = 5;
  pending.points = ['16', '17', '18', '21', '22', '23'].map((day, i) => ({
    sessionDate: '2026-12-' + day, twoYearPct: 4.1 - i * .02, tenYearPct: 5.1 - i * .01,
  }));
  await page.reload();
  await expect(main).toContainText('利差扩大来自短端降幅更大，长端没有上行。');
  await main.getByText('用十年期变动试算远期现金流现值').click();
  await expect(main.getByRole('slider', { name: /此后十年期变动/ })).toHaveCount(0);
  await expect(values).toContainText('+0.0463%');
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true);
  expect(sent).toEqual([]);
});

test('exports only the approved request fields and labels reconstructed archive records', async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 844 });
  const view = preview();
  const receipt = {
    origin: 'recorded', profile: 'local_gateway', configuredModel: 'gateway/haiku-route',
    callLimitUsd: .1, prompt: view.prompt, instructions: view.instructions,
    responseSchema: '{"type":"object"}', promptSha256: 'f'.repeat(64),
    cacheReadTokens: 52, cacheWriteTokens: 0, durationMs: 9102,
  };
  const writes: string[] = [];
  page.on('request', req => { if (req.method() !== 'GET') writes.push(req.url()); });
  await page.route('**/api/v1/research/claude/history/12345', route =>
    route.fulfill({ json: { packet: view.packet, result, receipt } }));
  await page.goto('/workspace/claude/12345');
  const main = page.getByRole('main');
  await expect(main.getByText('网关配置与 CLI 回执的模型标识不同', { exact: false })).toBeVisible();
  await main.getByText('核对模型请求 · 原始记录').click();
  await expect(main).toContainText('gateway/haiku-route');
  await expect(main).toContainText(model);
  await expect(main).toContainText('52 / 0');
  await expect(main).toContainText('9.10 秒');
  await main.getByText('输出格式约束').click();
  await expect(main).toContainText(receipt.responseSchema);
  const file = page.waitForEvent('download');
  await main.getByRole('button', { name: '导出请求记录 JSON' }).click();
  const data = JSON.parse(await readFile(await (await file).path(), 'utf8'));
  expect(data).toMatchObject({ reportedModel: model, ...receipt });
  expect(data).not.toHaveProperty('reading');
  expect(data).not.toHaveProperty('packet');
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true);
  receipt.origin = 'reconstructed';
  receipt.configuredModel = model;
  await page.reload();
  await main.getByText('核对模型请求 · 版本匹配重建').click();
  await expect(main).toContainText('早期留档未单独保存请求');
  await expect(main).not.toContainText('CLI 耗时');
  await expect(main).not.toContainText('网关配置与 CLI 回执的模型标识不同');
  expect(writes).toEqual([]);
});

test('compares ETF annual rates with exact period links and exports quarters locally', async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 844 });
  const { sent, view } = await intercept(page);
  view.provider = 'etf';
  view.etfHistory = ['2025-09-30', '2025-12-31', '2026-03-31', '2026-06-30', '2026-09-30'].map((end, i) => ({
    end, issued: 100 + i * 10, bonds: 27, equities: 70 + i * 10, moneyFunds: 4, other: -1,
    treasuries: 10, municipals: 3, corporates: 14,
  }));
  view.packet = {
    focus: 'etf', subject: '美国 ETF 净发行与资产流向', demo: false,
    facts: [view.etfHistory[4], view.etfHistory[3], view.etfHistory[0]].flatMap(row =>
      [['ETF 份额净发行', row.issued], ['公司股票净取得', row.equities], ['其他资产净取得', row.other]].map(([label, value]) => ({
        ...fact('2026', Number(value)), date: row.end, source: 'fed_z1_etf', label: String(label), unit: '十亿美元',
        basis: '美联储 Z.1 表 S124.3.t · 季调年率', start: null, filed: '2026-12-10',
        url: 'https://www.federalreserve.gov/releases/z1/current/html/S124_3_t.htm',
      }))),
  };
  await page.goto('/workspace/claude?focus=etf');
  const main = page.getByRole('main');
  await expect(main.getByRole('button', { name: '同步 ETF 交易表' })).toBeVisible();
  const table = main.getByRole('table', { name: '美国 ETF 净发行与资产净取得对照' });
  await expect(table).toContainText('+10.0');
  await main.getByRole('button', { name: '与上年同期比较' }).click();
  await expect(table).toContainText('+40.0');
  await expect(table.getByRole('link', { name: /2025 Q3 · 公司股票净取得/ })).toHaveAttribute('href', '#fact-E8');
  await main.getByLabel('季度走势').selectOption('other');
  await expect(main.getByRole('list', { name: '其他资产净取得 · 季调年率' })).toContainText('-1.0');
  const file = page.waitForEvent('download');
  await main.getByRole('button', { name: '导出季度数据 CSV' }).click();
  const csv = await readFile(await (await file).path(), 'utf8');
  expect(csv).toContain('2025-12-31');
  expect(csv).toContain('季调年率');
  expect(sent).toEqual([]);
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true);
});

test('reconciles four-quarter free cash flow on the board using local statements only', async ({ page }) => {
  await page.setViewportSize({ width: 320, height: 810 });
  const { packet } = preview();
  const dates = ['2026-09-30', '2026-06-30', '2026-03-31', '2025-12-31'];
  const base = {
    id: 'MSFT', state: 'available', feedState: 'ok', reference: null, promptBytes: 200, packet,
    rolling: { current: { end: dates[0], revenue: 500e6, operating: 200e6, net: 100e6 },
      prior: { end: '2025-09-30', revenue: 400e6, operating: 120e6, net: 80e6 },
      ends: dates, priorEnds: ['2025-09-30', '2025-06-30', '2025-03-31', '2024-12-31'],
      imported: 1, unknownOrigins: 0,
      cash: { basis: 'direct',
        current: { operatingCash: 120e6, purchases: 60e6, principal: null, freeCash: 60e6 },
        prior: { operatingCash: 100e6, purchases: 10e6, principal: null, freeCash: 90e6 } } },
  };
  const reads: string[] = [];
  await page.route('**/api/v1/research/claude/**', route => {
    reads.push(route.request().method() + new URL(route.request().url()).pathname);
    return route.fulfill({ json: { plan: null, consistent: true, demo: false, asOf: stamp, topics: [base] } });
  });
  await page.goto('/workspace/claude/board');
  await page.getByText(/四季财报与现金流变化/).click();
  const table = page.getByRole('table', { name: '四季财报同比与现金流变化' });
  await expect(table).toContainText('−10.50 个百分点');
  await expect(table.getByRole('link')).toHaveAttribute('href', route + '#quarters');
  const bridge = page.locator('.rolling-bridge');
  await expect(bridge.locator('strong')).toHaveText('−30');
  await expect(bridge.locator('.table-number')).toHaveText(['90', '+20', '−50', '60']);
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true);
  expect(reads).toEqual(['GET/api/v1/research/claude/board']);
});

test('board filters combine immediately, keep the URL and route new data to its archived comparison', async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 844 });
  const view = preview();
  const reference = { ...result, subject: view.packet.subject, focus: 'quality' };
  const first = { id: 'MSFT', packet: view.packet, state: 'reusable', reference, feedState: 'ok', checkedAt: stamp, promptBytes: 210 };
  const plan = { remainingCalls: 0, callLimitUsd: .1, remainingRequests: 3, sources: [
    { provider: 'microsoft_ir', subject: 'XNAS:MSFT', focus: 'quality', topicIds: ['MSFT'], minRequests: 1, maxRequests: 2,
      latestDates: ['2026-09-30'], availability: 'ready' },
    { provider: 'micron_ir', subject: 'XNAS:MU', focus: 'quality', topicIds: ['MU'], minRequests: 2, maxRequests: 2,
      latestDates: ['2026-12-03'], availability: 'ready' },
    { provider: 'treasury', subject: '美国国债', focus: 'curve', topicIds: ['curve'], minRequests: 1, maxRequests: 1,
      latestDates: ['2026-12-14'], availability: 'cooldown' },
  ] };
  const reads: string[] = [];
  await page.route('**/api/v1/research/claude/**', async route => {
    reads.push(route.request().method() + new URL(route.request().url()).pathname);
    return route.fulfill({ json: { plan, mcpChecks: { all: 'd'.repeat(64), earnings: 'f'.repeat(64) }, consistent: true, demo: false, asOf: stamp, topics: [
      first, { ...first, id: 'MU', packet: { ...view.packet, subject: 'XNAS:MU' }, state: 'changed', reference: { ...reference, id: 'newer' } },
      { ...first, id: 'curve', packet: { ...view.packet, subject: '美国国债', focus: 'curve' } },
    ] } });
  });
  await page.goto('/workspace/claude/board');
  const main = page.getByRole('main');
  const bundle = main.getByText(/用 Claude Code 批量核对版本/);
  await main.getByRole('button', { name: '全部 3' }).click();
  await bundle.click();
  const args = main.getByLabel('public_snapshot 工具参数');
  await expect(args).toHaveText(JSON.stringify({ topic: 'all', view: 'check', version: 'd'.repeat(64) }));
  await main.getByLabel('研究方向').selectOption({ label: '财报分析' });
  await expect(args).toHaveText(JSON.stringify({ topic: 'earnings', view: 'check', version: 'f'.repeat(64) }));
  await main.getByLabel('研究方向').selectOption({ label: '全部方向' });
  await main.getByText(/当前筛选用量预估 · 3 个来源/).click();
  const costs = main.locator('.board-plan');
  await expect(costs).toContainText('3–4 次请求');
  await expect(costs).toContainText('1 次 · 需预留 $0.10');
  await expect(costs).toContainText('1 个主题超出预算');
  await expect(costs).toContainText('剩余请求可能不足');
  await main.getByRole('button', { name: '可复用 2' }).click();
  await main.getByLabel('研究方向').selectOption({ label: '财报分析' });
  await expect(main.getByRole('article')).toHaveCount(1);
  await expect(bundle).toHaveCount(0);
  await expect(page).toHaveURL(/state=reusable&area=3/);
  await expect(costs).toContainText('1–2 次请求');
  await expect(costs).toContainText('0 次 · 需预留 $0.00');
  await expect(costs.getByRole('link')).toHaveCount(1);
  await expect(main.getByRole('link', { name: '阅读原研报' })).toHaveAttribute('href', '/workspace/claude/12345');
  await expect(main).toContainText('1.11 亿美元');
  await main.getByRole('button', { name: '证据有变化 1' }).click();
  await expect(main.getByRole('link', { name: '对照证据' })).toHaveAttribute('href',
    '/workspace/claude?focus=quality&instrument=XNAS%3AMU&compare=newer#claude-comparison');
  expect(reads).toEqual(['GET/api/v1/research/claude/board']);
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true);
});

test('ties diluted EPS to same-issuer earnings and denominator effects without spending', async ({ page }) => {
  await page.setViewportSize({ width: 320, height: 800 });
  const { view, sent } = await intercept(page);
  view.provider = 'local';
  view.refreshable = false;
  view.publicUsage.minRequests = view.publicUsage.maxRequests = 0;
  const metrics = ['净利润', '基本加权平均股数', '稀释加权平均股数', '基本每股收益', '稀释每股收益'];
  const block = (symbol: string) => [
    ...metrics, ...metrics, '净利润影响', '稀释股数影响', '剩余差额', '稀释每股收益同比增减',
  ].map((label, i) => ({
    ...fact(i >= 5 && i < 10 ? '2025' : '2026',
      [300e6, 115e6, 120e6, 2.61, 2.5, 200e6, 99e6, 100e6, 2.02, 2, 1, -.5, 0, .5][i]),
    label: symbol + ' · ' + label, source: symbol === 'MU' ? 'micron_ir' : 'apple_ir',
    unit: i >= 10 || i % 5 >= 3 ? '美元/股' : i % 5 ? '股' : 'USD',
  }));
  view.packet = { subject: '单季稀释每股收益分解', focus: 'perShare', demo: false, facts: [...block('AAPL'), ...block('MU')] };
  await page.goto('/workspace/claude?focus=perShare');
  const main = page.getByRole('main');
  await expect(main.getByRole('button', { name: /^同步/ })).toHaveCount(0);
  const summary = main.getByRole('table', { name: '各公司稀释每股收益同比变化' });
  await expect(summary).toBeVisible();
  const lines = await summary.locator('tbody td:nth-child(2)').evaluateAll(cells => cells.map(cell => {
    const range = document.createRange();
    range.selectNodeContents(cell);
    return range.getClientRects().length;
  }));
  expect(lines).toEqual([1, 1]);
  await expect(summary.getByRole('link', { name: '-0.5000 · 证据 E12' })).toHaveAttribute('href', '#fact-E12');
  await main.getByRole('button', { name: 'MU', exact: true }).click();
  const table = main.getByRole('table', { name: 'MU 每股收益与加权平均股数' });
  await expect(table).toContainText('+25%');
  await expect(table.getByRole('link', { name: '120,000,000 · 证据 E17' })).toHaveAttribute('href', '#fact-E17');
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true);
  await page.goto('/workspace/claude/12345');
  await expect(main.getByRole('table', { name: 'AAPL 每股收益与加权平均股数' })).toContainText('2.50');
  expect(sent).toEqual([]);
});

test('does not display misleading zero totals if usage could not be reconciled', async ({ page }) => {
  const { view, sent } = await intercept(page);
  view.publicUsage.ledgerValid = false;
  view.budget.ledgerValid = false;
  view.eligible = view.refreshable = view.budget.enabled = false;
  await page.goto(route);
  const main = page.getByRole('main');
  await expect(main).toContainText('记录异常 · 已暂停新研判');
  await expect(main).toContainText('记录异常 · 已暂停同步');
  await expect(main).not.toContainText('今日已预留');
  await expect(main).not.toContainText('今日剩余');
  await expect(main.getByRole('checkbox')).toHaveCount(0);
  expect(sent).toEqual([]);
});

test('keeps missing calendar months visible and uses the revised anchor for the next three months', async ({ page }) => {
  await page.setViewportSize({ width: 320, height: 800 });
  const { view, sent } = await intercept(page);
  view.provider = 'fred';
  view.packet.focus = 'inflation';
  view.packet.subject = '美国宏观';
  view.monthlyHistory = Array.from({ length: 13 }, (_, i) => ({
    month: new Date(Date.UTC(2025, 9 + i, 1)).toISOString().slice(0, 10),
    cpi: i === 11 ? null : 100 + i, unemployment: 5 - i / 10,
  }));
  await page.goto('/workspace/claude?focus=inflation');
  const main = page.getByRole('main');
  await main.getByText('核对 13 个月的水平与变化').click();
  const table = main.getByRole('table', { name: '通胀与就业逐月对照' });
  await expect(table.locator('tbody tr').first().locator('td').nth(1)).toHaveText('—');
  await expect(table.locator('tbody tr').first()).toContainText('-0.1 个百分点');
  await expect(main).toContainText('有缺值的月份为 2026-09');
  await main.getByRole('button', { name: '同比', exact: true }).click();
  await expect(table.locator('tbody tr').first()).toContainText('+12%');
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true);
  await page.route('**/api/v1/research/claude/review', route => route.fulfill({ json: [{
    ...result, ...result.reading, focus: 'inflation', subject: '美国宏观', evidence: 'changed', checks: [],
    nextInflation: { baseline: { month: '2025-10-01', cpi: 99, unemployment: 5 },
      observations: view.monthlyHistory?.slice(0, 4), status: 'complete' },
  }] }));
  await page.goto('/workspace/claude/review');
  await expect(main).toContainText('基月数值已有修订');
  await expect(main).toContainText('三次环比中 CPI 下降 0 次，失业率上升 0 次');
  const fixed = main.getByRole('table', { name: '通胀就业固定窗口复核' });
  await expect(fixed.locator('tbody tr').last().locator('td').nth(1)).toHaveText('+0.98%');
  await expect(fixed.locator('tbody tr').last()).toContainText('+3%');
  await expect(fixed.locator('tbody tr').last()).toContainText('-0.3 个百分点');
  await main.getByRole('link', { name: /用最新归档核查/ }).click();
  await expect(main.getByText(/最近三个月缺少成对数据/)).toBeVisible();
  await expect(main.getByText(/完整窗口 8 个/)).toContainText('另跳过缺值窗口 2 个');
  view.monthlyHistory[11].cpi = 111;
  await page.reload();
  await expect(main.getByText(/2026-11 要同时满足/)).toContainText('指数须低于 110');
  await main.getByLabel('CPI 方向').selectOption('up');
  await main.getByLabel('失业率方向').selectOption('down');
  await expect(main.getByText(/2026-11 要同时满足/)).toContainText('失业率须低于 3.8%');
  await expect(main.getByText(/完整窗口 10 个/)).toContainText('同时满足 10 个');
  await main.getByText('核对每个完整窗口').click();
  const joint = main.getByRole('table', { name: '通胀就业双窗口方向核查' });
  await expect(joint.locator('tbody tr')).toHaveCount(10);
  await expect(joint.locator('tbody tr').first()).toContainText('两项');
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true);
  expect(sent).toEqual([]);
});

test('prepares version-bound public MCP arguments locally without contacting an agent', async ({ page }) => {
  const { view, sent } = await intercept(page);
  view.cached = { ...result, cached: true };
  await page.setViewportSize({ width: 320, height: 780 });
  await page.goto(route);
  const tool = page.locator('.claude-tool');
  await tool.locator('summary').click();
  const version = createHash('sha256').update(view.prompt).digest('hex');
  const data = tool.getByLabel('public_snapshot 工具参数');
  await expect(data).toHaveText(JSON.stringify({ topic: 'MSFT', view: 'check', version }));
  await tool.getByRole('button', { name: '选取主要观察引用' }).click();
  await expect(data).toHaveText(JSON.stringify({ topic: 'MSFT', view: 'select', version, refs: ['E1'] }));
  await tool.getByRole('button', { name: 'E2', exact: true }).click();
  await expect(data).toHaveText(JSON.stringify({ topic: 'MSFT', view: 'select', version, refs: ['E1', 'E2'] }));
  await tool.getByRole('button', { name: '仅查版本' }).click();
  await expect(data).not.toContainText('refs');
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true);
  expect(sent).toEqual([]);
  view.packet.facts[0].source = 'sec_edgar';
  await page.reload();
  await expect(page.getByRole('table', { name: '本次公开证据' })).toBeVisible();
  await expect(tool).toHaveCount(0);
});

test('reuses quarterly reports and requires four comparable releases before summing margins', async ({ page }) => {
  await page.setViewportSize({ width: 320, height: 810 });
  const { view, sent } = await intercept(page);
  const amount = (end: string, value: number) => ({
    end, revenue: value * 1e6, gross: 50e6, operating: 25e6, net: 20e6,
  });
  const rows = ['2026-09-30', '2026-06-30', '2026-03-31', '2025-12-31'].map((period, i) => ({
    period, imported: i > 0, url: fact('2026', 0).url, filed: null, collectedAt: stamp,
    current: amount(period, i ? 100 : 200), prior: amount(String(Number(period.slice(0, 4)) - 1) + period.slice(4), 80),
    cash: { basis: 'direct', baseUrl: null,
      current: { operatingCash: 30e6, purchases: 5e6, principal: null, freeCash: 25e6 },
      prior: { operatingCash: 20e6, purchases: 8e6, principal: null, freeCash: 12e6 } },
  }));
  view.packet.facts = [rows[0].current, rows[0].prior].flatMap(r => ['营业收入', '毛利润', '营业利润', '净利润']
    .map((label, i) => ({ ...fact(r.end.slice(0, 4), [r.revenue, r.gross, r.operating, r.net][i]), label })));
  const calls: string[] = [];
  await page.route('**/api/v1/research/claude/quarters*', route => {
    const request = route.request();
    calls.push(request.method());
    const complete = request.method() === 'POST';
    if (complete) {
      expect(request.headers()['x-richman-action']).toBe('research');
      expect(request.postDataJSON()).toEqual({ instrument: 'XNAS:MSFT', period: '2026-06-30', anchor: '2026-09-30' });
    }
    return route.fulfill({ json: {
      anchor: '2026-09-30', instrument: 'XNAS:MSFT', remaining: complete ? 1 : 2, continuous: complete,
      rows: complete ? rows : rows.filter(r => r.period !== '2026-06-30'),
      gaps: complete ? [] : [{ period: '2026-06-30', url: rows[1].url, status: 'ready', nextAttempt: null }],
    } });
  });
  await page.goto(route);
  const main = page.getByRole('main');
  expect(calls).toEqual([]);
  await main.getByText('连续四季与上年同期 · 仅本机计算').click();
  const table = main.getByRole('table', { name: '单季与滚动四季同比对照' });
  await expect(table.locator('tbody tr')).toHaveCount(3);
  await expect(table).not.toContainText('四季合计');
  await main.getByText('核对经营现金流与自由现金流 · 3 / 4 季').click();
  const cash = main.getByRole('table', { name: '单季与滚动四季现金流对照' });
  await expect(cash).not.toContainText('四季合计');
  await expect(main.getByText(/试算下一季/)).toHaveCount(0);
  await main.getByRole('button', { name: '补入 2026-06 公告 · 1 次' }).click();
  const annual = table.getByRole('row', { name: /四季合计/ });
  await expect(annual).toContainText('40.00%');
  await expect(annual).toContainText('20.00%');
  await expect(annual).toContainText('+56.25%');
  await expect(cash.getByRole('row', { name: /四季合计/ })).toContainText('20.00%');
  await expect(cash.getByRole('row', { name: /四季合计/ })).toContainText('15.00%');
  const file = page.waitForEvent('download');
  await main.getByText('试算下一季自由现金流转化率的同比改善门槛').click();
  const threshold = main.getByText(/按整百万美元分别计算/);
  await expect(threshold).toContainText('经营现金流至少 31');
  await main.getByRole('slider', { name: /假设净利润/ }).press('ArrowRight');
  await expect(threshold).toContainText('自由现金流至少 27');
  await main.getByRole('slider', { name: /假设购置支出/ }).press('Home');
  await expect(threshold).toContainText('经营现金流至少 27');
  await main.getByRole('button', { name: '恢复去年同期假设' }).click();
  await expect(threshold).toContainText('经营现金流至少 31');
  await main.getByRole('button', { name: '导出单季 CSV' }).click();
  const download = await file;
  expect(download.suggestedFilename()).toBe('richman-MSFT-quarters-2026-09-30.csv');
  const csv = (await readFile(await download.path(), 'utf8')).trim().split('\r\n');
  expect(csv).toHaveLength(9);
  expect(csv[1]).toContain('直接列示,30000000,5000000,,25000000');
  expect(csv[2]).toContain('直接列示,20000000,8000000,,12000000');
  await main.getByText('核对各期原始金额与公告').click();
  await expect(main.getByRole('table', { name: /每份公告中的本季/ }).locator('tbody tr')).toHaveCount(8);
  expect(calls).toEqual(['GET', 'POST']);
  expect(sent).toEqual([]);
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true);
});

test('watches public evidence locally through revisions, missing data, recovery and review', async ({ page }) => {
  await page.setViewportSize({ width: 320, height: 800 });
  const { packet } = preview();
  let version: string | null = 'a'.repeat(64);
  const requests: string[] = [];
  await page.route('**/api/v1/research/claude/**', async route => {
    requests.push(route.request().method() + new URL(route.request().url()).pathname);
    const first = { id: 'MSFT', packet, evidenceVersion: version, state: 'available', reference: null,
      feedState: 'ok', checkedAt: stamp, promptBytes: 210 };
    return route.fulfill({ json: { plan: null, consistent: true, demo: false, asOf: stamp, topics: [
      version ? first : { ...first, state: 'missing', packet: { ...packet, facts: [] } },
      { ...first, id: 'MU', packet: { ...packet, subject: 'XNAS:MU' }, evidenceVersion: 'c'.repeat(64) },
    ] } });
  });
  await page.goto('/workspace/claude/board');
  const main = page.getByRole('main');
  const star = main.getByRole('button', { name: '关注MSFT · 盈利质量' });
  const scope = main.getByLabel('关注范围');
  await star.click();
  await scope.selectOption('saved');
  await expect(page).toHaveURL(/watch=saved/);
  await expect(main.getByRole('article')).toHaveCount(1);
  const storage = () => page.evaluate(() => localStorage.getItem('richman.public-board.watch.v1'));
  expect(await storage()).toBe(JSON.stringify({ MSFT: { version, checked: Date.parse(stamp) } }));
  await page.reload();
  await expect(star).toHaveAttribute('aria-pressed', 'true');
  await expect(main).not.toContainText('关注后证据有变');
  version = 'b'.repeat(64);
  const reload = main.getByRole('button', { name: '重读归档' });
  await reload.click();
  await main.getByRole('button', { name: '查看变化' }).click();
  await expect(page).toHaveURL(/watch=changed/);
  await expect(main).toContainText('关注后证据有变');
  await main.getByRole('button', { name: '标为已核对' }).click();
  await expect(main.getByRole('article')).toHaveCount(0);
  expect(await storage()).toBe(JSON.stringify({ MSFT: { version, checked: Date.parse(stamp) } }));
  version = null;
  await reload.click();
  await expect(main).toContainText('暂缺可比证据');
  await expect(main.getByRole('button', { name: '标为已核对' })).toHaveCount(0);
  await star.click();
  await scope.selectOption('');
  await star.click();
  expect(await storage()).toBe(JSON.stringify({ MSFT: { version: null, checked: Date.parse(stamp) } }));
  version = 'd'.repeat(64);
  await reload.click();
  await expect(main).toContainText('已有可用证据');
  await expect(main.getByRole('article')).toHaveCount(2);
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true);
  await star.click();
  expect(await storage()).toBeNull();
  expect(requests).toEqual(Array(5).fill('GET/api/v1/research/claude/board'));
});

test('an older tab cannot mark a newer review as seen and a state filter cannot hide selected changes', async ({ context, page }) => {
  const { packet } = preview();
  let updated = false;
  await context.route('**/api/v1/research/claude/board', route => route.fulfill({ json: {
    plan: null, consistent: true, demo: false, asOf: updated ? '2026-12-01T12:00:00Z' : stamp,
    topics: [{ id: 'MSFT', packet, evidenceVersion: (updated ? 'b' : 'a').repeat(64), state: 'available',
      reference: null, feedState: 'ok', checkedAt: stamp, promptBytes: 210 }],
  } }));
  const later = await context.newPage();
  await page.goto('/workspace/claude/board');
  await page.getByRole('button', { name: '关注MSFT · 盈利质量' }).click();
  updated = true;
  await later.goto('/workspace/claude/board?area=3&state=reusable');
  await expect(later.getByRole('article')).toHaveCount(0);
  await later.getByRole('button', { name: '查看变化' }).click();
  await expect(later).toHaveURL(/board\?area=3&watch=changed$/);
  await later.getByRole('button', { name: '标为已核对' }).click();
  await expect(page.getByText('页面较旧，请重读归档')).toBeVisible();
  await expect(page.getByRole('button', { name: '标为已核对' })).toHaveCount(0);
  await page.getByRole('button', { name: '重读归档' }).click();
  await expect(page.getByText('页面较旧，请重读归档')).toHaveCount(0);
  await expect(page.getByRole('button', { name: '关注MSFT · 盈利质量' })).toHaveAttribute('aria-pressed', 'true');
  await later.close();
});

test('CPI base changes and next-month assumptions remain local and only historical values are exported', async ({ page }) => {
  await page.setViewportSize({ width: 320, height: 800 });
  const { view, sent } = await intercept(page);
  view.provider = 'fred';
  view.packet.focus = 'inflation';
  view.packet.subject = '美国宏观';
  view.monthlyHistory = Array.from({ length: 14 }, (_, i) => ({
    month: new Date(Date.UTC(2024, 10 + i, 1)).toISOString().slice(0, 10),
    cpi: [100, 102, 103][i] ?? (i === 13 ? 105 : 104), unemployment: 5,
  }));
  await page.goto('/workspace/claude?focus=inflation');
  const main = page.getByRole('main');
  await main.getByText(/拆解 CPI 同比变化/).click();
  await expect(main).toContainText('2026-01 假设指数 105.000');
  const field = main.getByLabel('假设下月环比 %');
  await field.fill('-100');
  await expect(main).toContainText('请填写大于');
  await field.fill('1.4');
  await expect(main).toContainText('2026-01 假设指数 106.470');
  await main.getByText(/逐月核对与导出/).click();
  const file = page.waitForEvent('download');
  await main.getByRole('button', { name: '导出季调 CPI 同比拆解 CSV' }).click();
  const csv = await readFile(await (await file).path(), 'utf8');
  expect(csv).toContain('"2025-12","2025-11","2024-11","2024-12",104,105,100,102');
  expect(csv).not.toContain('2026-01');
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true);
  expect(sent).toEqual([]);
});

test('board sync only sends checked public origins, honours fallback limits and stops after a stale row', async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 844 });
  const view = preview();
  const first = { id: 'MSFT', packet: view.packet, state: 'available', reference: null, feedState: 'ok', checkedAt: stamp, promptBytes: 210 };
  const plan = { remainingCalls: 0, callLimitUsd: null, remainingRequests: 4, sources: [
    { provider: 'microsoft_ir', maxRequests: 2 }, { provider: 'treasury', maxRequests: 1 },
    { provider: 'tips', maxRequests: 1 }, { provider: 'micron_ir', maxRequests: 2 },
  ].map((row, i) => ({ ...row, subject: 'XNAS:MSFT', focus: 'quality', minRequests: 1, topicIds: ['MSFT'],
    latestDates: [], availability: 'ready', refreshId: String(i).repeat(64) })) };
  const sent: unknown[] = [];
  let reads = 0;
  await page.route('**/api/v1/research/claude/**', async route => {
    const req = route.request();
    if (req.method() === 'GET' && req.url().endsWith('/board')) {
      reads++;
      return route.fulfill({ json: { plan, mcpChecks: {}, consistent: true, demo: false, asOf: stamp, topics: [first] } });
    }
    expect(req.url()).toMatch(/\/board\/refresh$/);
    expect(req.headers()['x-richman-action']).toBe('research');
    sent.push(req.postDataJSON());
    return sent.length === 1 ? route.fulfill({ json: { outcome: 'verified', requests: 1, bodyBytes: 412 } })
      : route.fulfill({ status: 409, json: { detail: 'board_source_changed' } });
  });
  await page.goto('/workspace/claude/board');
  const main = page.getByRole('main');
  await main.getByText(/当前筛选用量预估/).click();
  const checks = main.getByRole('checkbox');
  await expect(checks).toHaveCount(4);
  const submit = main.getByRole('button', { name: '确认同步所选来源' });
  await expect(submit).toHaveCount(0);
  for (const check of await checks.all()) await check.check();
  await expect(submit).toBeDisabled();
  await expect(main).toContainText('最多 6 次请求');
  await main.getByRole('checkbox', { name: '选择美光公告' }).uncheck();
  await expect(submit).toBeEnabled();
  expect(sent).toEqual([]);
  await submit.click();
  await expect(main).toContainText('本次回执合计 1 次请求 · 412 字节');
  await expect(main).toContainText('另有 1 个来源未执行');
  await expect(submit).toHaveCount(0);
  expect(sent).toEqual([{ provider: 'microsoft_ir', refreshId: '0'.repeat(64) }, { provider: 'treasury', refreshId: '1'.repeat(64) }]);
  await expect.poll(() => reads).toBe(2);
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true);
});

for (const mode of ['stop', 'filter'] as const) {
  test('board sync cancels remaining origins on ' + mode, async ({ page }) => {
    const view = preview();
    const plan = { remainingCalls: 0, callLimitUsd: null, remainingRequests: 4, sources: ['microsoft_ir', 'micron_ir'].map((provider, i) =>
      ({ provider, maxRequests: 2, minRequests: 1, subject: 'XNAS:MSFT', focus: 'quality', topicIds: ['MSFT'],
        latestDates: [], availability: 'ready', refreshId: String(i).repeat(64) })) };
    let release!: () => void;
    const paused = new Promise<void>(resolve => { release = resolve; });
    let sent = 0;
    await page.route('**/api/v1/research/claude/**', async route => {
      if (route.request().method() === 'GET') return route.fulfill({ json: { plan, mcpChecks: {}, consistent: true, demo: false,
        asOf: stamp, topics: [{ id: 'MSFT', packet: view.packet, state: 'available', reference: null, relatedClaims: 0,
          feedState: 'ok', checkedAt: stamp, promptBytes: 210 }] } });
      sent++;
      await paused;
      return route.fulfill({ json: { outcome: 'unchanged', requests: 1, bodyBytes: 0 } });
    });
    await page.goto('/workspace/claude/board');
    const main = page.getByRole('main');
    await main.getByText(/当前筛选用量预估/).click();
    await main.getByLabel('选择微软公告').check();
    await main.getByLabel('选择美光公告').check();
    await main.getByRole('button', { name: '确认同步所选来源' }).click();
    await expect.poll(() => sent).toBe(1);
    if (mode === 'stop') await main.getByRole('button', { name: '停止后续同步' }).click();
    else await main.getByLabel('研究方向').selectOption({ label: '财报分析' });
    release();
    await expect(main).toContainText(mode === 'stop' ? '微软公告 原文未变。另有 1 个来源未执行' : '已停止后续同步');
    await expect(main.getByLabel('选择微软公告')).not.toBeChecked();
    expect(sent).toBe(1);
  });
}

test('TIC equal windows separate sector residuals and region reversals without new prompts', async ({ page }) => {
  const { view, sent } = await intercept(page);
  view.provider = 'tic';
  view.packet = { subject: '美国跨境证券资金', focus: 'flows', facts: [], demo: false };
  view.eligible = false;
  const row = (netPurchases: number) => [{ name: '合计', holdings: 18000, netPurchases, valuationChange: -500 }];
  view.flowHistory = ['10', '09', '08', '07', '06', '05'].map((month, i) => ({
    month: '2026-' + month + '-01', categories: row(i < 3 ? -300 : 200),
    segments: [
      { code: '99990', name: '境外官方机构', categories: row(-100) },
      { code: '42609', name: '日本', categories: row(i < 3 ? -50 : 50) },
      { code: '13005', name: '英国', categories: row(1000) },
    ],
  }));
  await page.setViewportSize({ width: 320, height: 750 });
  await page.goto('/workspace/claude?focus=flows');
  const main = page.getByRole('main');
  await main.getByText('比较相邻窗口的净买入变化').click();
  const split = main.getByRole('table', { name: '合计 · 境外部门拆分' });
  await expect(split.getByRole('row', { name: /合计减官方/ })).toContainText('-6.00');
  const regions = main.getByRole('table', { name: '合计 · 所列地区净买入' });
  await expect(regions).toContainText('英国');
  await main.getByRole('button', { name: '仅看买卖反转 · 1' }).click();
  await expect(regions).not.toContainText('英国');
  await expect(regions).toContainText('日本');
  await expect(regions).toContainText('转为净卖出');
  const file = page.waitForEvent('download');
  await main.getByRole('button', { name: '导出全部窗口对比 CSV' }).click();
  const csv = await readFile(await (await file).path(), 'utf8');
  expect(csv).toContain('"英国"');
  expect(csv).toContain('900,-600,-1500,是');
  await main.getByRole('button', { name: '1 个月', exact: true }).click();
  await expect(main).toContainText('有完整数据的所列地区未发生买卖反转');
  await main.getByText('查看完整研究提示词').click();
  await expect(main).toContainText(view.prompt);
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true);
  expect(sent).toEqual([]);
});

test('working capital scenarios are local and never part of an analysis submission', async ({ page }) => {
  const { view, sent } = await intercept(page);
  const pair = (symbol: string, source: string) => ['2026', '2025'].flatMap(year =>
    ['流动资产合计', '流动负债合计', '应收账款净额', '存货', '营运资金', '流动比率', '剔除应收与存货后覆盖倍数'].map((name, i) =>
      ({ ...fact(year, [75e6, 50e6, 15e6, 25e6, 25e6, 1.5, .7][i]), source, label: symbol + ' · ' + name,
        unit: i < 5 ? 'USD' : '倍', start: null })));
  view.packet = { subject: '营运资金与流动负债覆盖', focus: 'workingCapital', demo: false,
    facts: [...pair('AAPL', 'apple_ir'), ...pair('MSFT', 'microsoft_ir')] };
  view.provider = 'local';
  view.refreshable = false;
  await page.setViewportSize({ width: 390, height: 860 });
  await page.goto('/workspace/claude?focus=workingCapital');
  const main = page.getByRole('main');
  await main.getByText('试算应收和存货暂时无法变现的影响').click();
  const table = main.getByRole('table', { name: '应收与存货变现情景' });
  await expect(table).toContainText('1.5');
  await main.getByRole('slider', { name: /不计入的应收/ }).fill('50');
  await main.getByRole('slider', { name: /不计入的存货/ }).fill('100');
  await expect(table).toContainText('0.85');
  const file = page.waitForEvent('download');
  await main.getByRole('button', { name: '导出本期情景 CSV' }).click();
  const csv = await readFile(await (await file).path(), 'utf8');
  expect(csv).toContain('50,100,0.85,-7500000,1.5,0.7');
  expect(csv).not.toContain('2025-09-30');
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true);
  expect(sent).toEqual([]);
  await main.getByRole('checkbox', { name: /允许本次/ }).check();
  await main.getByRole('button', { name: '生成一次研判' }).click();
  await expect.poll(() => sent).toEqual([{ focus: 'workingCapital', instrument: null, packetId: view.packetId }]);
});

test('policy decomposition keeps adjacent windows disjoint and links each move to its evidence', async ({ page }) => {
  const { view, sent } = await intercept(page);
  view.provider = 'local';
  view.refreshable = false;
  view.refreshId = null;
  view.publicUsage.minRequests = view.publicUsage.maxRequests = 0;
  const days = ['2026-10-27', '2026-10-28', '2026-11-04'];
  const values = [4, 2, 4.03, 2.01, 4.01, 2.04, 3, 1, 2, -2, 3, -5];
  const facts = values.map((value, i) => ({
    source: 'treasury', label: '收益率', unit: i < 6 ? '%' : 'bp', filed: days[1], url: null, basis: '窗口',
    date: days[i < 6 ? Math.floor(i / 2) : i < 9 ? 1 : 2], start: i < 6 ? null : i < 9 ? days[0] : days[1], value,
  }));
  view.packet = { focus: 'policyPath', subject: '议息前后十年期美债', facts, demo: false };
  await page.setViewportSize({ width: 390, height: 844 });
  await page.goto('/workspace/claude?focus=policyPath');
  const table = page.getByRole('table', { name: '议息前后十年期收益率的两段变化' });
  await expect(table).toContainText('部分抵消');
  await expect(table).toContainText('同向延续');
  await expect(table).toContainText('反向超过');
  await expect(table.getByRole('link', { name: '-5' })).toHaveAttribute('href', '#fact-E12');
  await expect(page.getByRole('button', { name: /同步财政部数据|同步美联储日历/ })).toHaveCount(0);
  const file = page.waitForEvent('download');
  await page.getByRole('button', { name: '导出窗口 CSV' }).click();
  const csv = await readFile(await (await file).path(), 'utf8');
  expect(csv).toContain('"2026-10-28","名义收益率","2026-10-27","2026-11-04",3,-2,1,"部分抵消","E7","E10"');
  expect(sent).toEqual([]);
});

test('lowers public caps locally, clears paid consent and does not overwrite a concurrent change', async ({ page }) => {
  const { view, sent } = await intercept(page);
  const server = { callMicros: 100000, dailyRequests: 24, monthlyRequests: null, dailyMicros: 500000, monthlyMicros: null };
  const blank = { callMicros: null, dailyRequests: null, monthlyRequests: null, dailyMicros: null, monthlyMicros: null };
  let data = { server, limits: { ...blank } as Record<string, number | null>, effective: { ...server }, revision: '0'.repeat(32), editable: true };
  let reads = 0;
  const writes: unknown[] = [];
  await page.route('**/api/v1/research/claude/limits', async r => {
    if (r.request().method() === 'GET') {
      reads++;
      return r.fulfill({ json: data });
    }
    expect(r.request().method()).toBe('PUT');
    expect(r.request().headers()['x-richman-action']).toBe('research');
    const body = r.request().postDataJSON();
    writes.push(body);
    if (writes.length > 1) return r.fulfill({ status: 409, json: { detail: 'claude_limits_changed' } });
    data = { ...data, limits: body.limits, effective: { ...server, ...body.limits }, revision: '1'.repeat(32) };
    view.packetId = 'f'.repeat(64);
    view.refreshable = false;
    view.refreshId = null;
    view.budget.dailyLimitUsd = 0;
    view.publicUsage.dailyLimit = 0;
    return r.fulfill({ json: data });
  });
  await page.setViewportSize({ width: 320, height: 844 });
  await page.goto(route);
  expect(reads).toBe(0);
  const main = page.getByRole('main');
  await main.getByRole('checkbox', { name: /允许本次/ }).check();
  await main.getByText('设置本库限额与暂停').click();
  const button = main.getByRole('button', { name: '保存本库限额' });
  const amount = main.getByLabel('每月模型预算（美元）');
  await expect(button).toBeDisabled();
  await amount.fill('.1000001');
  await expect(main.getByText(/尚未保存 · 按本页/)).toHaveCount(0);
  await expect(amount).toHaveAttribute('aria-invalid', 'true');
  await expect(button).toBeDisabled();
  await amount.clear();
  await main.getByLabel('每日模型预算（美元）').fill('0.399999');
  await expect(main.getByText(/尚未保存 · 按本页/)).toContainText('调用模型 3 次');
  await amount.fill('.123456');
  await main.getByRole('button', { name: '填入暂停值' }).click();
  await expect(main.getByText(/尚未保存 · 按本页/)).toContainText('请求数据 0 次');
  await expect(button).toBeEnabled();
  expect(writes).toEqual([]);
  await button.click();
  await expect(main.getByText(/已暂停新研判/)).toBeVisible();
  expect(writes).toEqual([{ revision: '0'.repeat(32), limits: {
    callMicros: null, dailyRequests: 0, monthlyRequests: null, dailyMicros: 0, monthlyMicros: 123456,
  } }]);
  await expect(main.getByRole('button', { name: '同步微软公告' })).toBeDisabled();
  await expect(main.getByRole('checkbox', { name: /允许本次/ })).toHaveCount(0);
  await main.getByRole('button', { name: '仅清除本库模型限额' }).click();
  await expect(amount).toHaveValue('');
  await expect(main.getByLabel('每日模型预算（美元）')).toHaveValue('');
  await expect(main.getByLabel('每日数据请求', { exact: false }).first()).toHaveValue('0');
  await main.getByRole('button', { name: '全部沿用服务器' }).click();
  await expect(main.getByText(/限额将提高/)).toBeVisible();
  await button.click();
  await expect(main.getByText(/未覆盖/)).toBeVisible();
  await main.getByRole('button', { name: '重新读取限额' }).click();
  await expect(amount).toHaveValue('0.123456');
  expect(reads).toBe(2);
  expect(writes).toHaveLength(2);
  expect(sent).toEqual([]);
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true);
});

test('loads the next comparator on demand and rejects a restated cash bridge even at unchanged FCF', async ({ page }) => {
  const { sent } = await intercept(page);
  const url = fact('2026', 0).url;
  const cashBaseline = { quarter: '2026-09-30', prior: '2025-09-30', url,
    profit: 20e6, cash: 12e6, operating: 20e6, capex: 8e6, principal: null,
    priorProfit: 10e6, priorCash: 5e6, priorOperating: 8e6, priorCapex: 3e6, priorPrincipal: null,
    operandRefs: ['E5', 'E6', 'E7', 'E8'], refs: ['E1', 'E2', 'E3', 'E4'] };
  const report = { ...result.reading, createdAt: result.createdAt, id: result.id, model, focus: 'quality',
    subject: 'XNAS:MSFT', evidence: 'unchanged', checks: [], cashBaseline, nextQuarter: null };
  const rows = ['2026-09-30', '2026-06-30', '2026-03-31', '2025-12-31'].map(period => ({
    period, url, imported: true, collectedAt: stamp,
    current: { end: period, net: 20e6 }, prior: { end: Number(period.slice(0, 4)) - 1 + period.slice(4), net: 10e6 },
    cash: { basis: 'direct', baseUrl: null,
      current: { operatingCash: 20e6, purchases: 8e6, principal: null, freeCash: 12e6 },
      prior: { operatingCash: 8e6, purchases: 3e6, principal: null, freeCash: 5e6 } },
  }));
  const requests: string[] = [];
  await page.route('**/api/v1/research/claude/review', r => r.fulfill({ json: [report] }));
  await page.route('**/api/v1/research/claude/quarters*', r => {
    requests.push(r.request().method());
    return r.fulfill({ json: { rows, anchor: rows[0].period, continuous: true, annualConflict: false,
      instrument: report.subject, gaps: [] } });
  });
  await page.setViewportSize({ width: 320, height: 760 });
  await page.goto('/workspace/claude/review');
  const main = page.getByRole('main');
  const disclosure = main.getByText('用本机公告试算下一季同比改善门槛');
  await expect(disclosure).toBeVisible();
  expect(requests).toEqual([]);
  await disclosure.click();
  await expect(main).toContainText('对照季末 2025-12-31');
  await expect(main).toContainText('经营现金流至少 21');
  await main.getByRole('slider', { name: /假设净利润/ }).press('End');
  await expect(main).toContainText('自由现金流至少 133');
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true);
  rows[0].cash.current.operatingCash++;
  rows[0].cash.current.purchases++;
  await main.getByRole('button', { name: '重读归档' }).click();
  await expect(main).toContainText('暂停试算');
  await expect(main.getByRole('slider')).toHaveCount(0);
  expect(requests).toEqual(['GET', 'GET']);
  await disclosure.click();
  await expect(main.getByText(/暂停试算/)).toHaveCount(0);
  rows[0].cash.current.operatingCash--;
  rows[0].cash.current.purchases--;
  await disclosure.click();
  await expect(main).toContainText('经营现金流至少 21');
  expect(requests).toEqual(['GET', 'GET', 'GET']);
  expect(sent).toEqual([]);
});

test('compares shared-origin plans locally and resets the selection when the topic filter changes', async ({ page }) => {
  await page.setViewportSize({ width: 320, height: 830 });
  const rows = [
    ['curve', 'curve'], ['realRates', 'realRates'], ['MSFT', 'quality'], ['MSFT.cash', 'cash'], ['MSFT.balance', 'balance'],
  ].map(([id, focus]) => ({ id, packet: { ...preview().packet, focus }, state: 'available', reference: null,
    feedState: 'ok', checkedAt: stamp, promptBytes: 210 }));
  const sources = [
    { provider: 'treasury', maxRequests: 1, topicIds: ['curve', 'realRates'] },
    { provider: 'tips', maxRequests: 1, topicIds: ['realRates'] },
    { provider: 'microsoft_ir', maxRequests: 2, topicIds: ['MSFT', 'MSFT.cash', 'MSFT.balance'] },
  ].map((s, i) => ({ ...s, subject: 'XNAS:MSFT', focus: 'quality', minRequests: 1,
    availability: 'ready', latestDates: [], refreshId: String(i).repeat(64) }));
  const sent: string[] = [];
  await page.route('**/api/v1/research/claude/**', async r => {
    if (r.request().method() !== 'GET') sent.push(r.request().method());
    return r.fulfill({ json: { plan: { remainingCalls: 2, callLimitUsd: .1, remainingRequests: 3, sources },
      mcpChecks: {}, consistent: true, demo: false, asOf: stamp, topics: rows } });
  });
  await page.goto('/workspace/claude/board');
  const main = page.getByRole('main');
  const plan = main.getByText('按请求预算比较来源组合');
  await main.getByText(/当前筛选用量预估/).click();
  await plan.click();
  const select = main.getByLabel('请求上限与最多覆盖主题');
  await expect(select.locator('option')).toHaveText(['最多 1 次 · 覆盖 1 个主题', '最多 2 次 · 覆盖 3 个主题', '最多 3 次 · 覆盖 4 个主题']);
  const apply = main.getByRole('button', { name: '按此组合替换勾选' });
  await expect(main.getByRole('button', { name: '确认同步所选来源' })).toHaveCount(0);
  await apply.click();
  await expect(main.getByLabel('选择美债曲线')).toBeChecked();
  await expect(apply).toBeDisabled();
  await select.selectOption('2');
  await expect(main.getByLabel('选择微软公告')).not.toBeChecked();
  await apply.click();
  await expect(main.getByLabel('选择微软公告')).toBeChecked();
  await expect(main.getByLabel('选择美债曲线')).not.toBeChecked();
  await expect(main.getByText('已选 1 个 · 最多 2 次请求')).toBeVisible();
  await main.getByLabel('研究方向').selectOption({ label: '宏观与政策' });
  await expect(main.getByRole('button', { name: '确认同步所选来源' })).toHaveCount(0);
  await plan.click();
  await expect(select.locator('option')).toHaveText(['最多 1 次 · 覆盖 1 个主题', '最多 2 次 · 覆盖 2 个主题']);
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true);
  expect(sent).toEqual([]);
});
