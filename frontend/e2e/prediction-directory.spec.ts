import { expect, test } from '@playwright/test';
import type { ListedMarket, MarketDetail, MarketHistory } from '../src/prediction-markets/contract';

const condition = `0x${'a'.repeat(64)}`;
const pathname = `/prediction-markets/${condition}`;
const market: ListedMarket = {
  conditionId: condition, question: '合成样例 A', source: 'polymarket', tradingStatus: 'open',
  eventTitle: null, eventSlug: null, marketSlug: null, marketUrl: null,
  marketEndUtc: '2026-12-22T20:10:00Z', outcomeLabels: ['Yes', 'No'],
  totalVolume: 200000,
  preview: { liquidity: 9200, priceChange24h: .037, outcomePrices: [.27, .73], volume24h: 32000, updatedAt: '2026-12-02T20:00:00Z' },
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
  await page.route('**/api/v1/prediction-markets?order=soon', route => route.fulfill({ json: [
    { ...market, marketEndUtc: '2026-12-02T20:00:10Z' }, alternate,
  ] }));
  await page.goto('/prediction-markets?sort=soon');
  const list = page.getByRole('table', { name: '预测市场列表' });
  await expect(list.getByRole('link').first()).toContainText(market.question);
  await page.clock.fastForward(11_000);
  await expect(list.getByRole('link').first()).toContainText(alternate.question);
  await expect(list.getByText('已到预定时间')).toHaveCount(1);
});

test('分批加载保留旧数据，失败可重试，去重后从详情返回同一市场', async ({ page }) => {
  const first = Array.from({ length: 50 }, (_, i) => ({
    ...alternate, question: '市场 ' + i, conditionId: '0x' + i.toString(16).padStart(64, '0'),
  }));
  let attempts = 0;
  await page.route(/\/api\/v1\/prediction-markets(\?[^/]+)?$/, route => {
    const params = new URL(route.request().url()).searchParams;
    if (!params.has('cursor')) return route.fulfill({ json: first, headers: { 'X-Next-Cursor': 'gamma::next' } });
    expect(params.get('cursor')).toBe('gamma::next');
    if (++attempts === 1) return route.fulfill({ status: 503 });
    return route.fulfill({ json: [first[49], market] });
  });
  await page.route(`**/api/v1${pathname}`, route => route.fulfill({ json: detail }));
  await page.routeWebSocket(`**/api/v1/live${pathname}`, () => {});
  await page.goto('/prediction-markets');
  const rows = page.getByRole('table').getByRole('link');
  await expect(rows).toHaveCount(50);
  await page.getByRole('button', { name: '加载更多市场' }).click();
  await expect(page.getByText('加载失败，已保留当前列表。')).toBeVisible();
  await expect(rows).toHaveCount(50);
  await page.getByRole('button', { name: '重试加载' }).click();
  await expect(rows).toHaveCount(51);
  await expect(page.getByText('已全部载入')).toBeVisible();
  await rows.last().click();
  await page.getByRole('link', { name: '返回预测市场' }).click();
  await expect(rows).toHaveCount(51);
  await expect(rows.last()).toBeFocused();
  await page.getByRole('button', { name: '刷新列表' }).click();
  await expect(rows).toHaveCount(50);
  expect(attempts).toBe(2);
});

test('目录搜索覆盖未加载市场，能切换同事件合约和已关闭市场', async ({ page }) => {
  const result = { ...alternate, eventSlug: 'test-event', eventTitle: 'Group B', marketUrl: 'https://polymarket.com/event/test-event' };
  const requests: string[] = [];
  await page.route(/\/api\/v1\/prediction-markets(\?[^/]+)?$/, route => {
    const url = new URL(route.request().url());
    requests.push(url.search);
    if (url.searchParams.has('closed')) return route.fulfill({ json: [{ ...result, tradingStatus: 'closed', preview: null }] });
    if (url.searchParams.has('event')) return route.fulfill({ json: [market, result] });
    return route.fulfill({ json: url.searchParams.has('search') ? [result] : [market] });
  });
  await page.setViewportSize({ width: 375, height: 800 });
  await page.goto('/prediction-markets');
  const search = page.getByLabel('搜索市场、事件或条件 ID');
  await search.fill('Fed');
  await expect(page.getByText('当前列表没有匹配项')).toBeVisible();
  await search.press('Enter');
  await expect(page.getByRole('link', { name: result.question })).toBeVisible();
  await expect(page.getByText('+3.7', { exact: true })).toBeVisible();
  await page.getByRole('link', { name: '同事件合约' }).click();
  await expect(page.getByRole('table').getByRole('link')).toHaveCount(2);
  await page.getByRole('button', { name: '已关闭' }).click();
  await expect(page.getByText('累计成交量').last()).toBeVisible();
  await expect(page.getByText('交易已关闭', { exact: true })).toBeVisible();
  expect(requests).toEqual(['', '?search=Fed', '?event=test-event', '?closed=true&event=test-event']);
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBeTruthy();
});

test('离线目录区分样例盘口和已结算兑付', async ({ page }) => {
  await page.goto('/prediction-markets');
  const table = page.getByRole('table', { name: '预测市场列表' });
  await expect(table.getByRole('link')).toHaveCount(2);
  await expect(page.getByRole('button', { name: '加载更多市场' })).toHaveCount(0);
  await table.getByRole('link', { name: /高于 100/ }).click();
  await page.getByText('报价明细').click();
  await expect(page.getByText('0.42', { exact: true })).toBeVisible();
  await page.getByRole('link', { name: '返回预测市场' }).click();
  await page.getByRole('button', { name: '已关闭', exact: true }).click();
  await expect(table.getByRole('link')).toHaveCount(1);
  await table.getByRole('link').click();
  await expect(page.getByRole('heading', { name: '结算结果' })).toBeVisible();
  await expect(page.getByText('100%', { exact: true })).toBeVisible();
});

test('中英文检索、自选独立刷新、对照原文和设置价格异动', async ({ page }) => {
  const item = { ...market, question: 'Will BTC hit $95k?', eventTitle: 'Bitcoin price', eventSlug: 'btc',
    marketEndUtc: '2099-01-01T00:00:00Z' };
  const original = 'This market will resolve to "Yes" if Bitcoin reaches the target.';
  const translation = '如果比特币达到目标价，市场结算为 Yes。';
  let missing = false;
  let draft: unknown;
  await page.route(/\/api\/v1\/prediction-markets(\?[^/]+)?$/, route => {
    const q = new URL(route.request().url()).searchParams.get('search');
    return route.fulfill({ json: q === '比特币' ? [item] : [alternate] });
  });
  await page.route('**/api/v1/prediction-markets/titles-zh', route => route.fulfill({
    json: [{ conditionId: condition, question: '比特币会达到 9.5 万美元吗？', eventTitle: '比特币价格', eventSlug: 'btc' }],
  }));
  await page.route('**/api/v1/prediction-markets/selection', route => {
    expect(route.request().postDataJSON()).toEqual({ conditionIds: [condition] });
    return missing ? route.fulfill({ status: 503 }) : route.fulfill({ json: [item] });
  });
  await page.route(`**/api/v1${pathname}`, route => route.fulfill({ json: { ...detail, ...item, rulesText: original } }));
  await page.route(`**/api/v1${pathname}/rules-zh`, route => route.fulfill({ json: { conditionId: condition, original, translation } }));
  await page.routeWebSocket(`**/api/v1/live${pathname}`, () => {});
  await page.route('**/api/v1/research/alerts', route => {
    if (route.request().method() === 'GET') return route.fulfill({ json: { rules: [] } });
    draft = route.request().postDataJSON();
    return route.fulfill({ status: 201, json: { ...route.request().postDataJSON(), enabled: true, id: 'local' } });
  });
  await page.goto('/prediction-markets');
  const input = page.getByLabel('搜索市场、事件或条件 ID');
  await input.fill('比特币');
  await input.press('Enter');
  const title = page.getByRole('link', { name: '比特币会达到 9.5 万美元吗？' });
  await expect(title).toBeVisible();
  await expect(page.getByText('比特币价格')).toBeVisible();
  await page.getByRole('button', { name: '加入自选' }).click();
  await page.getByRole('link', { name: '我的自选' }).click();
  await page.reload();
  await expect(title).toBeVisible();
  await page.getByRole('button', { name: '中文标题' }).click();
  await input.fill('比特币价格');
  await expect(page.getByRole('link', { name: item.question })).toBeVisible();
  await page.getByRole('button', { name: '中文标题' }).click();
  await title.click();
  await expect(page.getByRole('heading', { name: '比特币会达到 9.5 万美元吗？' })).toBeVisible();
  await page.getByRole('button', { name: '翻译结算规则' }).click();
  await expect(page.getByText(translation)).toBeVisible();
  await expect(page.getByText(original)).toBeVisible();
  await page.setViewportSize({ width: 360, height: 760 });
  await page.getByRole('button', { name: '价格异动提醒' }).click();
  const form = page.getByRole('region', { name: '价格异动设置' });
  await form.getByLabel('合约结果').selectOption('No');
  await form.getByLabel('方向').selectOption('lte');
  await form.getByLabel('变化至少').fill('2.5');
  await form.getByRole('button', { name: '创建提醒' }).click();
  await expect(form.getByRole('status')).toContainText('已创建提醒');
  expect(draft).toMatchObject({ kind: 'probability_move', conditionId: condition, outcome: 'No', windowMinutes: 15,
    threshold: .025, comparison: 'lte' });
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBeTruthy();
  missing = true;
  await page.goto('/prediction-markets?favorites=1');
  await expect(page.getByText(/部分自选市场暂时无法更新/)).toBeVisible();
  await expect(page.getByText('27%')).toHaveCount(0);
  await page.getByRole('button', { name: '移出自选' }).click();
  await expect(page.getByText('暂无自选市场')).toBeVisible();
  await page.reload();
  await expect(page.getByText('暂无自选市场')).toBeVisible();
});
