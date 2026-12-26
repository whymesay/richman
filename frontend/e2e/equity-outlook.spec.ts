import { expect, test } from '@playwright/test';
import type { Page } from '@playwright/test';
import type { MarketBoard, Overview } from '../src/stocks/contract';
import type { OpinionBook } from '../src/research/contract';
import type { QualityScreen } from '../src/research/company/contract';

const overview = '/api/v1/instruments/XNAS%3AAAPL/overview';
const apple = '/stocks/XNAS%3AAAPL';
const opinions = '/api/v1/research/equity-opinions';
const companies = '/api/v1/research/companies/quality';
const boardPath = '/api/v1/instruments/board?assetClass=equity';

async function fits(page: Page) {
  await page.evaluate(() => document.fonts.ready);
  expect(await page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth)).toBeLessThanOrEqual(1);
  const clipped = await page.locator('.md-filters, .eq-toggle, .rb-controls, .rb-table tbody td, .rb-table tbody th, .rb-table .rb-number, .op-bridge, .eq-panel, .eq-heading')
    .evaluateAll(items => items.filter(el => el.clientWidth && el.scrollWidth - el.clientWidth > 1)
      .map(el => [el.className, el.textContent?.slice(0, 50)]));
  expect(clipped).toEqual([]);
}

test('目录只加载列表和压缩字体，趋势按全目录筛选，个股可从依据和历史样本返回原位', async ({ page }) => {
  const paths: string[] = [];
  page.on('request', request => paths.push(new URL(request.url()).pathname));
  await page.goto('/stocks');
  const screen = page.getByRole('group', { name: '美股多空筛选' });
  await screen.getByRole('button', { name: /^看空/ }).click();
  await expect(page).toHaveURL('/stocks?bias=bearish');
  const table = page.getByRole('table', { name: '美股行情列表' });
  await expect(table.getByRole('rowheader')).toHaveCount(2);
  await expect(table.getByRole('link', { name: /MRVL · 看空/ })).toBeVisible();
  await page.evaluate(() => document.fonts.ready);
  expect(paths.some(path => /\/(?:StocksPage|BoardComparison|ResearchBoard)-.*\.js$|\.ttf$|\/quality$|\/overview$/.test(path))).toBe(false);
  expect(paths.filter(path => path.endsWith('noto-sans-sc-ui.woff2'))).toHaveLength(1);
  const link = table.getByRole('link', { name: /AAPL · 看空，查看趋势依据/ });
  await link.click();
  await expect(page).toHaveURL(apple + '?study=trend');
  const panel = page.getByRole('region', { name: '多空研究' });
  await expect(panel.getByRole('button', { name: /^20 日趋势 看空/ })).toHaveAttribute('aria-expanded', 'true');
  await expect(panel).toContainText('SMA20 · 128.9795');
  await expect(panel).toContainText('低于 127.1698');
  await expect(panel).toContainText('高于 129.0111');
  await expect(panel).toContainText('20 日相对 SPY');
  const reference = panel.getByRole('button', { name: /^2026-10-30 收盘/ });
  await reference.click();
  await expect(page.locator('#stock-reading-title')).toHaveText('2026-10-30 日 K');
  const back = page.getByRole('button', { name: '返回多空研究' });
  await back.click();
  await expect(reference).toBeFocused();
  await panel.getByRole('button', { name: /^历史检验/ }).click();
  await expect(panel).toContainText('看空样本7 段');
  const bars = panel.getByRole('group', { name: /样本涨跌/ }).getByRole('button');
  await expect(bars).toHaveCount(7);
  await expect(panel).toContainText('较 SPY 涨跌差中位数');
  await expect(panel).toContainText('/ 7 段可比样本');
  await expect(panel).toContainText('区间最低');
  await bars.first().focus();
  const inspect = panel.getByRole('button', { name: /日 K ↗/ });
  const signalDate = (await inspect.innerText()).slice(0, 10);
  await inspect.click();
  await expect(page.locator('#stock-reading-title')).toContainText(signalDate);
  await back.click();
  await expect(inspect).toBeFocused();
  await panel.getByRole('button', { name: '20 个交易日' }).click();
  await panel.getByRole('group', { name: '历史方向' }).getByRole('button', { name: '全部' }).click();
  await expect(bars).toHaveCount(10);
  await panel.getByText('查看 10 段样本的日期与价格').click();
  await expect(panel.getByRole('table', { name: '历史检验明细' }).getByRole('rowheader')).toHaveCount(10);
  await page.getByRole('link', { name: '返回美股行情' }).click();
  await expect(page).toHaveURL('/stocks?bias=bearish');
  await expect(link).toBeFocused();
  await page.goto('/crypto?bias=bearish');
  await expect(page.getByRole('table', { name: '加密货币行情列表' })).toBeVisible();
  await expect(screen).toHaveCount(0);
  await expect(page.getByRole('button', { name: '研究对照' })).toHaveCount(0);
});

test('研究对照批量读取报表，允许组合经营与多空筛选、核对利润和现金变动、按日期进入日历', async ({ page }) => {
  const reads: string[] = [];
  page.on('request', req => { if (req.url().endsWith('/quality')) reads.push(new URL(req.url()).pathname); });
  await page.goto('/stocks');
  await page.getByRole('button', { name: '研究对照' }).click();
  const table = page.getByRole('table', { name: '多空与经营对照' });
  await expect(table.getByRole('rowheader')).toHaveCount(12);
  await page.getByRole('button', { name: /^价格与经营相反/ }).click();
  await expect(table.getByRole('rowheader')).toHaveCount(2);
  await page.getByRole('combobox', { name: '经营筛选' }).selectOption('weakening');
  await page.getByRole('button', { name: /^看多/ }).click();
  await expect(table.getByRole('rowheader')).toHaveCount(1);
  const filing = table.getByRole('link', { name: /AMZN · 经营走弱/ });
  await expect(filing).toBeVisible();
  await expect(table).toContainText('看多');
  await page.getByRole('combobox', { name: '研究排序' }).selectOption('relative');
  await expect(page).toHaveURL(/view=research&co=opposed&fund=weakening&bias=bullish&rank=relative/);
  expect(reads).toEqual([companies]);
  const url = page.url();
  await filing.click();
  const panel = page.getByRole('region', { name: '多空研究' });
  await expect(panel).toContainText('财报与价格趋势方向相反');
  await expect(panel).toContainText('费用率变化贡献');
  await panel.getByText('核对两期报表与计算口径').click();
  await expect(panel.getByRole('table', { name: '同期财报明细' })).toContainText('毛利润');
  await page.getByRole('link', { name: '返回美股行情' }).click();
  await expect(page).toHaveURL(url);
  await page.getByRole('combobox', { name: '经营筛选' }).selectOption('');
  await page.getByRole('button', { name: /^利润与现金流相反/ }).click();
  await expect(table).toContainText('利润升、现金流降');
  await table.getByRole('link', { name: /GOOGL · 经营改善/ }).click();
  await expect(panel).toContainText(/营业利润增加 .*自由现金流却减少/);
  await expect(panel).toContainText('经营现金流同比 +563，资本开支同比 +1,661');
  await expect(panel).toContainText('新增资本开支超过新增经营现金流');
  await page.getByRole('link', { name: '返回美股行情' }).click();
  await page.getByRole('button', { name: /^30 天内财报/ }).click();
  await expect(page.getByText('没有符合条件的公司')).toBeVisible();
  await page.getByRole('button', { name: '清除筛选' }).click();
  await expect(page).toHaveURL('/stocks?view=research');
  await page.getByRole('button', { name: /^30 天内财报/ }).click();
  const calendar = table.getByRole('link', { name: /^AAPL 财报/ });
  const date = (await calendar.getAttribute('aria-label'))!.split(' ')[2];
  await calendar.click();
  await expect(page.getByRole('combobox', { name: '日历标的' })).toHaveValue('XNAS:AAPL');
  const range = page.getByRole('group', { name: /筛选公布日期/ });
  await expect(range.getByLabel('开始日期')).toHaveValue(date);
  await expect(range.getByLabel('结束日期')).toHaveValue(date);
});

test('个人看多看空独立保留，两个页面冲突时保护草稿，预测验证不代填概率', async ({ page, context }) => {
  const stock = '/stocks/XNYS%3AIBM?study=opinion';
  const other = await context.newPage();
  const mayEdit = (target: Page) => target.getByRole('group', { name: '选择个人方向' });
  const reason = (target: Page) => target.getByRole('textbox', { name: /理由与失效条件/ });
  const note = '仅供本地检验的现金流复核记录';
  await Promise.all([page.goto(stock), other.goto(stock)]);
  await expect(mayEdit(page)).toBeVisible();
  await expect(mayEdit(other)).toBeVisible();
  await mayEdit(page).getByRole('button', { name: '看空' }).click();
  await reason(page).fill(note);
  await page.getByRole('button', { name: '保存观点' }).click();
  await expect(page.getByText('已保存看空观点')).toBeVisible();
  await expect(page.getByRole('button', { name: /^我的观点 看空/ })).toContainText('与趋势相反');
  await mayEdit(other).getByRole('button', { name: '看多' }).click();
  await reason(other).fill('未提交的第二页意见');
  await other.getByRole('button', { name: '保存观点' }).click();
  await expect(other.getByRole('alert')).toContainText('另一个页面已修改此观点');
  await expect(reason(other)).toHaveValue('未提交的第二页意见');
  await other.getByRole('button', { name: '读取最新记录并保留草稿' }).click();
  await expect(other.locator('.eq-revisions li').first()).toContainText(note);
  await expect(reason(other)).toHaveValue('未提交的第二页意见');
  await other.getByRole('button', { name: '恢复已存版本' }).click();
  await expect(reason(other)).toHaveValue(note);
  const response = await page.request.get(opinions);
  expect(response.headers()['cache-control']).toContain('no-store');
  const book: OpinionBook = await response.json();
  expect(book.entries.find(e => e.instrumentId === 'XNYS:IBM')).toMatchObject({ direction: 'bearish', note: null });
  await page.reload();
  await expect(reason(page)).toHaveValue(note);
  await page.getByRole('link', { name: /将已保存方向带入预测验证/ }).click();
  const form = page.getByRole('region', { name: '记录预测' });
  await expect(form.locator('[name=direction]')).toHaveValue('bearish');
  await expect(form.locator('[name=instrumentId]')).toHaveValue('XNYS:IBM');
  await expect(form.locator('[name=probability]')).toHaveValue('');
  expect(decodeURIComponent(page.url())).not.toContain(note);
  await page.goto('/stocks?bias=myBearish');
  const link = page.getByRole('link', { name: /IBM · 看多，查看趋势依据，我看空/ });
  await expect(link).toBeVisible();
  await page.getByRole('button', { name: /^与我相反/ }).click();
  await expect(page).toHaveURL('/stocks?bias=myOpposed');
  await expect(link).toBeVisible();
  await link.click();
  await page.getByRole('button', { name: /^我的观点/ }).click();
  await mayEdit(page).getByRole('button', { name: '看多' }).click();
  await page.getByRole('button', { name: '保存观点' }).click();
  await expect(page.getByText('已保存看多观点')).toBeVisible();
  await page.getByRole('button', { name: '清除标记' }).click();
  await expect(page.getByText(/已清除标记，历史版本已保留/)).toBeVisible();
  await page.reload();
  await page.getByRole('button', { name: /^我的观点/ }).click();
  await expect(reason(page)).toHaveValue('');
  await expect(page.locator('.eq-revisions li').first()).toContainText('已清除');
  await expect(page.locator('.eq-revisions li').last()).toContainText(note);
  await other.close();
});

test('窄屏直接显示经营和股价对照，日 K 依据、财报和标记都可在深浅模式阅读', async ({ page }) => {
  await page.goto('/stocks?view=research');
  const table = page.getByRole('table', { name: '多空与经营对照' });
  await expect(table).toBeVisible();
  for (const width of [1280, 960, 768, 681, 390, 360, 320]) {
    await page.setViewportSize({ width, height: 812 });
    await fits(page);
    if (width < 650) {
      const first = table.locator('tbody tr').first();
      await expect(first.getByText('自由现金流增减')).toBeVisible();
      expect(await first.locator('.rb-filing time').evaluate(el => el.getClientRects().length)).toBe(1);
      expect(await table.evaluate(node => node.scrollWidth - node.clientWidth)).toBeLessThanOrEqual(1);
      await expect(first.getByText('20 日涨跌')).toBeInViewport();
    }
  }
  await page.goto(apple + '?study=trend');
  const panel = page.getByRole('region', { name: '多空研究' });
  await expect(panel).toContainText('利润率');
  for (const width of [320, 390, 760, 1280]) {
    await page.setViewportSize({ width, height: 812 });
    if (width === 760) await page.getByRole('button', { name: '切换至浅色模式' }).click();
    for (const title of ['20 日趋势', '财报拆解', '历史检验', '我的观点']) {
      const button = panel.getByRole('button', { name: new RegExp('^' + title) });
      if (await button.getAttribute('aria-expanded') !== 'true') await button.click();
      await expect(button).toHaveAttribute('aria-expanded', 'true');
      await fits(page);
    }
  }
});

test('研究对照按需只查缺失的 SPY，同期 21 个收盘价即可比较，不要求基准也有趋势', async ({ page }) => {
  const board: MarketBoard = await (await page.request.get(boardPath)).json();
  board.dataMode = 'live';
  board.rows.forEach(row => { row.source = 'alpaca'; });
  const spy = board.rows.find(row => row.symbol === 'SPY')!;
  const reference = { ...spy, signal: null };
  Object.assign(spy, { status: 'unavailable', closeHistory: [], source: null, return20Pct: null, signal: null, sessionDate: null });
  const paths: string[] = [];
  await page.route('**/api/v1/instruments/board?*', route => route.fulfill({ json: board }));
  await page.route('**' + companies, route => route.fulfill({ json: { demo: false, checkedAt: board.freshnessCheckedAt, rows: [] } }));
  await page.route('**/api/v1/instruments/*/daily', route => {
    paths.push(decodeURIComponent(new URL(route.request().url()).pathname));
    return route.fulfill({ json: reference });
  });
  await page.goto('/stocks?view=research&q=AAPL');
  const aapl = page.getByRole('table', { name: '多空与经营对照' }).getByRole('row', { name: /AAPL/ });
  const excess = aapl.locator('td:nth-child(5) .rb-number:last-child');
  await expect(excess).toHaveText(/—/);
  expect(paths).toEqual([]);
  await page.getByRole('button', { name: '补齐 SPY 日线' }).click();
  await expect(excess).toHaveText(/\d+\.\d+ pp/);
  await expect(page.getByText('本页趋势日线已齐全')).toBeVisible();
  expect(paths).toEqual(['/api/v1/instruments/ARCX:SPY/daily']);
});

test('过期、错位和跨模式数据不会冒充当前信号，财报读取失败可以单独重试', async ({ page }) => {
  const board: MarketBoard = await (await page.request.get(boardPath)).json();
  const detail: Overview = await (await page.request.get(overview)).json();
  const quality: QualityScreen = await (await page.request.get(companies)).json();
  board.watched = ['XNAS:MRVL'];
  board.rows.find(item => item.symbol === 'AAPL')!.status = 'stale';
  board.rows.find(item => item.symbol === 'AMZN')!.closeHistory.at(-1)!.close += 1;
  board.rows.find(item => item.symbol === 'SPY')!.closeHistory[5].sessionDate = '2024-01-02';
  quality.rows.find(item => item.instrumentId === 'XNAS:MRVL')!.comparisonAfter =
    board.rows.find(item => item.symbol === 'MRVL')!.sessionDate;
  detail.marketMeta.status = 'stale';
  await page.route('**/api/v1/instruments/board?*', route => route.fulfill({ json: board }));
  await page.route('**/api/v1/instruments/*/overview', route => route.fulfill({ json: detail }));
  let attempts = 0;
  await page.route('**' + companies, route => route.fulfill({
    json: attempts++ === 0 ? { ...quality, demo: !quality.demo } : quality,
  }));
  await page.goto('/stocks?view=research');
  await expect(page.getByText('暂时无法核对本地财报')).toBeVisible();
  await page.getByRole('button', { name: '重新读取财报' }).click();
  const table = page.getByRole('table', { name: '多空与经营对照' });
  await expect(table).toBeVisible();
  await expect(table.getByRole('row', { name: /MRVL/ })).toContainText('待财报后收盘');
  await expect(page.getByRole('button', { name: /^价格与经营相反/ })).toHaveText(/0$/);
  await expect(table.locator('tbody tr td:nth-child(5) .rb-number:last-child').first()).toHaveText(/—/);
  await page.getByRole('button', { name: /^待数据/ }).click();
  await expect(table.getByRole('rowheader')).toHaveCount(2);
  await expect(table.getByRole('link', { name: /AMZN · 待数据/ })).toBeVisible();
  await table.getByRole('link', { name: /AAPL · 待数据/ }).click();
  const panel = page.getByRole('region', { name: '多空研究' });
  await expect(panel.getByRole('button', { name: /^20 日趋势 待数据/ })).toContainText('日线已过期');
  await expect(panel.getByText('交叉验证与风险')).toHaveCount(0);
  await panel.getByRole('button', { name: /^我的观点/ }).click();
  await expect(panel.getByRole('group', { name: '选择个人方向' })).toBeVisible();
});

test('固定历史报告按当时快照解释，最新筛选隐藏过期信号和跨期个人观点', async ({ page }) => {
  const data = await (await page.request.get('/api/v1/research/screener')).json();
  const spy = data.rows.find((row: { symbol: string }) => row.symbol === 'SPY');
  spy.status = 'stale';
  await page.route('**/api/v1/research/screener*', route => route.fulfill({ json: data }));
  let reads = 0;
  await page.route('**' + opinions, route => { reads++; return route.continue(); });
  await page.goto('/screener?reportId=' + encodeURIComponent(data.reportId) + '&q=SPY');
  const panel = page.getByRole('group', { name: '美股多空筛选' });
  await expect(panel).toContainText('报告日趋势');
  const evidence = page.getByRole('button', { name: 'SPY 收盘趋势依据' });
  await evidence.click();
  await expect(page.locator('.screener-signal')).toContainText('SPY · ' + spy.sessionDate);
  expect(reads).toBe(0);
  await page.goto('/screener?q=SPY');
  await expect(panel).toContainText('20 日趋势');
  await expect(evidence).toHaveCount(0);
  await expect(page.getByRole('table', { name: '归档日线指标' })).toContainText('待数据');
  await page.goto('/watchlist?bias=bullish');
  await expect(page.getByRole('link', { name: /SPY · 看多，查看趋势依据/ }).first()).toBeVisible();
});
