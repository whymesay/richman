import { expect, test } from '@playwright/test';
import type { EarningsCalendar, EarningsCalendarRow } from '../src/research/contract';

test('reads archived earnings estimates and evaluates a later holdout', async ({ page }) => {
  await page.goto('/earnings?start=2026-01-01&end=2026-12-01');
  const main = page.getByRole('main');
  await expect(main.getByRole('heading', { name: '财报与预期' })).toBeVisible();
  const calendar = main.getByRole('table', { name: '财报日程与一致预期' });
  const november = calendar.getByRole('row', { name: /2026-11-03/ });
  await expect(november.getByRole('link', { name: 'AAPL' })).toHaveAttribute('href', '/stocks/XNAS%3AAAPL');
  await expect(november.getByText('本地样例')).toBeVisible();
  await expect(november).toContainText('EPS −16.00%');
  await expect(november).toContainText('营收 −4.00%');
  await expect(november).toContainText('EPS +2.04%');
  await expect(november.getByText(/归档 2026-11-01/)).toBeVisible();
  await expect(november.getByText(/首次观察 2026-11-03/)).toBeVisible();

  await main.getByRole('combobox', { name: '日历标的' }).selectOption('XNAS:AAPL');
  await main.getByRole('button', { name: '应用筛选' }).click();
  await expect(page).toHaveURL(/instrument=XNAS%3AAAPL/);
  await expect(calendar.getByRole('rowheader')).toHaveCount(4);
  const refreshed = page.waitForResponse((response) => response.url().endsWith('/api/v1/research/earnings/refresh') && response.ok());
  await main.getByRole('button', { name: '刷新日历与归档' }).click();
  await refreshed;
  await expect(november).toBeVisible();

  const split = main.getByLabel('较早样本截止日（美东，含当天）');
  const run = main.getByRole('button', { name: '运行预期差回放' });
  await expect(main.getByRole('combobox', { name: '回放标的' })).toHaveValue('XNAS:AAPL');
  await split.fill('2026-07-01');
  await main.getByLabel('每边费用（基点）').fill('3');
  await run.click();
  const groups = main.getByRole('table', { name: '预期差研究分组统计' });
  await expect(groups.getByRole('row', { name: /^较早样本/ }).getByRole('cell').first()).toHaveText('2');
  await expect(groups.getByRole('row', { name: /^样本外/ }).getByRole('cell').first()).toHaveText('2');
  await expect(main.getByText('每边费用 3 基点')).toBeVisible();
  await expect(page).toHaveURL(/studyInstrument=XNAS%3AAAPL&splitDate=2026-07-01&horizon=5&feeBpsPerSide=3/);

  await split.fill('2026-08-04');
  await expect(groups).toHaveCount(0);
  await expect(main.getByText('参数已更改，请重新运行回放。')).toBeVisible();
  await run.click();
  await expect(groups.getByRole('row', { name: /^样本外/ }).getByRole('cell').first()).toHaveText('1');
  await main.getByText('排除原因（1 条）', { exact: true }).click();
  const exclusions = main.getByRole('table', { name: '未进入回放的财报' });
  await expect(exclusions.getByRole('row', { name: /2026-08-04/ })).toContainText('样本窗口跨越留出边界');

  await page.goBack();
  await expect(split).toHaveValue('2026-07-01');
  await expect(groups.getByRole('row', { name: /^样本外/ }).getByRole('cell').first()).toHaveText('2');
});

test('restores a study range independently of calendar filters and clears the study for another instrument', async ({ page }) => {
  await page.goto('/earnings?instrument=XNAS%3AAAPL&start=2026-10-01');
  const main = page.getByRole('main');
  const range = main.getByRole('group', { name: /财报日期范围/ });
  const result = main.getByRole('region', { name: '财报预期差回放结果' });
  await main.getByLabel('较早样本截止日（美东，含当天）').fill('2026-07-01');
  await main.getByLabel('观察期限（交易日）').fill('3');
  await range.getByLabel('开始日期').fill('2026-01-01');
  await range.getByLabel('结束日期').fill('2026-09-30');
  await main.getByRole('button', { name: '运行预期差回放' }).click();
  await expect(result).toContainText('2026-01-01 至 2026-09-30');
  await expect(page).toHaveURL(/studyStart=2026-01-01&studyEnd=2026-09-30/);
  await page.reload();
  await expect(result.getByRole('heading', { name: 'AAPL · 3 个交易日' })).toBeVisible();
  await expect(result).toContainText('候选 3');
  await expect(range.getByLabel('结束日期')).toHaveValue('2026-09-30');
  await expect(main.getByRole('group', { name: /筛选公布日期/ }).getByLabel('开始日期')).toHaveValue('2026-10-01');
  await main.getByRole('combobox', { name: '日历标的' }).selectOption('XNAS:MU');
  await main.getByRole('button', { name: '应用筛选' }).click();
  await expect(main.getByRole('combobox', { name: '回放标的' })).toHaveValue('XNAS:MU');
  await expect(page).not.toHaveURL(/studyInstrument/);
  await expect(result).toHaveCount(0);
  await page.goBack();
  await expect(result.getByRole('heading', { name: 'AAPL · 3 个交易日' })).toBeVisible();
});

test('cancels a pending replay and allows retrying the same parameters after a failure', async ({ page }) => {
  let release = () => {};
  const gate = new Promise<void>((resolve) => { release = resolve; });
  let attempts = 0;
  const studyApi = '**/api/v1/research/earnings/study?*';
  await page.route(studyApi, async (route) => {
    attempts++;
    if (attempts === 1) {
      await gate;
      await route.continue();
    } else if (attempts === 2) {
      await route.fulfill({ status: 503 });
    } else await route.continue();
  });
  await page.goto('/earnings?instrument=XNAS%3AAAPL');
  const run = page.getByRole('button', { name: '运行预期差回放' });
  await page.getByLabel('较早样本截止日（美东，含当天）').fill('2026-07-01');
  try {
    await run.click();
    await expect.poll(() => attempts).toBe(1);
    await page.getByRole('button', { name: '取消回放' }).click();
    await expect(page.getByText('回放已取消。')).toBeVisible();
    await run.click();
    await expect(page.getByRole('alert')).toContainText('暂时无法计算预期差');
  } finally {
    release();
  }
  await run.click();
  await expect(page.getByRole('table', { name: '预期差研究分组统计' })).toBeVisible();
  await expect(page.getByRole('alert')).toHaveCount(0);
});

test('distinguishes issuer confirmation from the estimate provider and shows independent source status', async ({ page }) => {
  const checkedAt = '2026-12-07T03:00:00Z';
  const confirmationUrl = 'https://investors.micron.com/news/press-release/2026/Micron-Technology-to-Report-Fiscal-First-Quarter-Results-on-December-17-2026/default.aspx';
  const base: EarningsCalendarRow = {
    id: 'alpha-mu', instrumentId: 'XNAS:MU', symbol: 'MU', date: '2026-12-17', scheduledTime: null, confirmed: true,
    fiscalYear: 2027, fiscalPeriod: 'Q1', fiscalDateEnding: '2026-11-30', currency: 'USD', epsMethod: null,
    estimatedEps: 12, estimatedRevenue: null, actualEps: null, actualRevenue: null, vendorUpdatedAt: null,
    source: 'alpha_vantage:earnings', sourceUrl: 'https://www.alphavantage.co/documentation/#earnings-calendar', confirmationUrl,
    comparison: { epsSurprisePct: null, revenueSurprisePct: null, epsRevisionPct: null, revenueRevisionPct: null },
    actualAvailableAt: null, estimate: null, estimateHistory: [],
  };
  const data: EarningsCalendar = {
    status: 'ok', checkedAt,
    sources: [
      { source: 'issuer', checkedAt, status: 'ok' },
      { source: 'alpha_vantage:earnings', checkedAt, status: 'ok' },
      { source: 'finnhub:earnings', checkedAt, status: 'rate_limited' },
      { source: 'massive:benzinga', checkedAt: null, status: 'not_configured' },
    ],
    rows: [base, { ...base, id: 'finnhub-aapl', instrumentId: 'XNAS:AAPL', symbol: 'AAPL', confirmed: false,
      confirmationUrl: null, source: 'finnhub:earnings', sourceUrl: 'https://finnhub.io/docs/api/earnings-calendar', epsMethod: 'adj' }],
  };
  await page.route('**/api/v1/research/earnings?*', (route) => route.fulfill({ json: data }));
  await page.goto('/earnings?start=2026-12-01');
  const calendar = page.getByRole('table', { name: '财报日程与一致预期' });
  await expect(page.getByRole('link', { name: '运行 AAPL 样例' })).toHaveCount(0);
  const micron = calendar.getByRole('row', { name: /^MU/ });
  await expect(micron.getByRole('link', { name: '公司已确认' })).toHaveAttribute('href', confirmationUrl);
  await expect(micron.getByRole('link', { name: 'Alpha Vantage' })).toHaveAttribute('href', base.sourceUrl!);
  await expect(micron).toContainText('期末 2026-11-30');
  await expect(micron).toContainText('EPS 口径未披露');
  const apple = calendar.getByRole('row', { name: /^AAPL/ });
  await expect(apple.getByRole('link', { name: 'Finnhub' })).toBeVisible();
  await expect(apple.getByRole('link', { name: '公司已确认' })).toHaveCount(0);
  await expect(apple).toContainText('非 GAAP');
  const sources = page.getByRole('list', { name: '财报采集来源' });
  await expect(sources).toContainText('发行方公告 · 采集正常');
  await expect(sources).toContainText('Finnhub · 来源请求受限');
  await expect(sources).toContainText('Benzinga · 尚未配置');

  data.status = 'not_configured';
  data.rows = [];
  data.sources = [{ source: 'issuer', checkedAt, status: 'ok' }];
  await page.reload();
  await expect(page.getByText(/来源设置配置 Finnhub 或 Alpha Vantage/)).toBeVisible();
  await expect(page.getByRole('button', { name: '刷新日历与归档' })).toBeEnabled();
});

test('offers a runnable example for the offline archive with a visible date range', async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 844 });
  await page.goto('/earnings');
  await expect(page.getByText(/过去 14 天至未来 45 天/)).toBeVisible();
  await page.getByRole('link', { name: '运行 AAPL 样例' }).click();
  await expect(page).toHaveURL(/splitDate=2026-07-01.*#earnings-study$/);
  await expect(page.getByRole('heading', { name: '财报预期差回放', exact: true })).toBeInViewport();
  const result = page.getByRole('region', { name: '财报预期差回放结果' });
  await expect(result).toContainText('有效 4 / 候选 4');
  await expect(result).toContainText('2026-01-01 至 2026-11-30');
  await expect(page.getByRole('table', { name: '财报日程与一致预期' }).getByRole('rowheader')).toHaveCount(4);
  await page.goBack();
  await expect(page.getByRole('region', { name: '财报预期差回放结果' })).toHaveCount(0);
});
