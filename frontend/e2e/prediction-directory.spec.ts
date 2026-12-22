import { expect, test } from '@playwright/test';
import type { ListedMarket, MarketDetail, MarketHistory } from '../src/prediction-markets/contract';

const condition = `0x${'a'.repeat(64)}`;
const pathname = `/prediction-markets/${condition}`;
const market: ListedMarket = {
  conditionId: condition, question: '合成样例 A', source: 'polymarket', tradingStatus: 'open',
  eventTitle: null, eventSlug: null, marketSlug: null, marketUrl: null,
  marketEndUtc: '2026-12-22T20:10:00Z', outcomeLabels: ['Yes', 'No'],
  preview: { outcomePrices: [.27, .73], volume24h: 32000, updatedAt: '2026-12-02T20:00:00Z' },
};
const alternate: ListedMarket = {
  ...market, conditionId: `0x${'b'.repeat(64)}`, question: '合成样例 B',
  preview: { ...market.preview!, outcomePrices: [.51, .49], volume24h: 1800 },
};
const detail: MarketDetail = {
  ...market, resolutionStatus: 'pending', rulesText: '以本条离线规则为准。',
  clarifications: null, resolutionSourceName: null, resolutionSourceUrls: [], settlementResult: null,
  outcomes: [{ label: 'Yes', assetId: '1' }, { label: 'No', assetId: '2' }],
};

test('topic navigation loads once and preserves local price sorting, text and return focus on mobile', async ({ page }) => {
  const requests: string[] = [];
  await page.setViewportSize({ width: 390, height: 844 });
  await page.route(/\/api\/v1\/prediction-markets(\?[^/]+)?$/, route => {
    const url = new URL(route.request().url());
    requests.push(url.search);
    return route.fulfill({ json: url.searchParams.get('topic') === 'finance' ? [market, alternate] : [market] });
  });
  await page.route(`**/api/v1${pathname}`, route => route.fulfill({ json: detail }));
  await page.routeWebSocket(`**/api/v1/live${pathname}`, () => {});
  await page.goto('/prediction-markets');
  const nav = page.getByRole('navigation', { name: '市场分类' });
  const rows = page.getByRole('table', { name: '预测市场列表' }).getByRole('link');
  await expect(rows).toHaveCount(1);
  await nav.getByRole('link', { name: '金融' }).click();
  await expect(rows).toHaveCount(2);
  await page.getByLabel('市场排序').selectOption('balanced');
  await expect(rows.first()).toHaveText('合成样例 B');
  await expect(page.getByText('51%', { exact: true })).toBeVisible();
  await page.getByLabel('搜索市场、事件或条件 ID').fill('A');
  await expect(rows).toHaveCount(1);
  await expect(page).toHaveURL('/prediction-markets?topic=finance&sort=balanced&q=A');
  expect(requests).toEqual(['', '?topic=finance']);
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBeTruthy();
  await rows.first().click();
  await page.getByRole('link', { name: '返回预测市场' }).click();
  await expect(rows.first()).toBeFocused();
  await expect(nav.getByRole('link', { name: '金融' })).toHaveAttribute('aria-current', 'page');
  await expect(page.getByLabel('市场排序')).toHaveValue('balanced');
  await expect(page.getByLabel('搜索市场、事件或条件 ID')).toHaveValue('A');
});

test('history rejects a different outcome, retries, handles sparse data and never hides rules', async ({ page }) => {
  const requests: string[] = [];
  let mismatched = true;
  await page.route(`**/api/v1${pathname}`, route => route.fulfill({ json: detail }));
  await page.routeWebSocket(`**/api/v1/live${pathname}`, () => {});
  await page.route(`**/api/v1${pathname}/history?*`, route => {
    const url = new URL(route.request().url());
    requests.push(url.search);
    const selected = detail.outcomes[Number(url.searchParams.get('outcome'))];
    const interval = url.searchParams.get('interval') as MarketHistory['interval'];
    const payload: MarketHistory = {
      conditionId: condition, assetId: mismatched && selected.label === 'No' ? '1' : selected.assetId!,
      label: selected.label, interval,
      points: interval === '1d' ? [] : [
        { observedAt: '2026-12-01T18:30:00Z', price: .56, resolutionSeconds: 1800 },
        { observedAt: '2026-12-02T19:45:00Z', price: selected.label === 'Yes' ? .28 : .72, resolutionSeconds: 0 },
      ],
    };
    return route.fulfill({ json: payload });
  });
  await page.goto(pathname);
  const history = page.getByRole('region', { name: '历史价格' });
  const series = history.getByRole('slider');
  await expect(series).toHaveAccessibleName('查看 Yes 历史价格');
  await expect(series).toHaveAttribute('aria-valuetext', /2026-12-02 19:45 UTC，28.00 %，较期初 −28.00 个百分点/);
  await expect(history.getByText(/12\/01 18:30 – 12\/02 19:45 UTC/)).toBeVisible();
  await series.press('Home');
  await expect(series).toHaveAttribute('aria-valuetext', /56.00 %/);
  await history.getByRole('button', { name: 'No', exact: true }).click();
  const retry = history.getByRole('button', { name: '重试历史价格' });
  await expect(retry).toBeVisible();
  await expect(series).toHaveCount(0);
  await expect(page.getByText('以本条离线规则为准。')).toBeVisible();
  mismatched = false;
  await retry.click();
  await expect(series).toHaveAccessibleName('查看 No 历史价格');
  await expect(series).toHaveAttribute('aria-valuetext', /72.00 %/);
  await page.setViewportSize({ width: 360, height: 780 });
  await history.getByRole('button', { name: '24 小时' }).click();
  await expect(history.getByText(/价格记录不足/)).toBeVisible();
  await expect(series).toHaveCount(0);
  await history.getByRole('button', { name: '1 个月' }).click();
  await expect(series).toHaveAttribute('aria-valuetext', /72.00 %/);
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBeTruthy();
  expect(requests).toEqual(['?outcome=0&interval=1w', '?outcome=1&interval=1w', '?outcome=1&interval=1w',
    '?outcome=1&interval=1d', '?outcome=1&interval=1m']);
});

test('历史价格按缓存时效更新，失败时保留已有记录和选中时间', async ({ page }) => {
  await page.clock.install({ time: new Date('2026-12-02T21:00:00Z') });
  let reads = 0;
  const points = [
    { observedAt: '2026-12-02T19:00:00Z', price: .45, resolutionSeconds: 1800 },
    { observedAt: '2026-12-02T19:30:00Z', price: .51, resolutionSeconds: 1800 },
    { observedAt: '2026-12-02T20:00:00Z', price: .54, resolutionSeconds: 1800 },
  ];
  await page.route(`**/api/v1${pathname}`, route => route.fulfill({ json: detail }));
  await page.routeWebSocket(`**/api/v1/live${pathname}`, () => {});
  await page.route(`**/api/v1${pathname}/history?*`, route => {
    reads++;
    if (reads === 3) return route.fulfill({ status: 503 });
    return route.fulfill({ json: { conditionId: condition, assetId: '1', label: 'Yes', interval: '1w',
      points: reads === 1 || reads === 4 ? points.slice(0, 2) : points } });
  });
  await page.goto(pathname);
  const history = page.getByRole('region', { name: '历史价格' });
  const slider = history.getByRole('slider');
  await expect(history).toContainText('共 2 条记录');
  await slider.press('Home');
  await slider.press('Enter');
  await expect(slider).toHaveAttribute('aria-valuetext', /19:00 UTC.*已固定/);
  await page.clock.fastForward(121_000);
  await expect(history).toContainText('共 3 条记录');
  await expect(slider).toHaveAttribute('aria-valuetext', /19:00 UTC.*已固定/);
  await page.clock.fastForward(121_000);
  await expect(history).toContainText('历史价格刷新失败');
  await expect(history).toContainText('共 3 条记录');
  await history.getByRole('button', { name: '重新读取' }).click();
  await expect.poll(() => reads).toBe(4);
  await expect(history.getByRole('button', { name: '重新读取' })).toBeEnabled();
  await expect(history).toContainText('共 3 条记录');
  await history.getByRole('button', { name: '重新读取' }).click();
  await expect(history).not.toContainText('历史价格刷新失败');
  await expect(slider).toHaveAttribute('aria-valuetext', /19:00 UTC.*已固定/);
});

test('即将结束排序只优先未来时点，过预定时间后自动调整', async ({ page }) => {
  await page.clock.install({ time: new Date('2026-12-02T20:00:00Z') });
  await page.route('**/api/v1/prediction-markets', route => route.fulfill({ json: [
    { ...market, marketEndUtc: '2026-12-02T20:00:10Z' }, alternate,
  ] }));
  await page.goto('/prediction-markets?sort=soon');
  const list = page.getByRole('table', { name: '预测市场列表' });
  await expect(list.getByRole('link').first()).toContainText(market.question);
  await page.clock.fastForward(11_000);
  await expect(list.getByRole('link').first()).toContainText(alternate.question);
  await expect(list.getByText('已到预定时间')).toHaveCount(1);
});
