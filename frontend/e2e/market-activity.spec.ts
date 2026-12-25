import { expect, test } from '@playwright/test';

test('大额交易按金额、窗口过滤，按结果核对净买额并跳回合约和排行榜', async ({ page }) => {
  await page.goto('/prediction-markets');
  await page.getByRole('link', { name: '大额交易', exact: true }).click();
  const trades = page.getByRole('table', { name: '大额交易' });
  await expect(trades.getByText('主动买入')).toHaveCount(3);
  await page.getByLabel('成交时间范围').selectOption('5');
  await expect(trades.getByText('主动买入')).toHaveCount(1);
  await expect(trades.getByText('主动卖出')).toHaveCount(1);
  await page.getByLabel('单笔最低成交额').selectOption('50000');
  await expect(page.getByText('暂无匹配记录')).toBeVisible();
  await page.getByLabel('单笔最低成交额').selectOption('10000');
  await expect(page.getByText('+$5,550.00')).toBeVisible();
  await page.getByRole('navigation', { name: '预测市场视图' }).getByText('资金流向').click();
  await expect(page).toHaveURL(/tab=flow.*minutes=5.*minimum=10000/);
  const flows = page.getByRole('table', { name: '资金流向' });
  await expect(flows.getByText('+$18,800.00')).toBeVisible();
  await expect(flows.getByText('-$13,250.00')).toBeVisible();
  await page.getByLabel('榜单排序').selectOption('sell');
  await expect(flows.getByText('Yes')).toHaveCount(0);
  await flows.getByRole('link', { name: '逐笔成交' }).click();
  await expect(page.getByText('退出单一市场')).toBeVisible();
  await page.getByRole('button', { name: '暂停更新' }).click();
  await expect(page.getByRole('button', { name: '恢复更新' })).toBeVisible();
  await page.getByRole('link', { name: '异动排行榜' }).click();
  const movers = page.getByRole('table', { name: '异动排行榜' });
  await expect(movers.getByText('+3.5 个百分点')).toBeVisible();
  await movers.getByRole('button', { name: '加入自选' }).click();
  await page.getByRole('button', { name: '只看自选' }).click();
  await movers.getByRole('link', { name: /观测站/ }).click();
  await page.getByRole('link', { name: '返回市场监控' }).click();
  await expect(page).toHaveURL(/tab=movers.*scope=saved/);
  await page.setViewportSize({ width: 360, height: 780 });
  await expect(page.getByText('+3.5 个百分点')).toBeVisible();
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBeTruthy();
});

test('市场推送由用户明确订阅，仅测试此设备，取消时保留共享订阅', async ({ page }) => {
  await page.addInitScript(() => {
    const subscription = {
      toJSON: () => ({ endpoint: 'https://fcm.googleapis.com/fcm/send/test', keys: { auth: 'b'.repeat(16), p256dh: 'a'.repeat(32) } }),
      unsubscribe: async () => { localStorage.setItem('unsubscribed', '1'); return true; },
    };
    const worker = { pushManager: {
      getSubscription: async () => localStorage.getItem('active') ? subscription : null,
      subscribe: async () => { localStorage.setItem('active', '1'); return subscription; },
    } };
    Object.defineProperty(window, 'Notification', { value: { permission: 'default', requestPermission: async () => {
      localStorage.setItem('permission', '1');
      return 'granted';
    } } });
    Object.defineProperty(window, 'PushManager', { value: {} });
    Object.defineProperty(navigator, 'serviceWorker', { value: {
      getRegistration: async () => worker, ready: Promise.resolve(worker), register: async () => worker,
    } });
  });
  const calls: string[] = [];
  let registered = false;
  await page.route('**/api/v1/research/alerts/market-push**', route => {
    const req = route.request();
    if (req.method() === 'GET') return route.fulfill({ json: { enabled: true, publicKey: 'QUJD' } });
    calls.push(req.method() + ' ' + req.url().split('market-push')[1]);
    if (req.method() === 'PUT') registered = true;
    if (req.method() === 'DELETE') registered = false;
    return route.fulfill({ json: req.url().endsWith('/test') ? { sent: 1, removed: 0 } :
      { registered, failed: false, keepSubscription: true } });
  });
  await page.goto('/alerts');
  await page.getByRole('button', { name: '浏览器与手机推送' }).click();
  const enable = page.getByRole('button', { name: '订阅此设备', exact: true });
  await expect(enable).toBeVisible();
  expect(await page.evaluate(() => localStorage.getItem('permission'))).toBeNull();
  expect(calls).toEqual([]);
  await enable.click();
  await page.getByRole('button', { name: '测试此设备' }).click();
  await expect(page.getByText(/推送服务已接收测试/)).toBeVisible();
  await page.getByRole('button', { name: '取消此设备订阅' }).click();
  await expect(enable).toBeVisible();
  expect(calls).toEqual(['PUT ', 'POST /test', 'POST /status', 'DELETE ']);
  expect(await page.evaluate(() => localStorage.getItem('unsubscribed'))).toBeNull();
});

test('自动刷新只标出新成交，断网保留样本，暂停后不再轮询', async ({ page }) => {
  await page.clock.install({ time: new Date('2026-12-25T00:00:00Z') });
  let calls = 0;
  const row = { id: 'a', question: '样例成交', conditionId: '0x' + 'a'.repeat(64), outcome: 'Yes', outcomeIndex: 0,
    price: .5, shares: 2000, amount: 1000, side: 'BUY', tradedAt: '2026-12-24T23:59:00Z', transactionHash: null };
  await page.route('**/api/v1/prediction-markets/trades*', route => {
    calls++;
    if (calls === 3) return route.fulfill({ status: 503 });
    return route.fulfill({ json: { source: 'polymarket', asOf: '2026-12-25T00:00:00Z', hasMore: true,
      trades: calls === 1 ? [row] : [{ ...row, id: 'b' }, row], minimum: 1000, windowMinutes: 60,
      flows: [{ ...row, buyAmount: 1000 * calls, sellAmount: 0, netBuy: 1000 * calls, count: calls }] } });
  });
  await page.goto('/prediction-markets/activity?tab=trades');
  await expect(page.getByText('新成交', { exact: true })).toHaveCount(0);
  await expect(page.getByText(/窗口内还有更早成交/)).toBeVisible();
  await page.clock.fastForward(31_000);
  await expect(page.getByText('本轮新增 1 笔')).toBeVisible();
  await expect(page.getByText('新成交', { exact: true })).toHaveCount(1);
  await page.clock.fastForward(31_000);
  await expect(page.getByText(/市场监控刷新失败/)).toBeVisible();
  await expect(page.getByText('样例成交')).toHaveCount(2);
  await page.getByRole('button', { name: '暂停更新' }).click();
  await page.clock.fastForward(61_000);
  expect(calls).toBe(3);
});

test('钱包追踪可恢复、按地址核对历史流向并取消', async ({ page }) => {
  await page.setViewportSize({ width: 360, height: 780 });
  await page.goto('/prediction-markets/activity?tab=wallets');
  await page.getByLabel('盈利榜周期').selectOption('week');
  await expect(page).toHaveURL(/window=week/);
  await page.getByRole('button', { name: '加入追踪' }).first().click();
  const watches = page.getByRole('table', { name: '追踪钱包' });
  await expect(watches).toContainText('样例钱包 1');
  await page.reload();
  await expect(watches).toContainText('2 笔');
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBeTruthy();
  await watches.getByRole('link', { name: '历史流向' }).click();
  await expect(page).toHaveURL(/tab=history&wallet=0xaaaa/);
  await expect(page.getByText('+$20,690.00', { exact: true })).toBeVisible();
  await page.getByRole('button', { name: '查看累计净买入' }).click();
  await expect(page.getByRole('button', { name: '查看分时买卖' })).toBeVisible();
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBeTruthy();
  await page.getByRole('link', { name: '逐笔成交' }).click();
  await expect(page.getByRole('button', { name: '退出单一钱包' })).toBeVisible();
  await page.getByRole('link', { name: '聪明钱' }).click();
  await watches.getByRole('button', { name: '取消追踪' }).click();
  await expect(watches).toHaveCount(0);
});

test('成交跨页去重并按钱包保存方向、阈值及提醒范围', async ({ page }) => {
  const wallet = '0x' + 'b'.repeat(40);
  const row = { question: '测试合约', conditionId: '0x' + 'a'.repeat(64), outcome: 'Yes', outcomeIndex: 0,
    wallet, price: .5, shares: 2000, amount: 1000, side: 'BUY', tradedAt: '2026-12-24T23:59:00Z', transactionHash: null };
  await page.route('**/api/v1/prediction-markets/trades*', route => {
    const more = !new URL(route.request().url()).searchParams.has('cursor');
    const trades = more ? Array.from({ length: 500 }, (_, i) => ({ ...row, id: String(i) })) :
      [{ ...row, id: '499' }, { ...row, id: '500', side: 'SELL' }];
    return route.fulfill({ json: { source: 'polymarket', asOf: '2026-12-25T00:00:00Z', hasMore: more, nextCursor: more ? 'next' : null,
      trades, minimum: 1000, windowMinutes: 60, flows: [{ conditionId: row.conditionId, question: row.question, outcome: row.outcome, outcomeIndex: 0, buyAmount: 500000, sellAmount: 0, netBuy: 500000, count: 500 }] } });
  });
  let draft;
  await page.route('**/api/v1/research/alerts', route => {
    if (route.request().method() === 'GET') return route.fulfill({ json: { rules: [] } });
    draft = route.request().postDataJSON();
    return route.fulfill({ status: 201, json: draft });
  });
  await page.goto('/prediction-markets/activity?tab=trades&wallet=' + wallet);
  await page.getByRole('button', { name: '加载更早成交' }).click();
  await expect(page.locator('.activity-summary')).toContainText('501 笔');
  await page.getByRole('button', { name: '末页' }).first().click();
  await expect(page.getByRole('table', { name: '大额交易' }).getByText('主动卖出')).toHaveCount(1);
  await expect(page.locator('.activity-summary')).toContainText('+$499,000.00');
  await expect(page.getByText('新成交', { exact: true })).toHaveCount(0);
  await page.getByRole('navigation', { name: '预测市场视图' }).getByText('资金流向').click();
  await expect(page.getByRole('table', { name: '资金流向' })).toContainText('+$499,000.00');
  await page.getByText('大额交易提醒', { exact: true }).click();
  await page.getByLabel('提醒成交方向').selectOption('SELL');
  await page.getByLabel('提醒金额（美元）').fill('3500');
  await page.getByRole('button', { name: '创建大额提醒' }).click();
  await expect(page.getByText(/大额交易提醒已创建/)).toBeVisible();
  expect(draft).toMatchObject({ threshold: 3500, side: 'SELL', wallet, conditionId: null, kind: 'large_trade' });
});

test('钱包分析按平仓结果计算胜率，切换时间和待兑付状态', async ({ page }) => {
  await page.setViewportSize({ width: 360, height: 780 });
  await page.goto('/prediction-markets/activity?tab=wallets');
  await page.getByRole('table', { name: '盈利榜' }).getByRole('link', { name: '持仓与盈亏' }).first().click();
  await expect(page.getByRole('table', { name: '当前持仓' })).toContainText('$940.00');
  await expect(page.locator('.activity-summary')).toContainText('66.67%');
  await expect(page.getByText('4 个平仓样本')).toBeVisible();
  await page.getByLabel('盈亏周期').selectOption('1w');
  await expect(page).toHaveURL(/period=1w/);
  await expect(page.getByRole('slider', { name: '查看盈亏采样点' })).toHaveAttribute('max', '7');
  await page.getByRole('button', { name: /已平仓/ }).click();
  await expect(page.getByRole('table', { name: '已平仓' })).toContainText('-$210.00');
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBeTruthy();
  await page.getByRole('button', { name: /待兑付/ }).click();
  await expect(page.getByText('本批暂无匹配记录。')).toBeVisible();
});

test('共识信号可核对买入钱包并按当前条件创建提醒', async ({ page }) => {
  const buyers = ['a', 'b'].map(c => ({ wallet: '0x' + c.repeat(40), name: '样例' + c,
    amount: 2500, lastBuy: '2026-12-24T23:59:00Z' }));
  await page.route('**/api/v1/prediction-markets/consensus*', route => route.fulfill({ json: {
    source: 'polymarket', asOf: buyers[0].lastBuy, watchCount: 2,
    signals: [{ conditionId: '0x' + 'c'.repeat(64), question: '测试合约', outcome: 'Yes', outcomeIndex: 0,
      amount: 5000, buyers, lastBuy: buyers[0].lastBuy }],
  } }));
  let draft;
  await page.route('**/api/v1/research/alerts', route => {
    if (route.request().method() === 'GET') return route.fulfill({ json: { rules: [] } });
    draft = route.request().postDataJSON();
    return route.fulfill({ status: 201, json: draft });
  });
  await page.goto('/prediction-markets/activity?tab=consensus');
  await page.getByLabel('共识时间窗口').selectOption('5');
  await expect(page).toHaveURL(/windowMinutes=5/);
  await page.getByLabel('共识单笔最低买入额').selectOption('1000');
  await expect(page).toHaveURL(/minimum=1000/);
  await expect(page.getByRole('article')).toContainText('$5,000.00');
  await expect(page.getByRole('article').getByText(/样例/)).toHaveCount(2);
  await page.getByRole('button', { name: '创建共识提醒' }).click();
  await expect(page.getByText(/共识提醒已启用/)).toBeVisible();
  expect(draft).toMatchObject({ kind: 'wallet_consensus', minWallets: 2, threshold: 1000, windowMinutes: 5 });
  await page.getByRole('article').getByText(/样例a/).click();
  await expect(page).toHaveURL(/profile=0xaaaa/);
});

test('历史流向自动翻页补采并支持暂停续采', async ({ page }) => {
  let calls = 0;
  await page.route('**/api/v1/prediction-markets/flow-history*', route => route.fulfill({ json: {
    source: 'polymarket', asOf: '2026-12-25T00:00:00Z', buckets: [], windowMinutes: 1440, intervalMinutes: 60,
    firstTrade: null, lastTrade: null,
  } }));
  await page.route('**/api/v1/prediction-markets/trades*', route => {
    const cursor = new URL(route.request().url()).searchParams.get('cursor');
    calls++;
    return route.fulfill({ json: { nextCursor: cursor ? null : 'next' } });
  });
  await page.goto('/prediction-markets/activity?tab=history');
  await page.getByRole('button', { name: '暂停自动补采' }).click();
  await expect(page.getByText(/自动补采已暂停/)).toBeVisible();
  expect(calls).toBe(1);
  await page.getByRole('button', { name: '继续自动补采' }).click();
  await expect(page.getByText(/数据源末尾 · 2 页/)).toBeVisible();
  expect(calls).toBe(2);
});
