import { expect, test } from '@playwright/test';

test('creates a prefilled alert and keeps a single earnings hit after pausing, reloading and deleting', async ({ page }) => {
  await page.goto('/alerts?instrument=XNAS%3AMU');
  const main = page.getByRole('main');
  const form = main.getByRole('form', { name: '创建提醒' });
  const rules = main.getByRole('list', { name: '提醒规则' });
  const history = main.getByRole('list', { name: '触发历史' });
  const symbol = form.getByLabel('提醒标的');
  const type = form.getByLabel('提醒类型');
  const title = form.getByLabel('提醒名称');
  const create = form.getByRole('button', { name: '创建提醒' });
  await expect(type).toHaveValue('price');
  await expect(symbol).toHaveValue('XNAS:MU');
  await form.getByLabel('阈值').fill('100');
  await title.fill('美光收盘关注');
  await create.click();
  const price = rules.getByRole('listitem').filter({ hasText: '美光收盘关注' });
  await expect(price).toContainText('MU · 收盘价 ≥ 100 USD');
  await price.getByRole('button', { name: '暂停' }).click();
  await expect(price).toContainText('已暂停');
  await page.reload();
  await price.getByRole('button', { name: '启用' }).click();
  await expect(price.getByRole('button', { name: '暂停' })).toBeVisible();
  await price.getByRole('button', { name: '删除' }).click();
  await price.getByRole('button', { name: '确认删除' }).click();
  await expect(price).toHaveCount(0);

  await type.selectOption('volume');
  await expect(form.getByLabel('阈值（倍）')).toBeVisible();
  await type.selectOption('macro');
  await form.getByLabel('宏观指标').selectOption('UNRATE');
  await expect(form.getByLabel('阈值（%）')).toBeVisible();
  await type.selectOption('probability');
  await expect(form.getByLabel('预测合约')).toBeVisible();
  await type.selectOption('earnings');
  await symbol.selectOption('XNAS:AAPL');
  await form.getByLabel('提前天数').fill('10');
  await title.fill('苹果财报核对');
  await create.click();
  const earnings = rules.getByRole('listitem').filter({ hasText: '苹果财报核对' });
  await expect(earnings).toBeVisible();
  const refresh = main.getByRole('button', { name: '刷新财报日历' });
  await refresh.click();
  const hit = history.getByRole('listitem').filter({ hasText: '苹果财报核对' });
  await expect(hit).toContainText('本地样例');
  await refresh.click();
  await expect(refresh).toBeEnabled();
  await expect(hit).toHaveCount(1);
  await earnings.getByRole('button', { name: '删除' }).click();
  await earnings.getByRole('button', { name: '确认删除' }).click();
  await expect(earnings).toHaveCount(0);
  await page.reload();
  await expect(hit.getByRole('link', { name: '查看财报日历' })).toHaveAttribute('href', /instrument=XNAS%3AAAPL/);
});

test('定时读取提醒不生成报告，报价与日线结果独立，故障重试保留输入', async ({ page }) => {
  const writes: string[] = [];
  const sockets: import('@playwright/test').WebSocketRoute[] = [];
  let reads = 0;
  const now = Date.parse('2026-12-01T15:00:00Z');
  await page.clock.install({ time: new Date(now) });
  page.on('request', request => {
    if (request.method() !== 'GET') writes.push(request.url());
  });
  await page.route('**/api/v1/research/settings', async route => {
    const data = await (await route.fetch()).json();
    await route.fulfill({ json: { ...data, dataMode: 'live' } });
  });
  await page.route('**/api/v1/research/session', async route => {
    const data = await (await route.fetch()).json();
    await route.fulfill({ json: { ...data, isOpen: true, phase: 'intraday', extended: null } });
  });
  await page.route('**/api/v1/research/alerts', async route => {
    reads++;
    if (reads === 3) return route.fulfill({ status: 502 });
    await route.fulfill({ json: {
      automatic: true, history: [], nextCursor: null, macroSeries: {},
      rules: [{
        id: 'abc', instrumentId: 'XNAS:MU', enabled: true, kind: 'price', name: '收盘线',
        conditionLabel: 'MU · 收盘价 ≥ 110 USD', threshold: 110, comparison: 'gte',
        lastStatus: reads === 1 ? 'pending' : reads === 2 ? 'waiting' : 'matched',
      }],
    } });
  });
  await page.routeWebSocket('**/api/v1/live/instruments/*', socket => { sockets.push(socket); });
  await page.route('**/api/v1/instruments/*/quote', route => route.fulfill({ status: 503 }));
  await page.goto('/alerts?instrument=XNAS%3AMU');
  const form = page.getByRole('form', { name: '创建提醒' });
  const rule = page.getByRole('list', { name: '提醒规则' });
  const threshold = form.getByLabel('阈值');
  await expect(rule).toContainText('等待首次检查');
  await expect(rule.getByRole('link', { name: '查看行情' })).toHaveAttribute('href', '/stocks/XNAS%3AMU');
  await expect.poll(() => sockets.length).toBe(1);
  const send = (price: number, age: number) => sockets[0].send(JSON.stringify({
    price, dayChangePct: null, source: 'yfinance', asOf: new Date(now + age).toISOString(),
  }));
  send(100, 0);
  await expect(rule).toContainText('距阈值 10.00%');
  await form.getByRole('button', { name: '带入参考价' }).click();
  await expect(threshold).toHaveValue('100');
  await form.getByLabel('提醒名称').fill('仍在编辑');
  send(120, 1_000);
  await expect(rule).toContainText('参考价已达阈值');
  await expect(rule).toContainText('等待首次检查');
  await expect(threshold).toHaveValue('100');
  await page.clock.fastForward(61_000);
  await expect(rule).toContainText('未满足条件');
  await page.getByRole('button', { name: '刷新记录' }).click();
  await expect(page.getByText('提醒记录刷新失败，已保留上次数据。')).toBeVisible();
  await expect(rule).toContainText('未满足条件');
  await page.getByRole('button', { name: '重新读取', exact: true }).click();
  await expect(rule).toContainText('已满足条件');
  await expect(threshold).toHaveValue('100');
  await expect(form.getByLabel('提醒名称')).toHaveValue('仍在编辑');
  expect(sockets.length).toBe(1);
  await page.clock.fastForward(40_000);
  await expect(form.getByRole('button', { name: '带入参考价' })).toHaveCount(0);
  await expect(rule).not.toContainText('参考价已达阈值');
  await form.getByLabel('提醒标的').selectOption('XNAS:AAPL');
  await expect(threshold).toHaveValue('');
  await expect.poll(() => sockets.length).toBe(2);
  expect(writes).toEqual([]);
});

test('最新价由设置启用，手动核价只提交报价检查，历史可以回到标的', async ({ page }) => {
  await page.setViewportSize({ width: 320, height: 740 });
  let enabled = false;
  let checked = false;
  let rule: Record<string, unknown> | null = null;
  const writes: string[] = [];
  page.on('request', request => {
    if (request.method() === 'POST') writes.push(new URL(request.url()).pathname);
  });
  await page.route('**/api/v1/research/settings', async route => {
    const data = await (await route.fetch()).json();
    await route.fulfill({ json: { ...data, dataMode: 'live' } });
  });
  await page.route('**/api/v1/research/alerts', async route => {
    if (route.request().method() === 'POST') {
      rule = { ...route.request().postDataJSON(), id: 'q', enabled: true, lastStatus: 'pending',
        conditionLabel: 'MU · 最新价 ≥ 101 USD', createdAt: '2026-12-21T15:00:00Z' };
      return route.fulfill({ status: 201, json: rule });
    }
    return route.fulfill({ json: {
      quoteAlertsEnabled: enabled, automatic: false, nextCursor: null, macroSeries: {},
      rules: rule ? [rule] : [], history: checked ? [{
        ...rule, id: 'first', ruleId: 'q', source: 'yfinance',
        triggeredAt: '2026-12-21T15:01:02Z', observation: '2026-12-21 15:01:01 UTC · 103 USD',
      }] : [],
    } });
  });
  await page.route('**/api/v1/research/alerts/check-quotes', route => {
    checked = true;
    rule = { ...rule, lastStatus: 'matched' };
    return route.fulfill({ json: { checked: 1, triggered: 1, unavailable: 0, closed: 0, unchanged: 0 } });
  });
  await page.route('**/api/v1/instruments/*/quote*', route => route.fulfill({ status: 503 }));
  await page.routeWebSocket('**/api/v1/live/instruments/*', socket => socket.close({ code: 1000 }));
  await page.goto('/alerts?instrument=XNAS%3AMU');
  const form = page.getByRole('form', { name: '创建提醒' });
  await expect(form.getByRole('link', { name: '在系统设置开启最新价提醒' })).toHaveAttribute('href', '/settings?section=features');
  await expect(form.getByRole('option', { name: '最新价（未开启）' })).toBeDisabled();
  enabled = true;
  await page.getByRole('button', { name: '刷新记录' }).click();
  await expect(form.getByRole('option', { name: '最新价', exact: true })).toBeEnabled();
  await form.getByLabel('提醒类型').selectOption('quote');
  await expect(form).toContainText('短暂穿越可能不会触发');
  await form.getByLabel('阈值').fill('101');
  await form.getByRole('button', { name: '创建提醒' }).click();
  const check = page.getByRole('button', { name: '核对最新价' });
  await expect(check).toBeEnabled();
  await expect(page.getByRole('button', { name: '生成报告并检查' })).toHaveCount(0);
  await check.click();
  await expect(page.getByRole('list', { name: '提醒规则' })).toContainText('已满足条件');
  await expect(page.getByText('已核对 1 条，新增提醒 1 条')).toBeVisible();
  const history = page.getByRole('list', { name: '触发历史' });
  await expect(history).toContainText('15:01:01 UTC · 103 USD');
  await expect(history.getByRole('link', { name: '查看行情' })).toHaveAttribute('href', '/stocks/XNAS%3AMU');
  expect(writes).toEqual(['/api/v1/research/alerts', '/api/v1/research/alerts/check-quotes']);
  enabled = false;
  await page.getByRole('button', { name: '刷新记录' }).click();
  await expect(check).toHaveCount(0);
  await expect(page.getByRole('list', { name: '提醒规则' })).toContainText('系统已关闭');
  await expect(history).toContainText('103 USD');
  expect(await page.evaluate(() => document.documentElement.scrollWidth - innerWidth)).toBe(0);
});

test('顶部只提示新触发，读到最新记录才同步已读，翻旧页不误清除', async ({ context, page }) => {
  await page.setViewportSize({ width: 320, height: 700 });
  const badge = '有新的条件提醒，查看触发历史';
  const indicator = page.getByRole('link', { name: badge });
  let newest = 'first';
  await context.route('**/api/v1/research/alerts/latest', route => route.fulfill({ json: newest }));
  await context.route('**/api/v1/research/alerts{,?*}', route => {
    const older = new URL(route.request().url()).searchParams.has('cursor');
    return route.fulfill({ json: {
      quoteAlertsEnabled: true, automatic: false, nextCursor: null, macroSeries: {}, rules: [],
      history: [{ id: older ? 'old' : newest, ruleId: 'q', name: '私有条件示例', kind: 'quote', source: 'yfinance',
        instrumentId: 'XNAS:AAPL', conditionLabel: 'AAPL 低于 150 USD',
        triggeredAt: '2026-12-21T15:02:00Z', observation: '2026-12-21 15:01:59 UTC · 149.50 USD' }],
    } });
  });
  await page.goto('/workspace');
  await expect(indicator).toBeVisible();
  await expect(page.getByRole('banner')).not.toContainText('私有条件示例');
  await expect(indicator).toHaveAttribute('href', '/alerts#alerts-history');
  await expect.poll(() => page.evaluate(() => document.documentElement.scrollWidth - innerWidth)).toBe(0);
  const reader = await context.newPage();
  await reader.setViewportSize({ width: 390, height: 760 });
  await reader.goto('/alerts?cursor=3#alerts-history');
  await expect(reader.getByText('私有条件示例')).toBeInViewport();
  const entry = reader.getByRole('link', { name: badge });
  await expect(entry).toBeVisible();
  await expect(indicator).toBeVisible();
  await entry.click();
  await expect(reader).toHaveURL(/\/alerts#alerts-history$/);
  await expect(reader.locator('#latest-alert-hit')).toBeInViewport();
  await expect(entry).toHaveCount(0);
  await expect(indicator).toHaveCount(0);
  await reader.close();
  newest = 'second';
  await page.evaluate(() => window.dispatchEvent(new Event('online')));
  await expect(indicator).toBeVisible();
  await indicator.click();
  await expect(page.locator('#latest-alert-hit')).toBeInViewport();
  await expect(indicator).toHaveCount(0);
});

test('另一页已读新提醒后，旧页恢复和滚动都不能把已读记录改回去', async ({ context, page }) => {
  const indicator = page.locator('.alert-activity');
  let latest = 'first';
  let checks = 0;
  await context.route('**/api/v1/research/alerts/latest', route => {
    checks++;
    return route.fulfill({ json: latest });
  });
  await context.route('**/api/v1/research/alerts{,?*}', route => {
    const old = route.request().url().includes('instrument=');
    return route.fulfill({ json: {
      quoteAlertsEnabled: false, automatic: false, nextCursor: null, macroSeries: {}, rules: [],
      history: [{ id: old ? 'first' : latest, ruleId: 'q', name: old ? '上一条' : '新提醒', kind: 'price', source: 'yfinance',
        instrumentId: 'XNAS:AAPL', conditionLabel: '收盘条件', triggeredAt: '2026-12-21T15:00:00Z', observation: '收盘价' }],
    } });
  });
  await page.goto('/workspace');
  await expect(indicator).toBeVisible();
  latest = 'second';
  const reader = await context.newPage();
  await reader.goto('/alerts#alerts-history');
  await expect(reader.locator('#latest-alert-hit')).toBeInViewport();
  const seen = () => page.evaluate(() => localStorage.getItem('richman:alerts:last-seen-hit'));
  await expect.poll(seen).toBe('second');
  await expect(indicator).toHaveCount(0);
  const before = checks;
  // Simulate an out-of-date first page being restored from a slow response.
  await page.route('**/api/v1/research/alerts{,?*}', async route => {
    const url = new URL(route.request().url());
    url.searchParams.set('instrument', 'XNAS:AAPL');
    await route.fallback({ url: url.toString() });
  });
  await page.goto('/alerts#alerts-history');
  await expect(page.locator('#latest-alert-hit')).toContainText('上一条');
  await expect(page.locator('#latest-alert-hit')).toBeInViewport();
  await expect.poll(() => checks).toBeGreaterThanOrEqual(before + 2);
  await expect(indicator).toHaveCount(0);
  expect(await seen()).toBe('second');
  await expect(reader.locator('.alert-activity')).toHaveCount(0);
  await reader.close();
});

test('市场异动可单独核对，触发历史保留市场链接', async ({ page }) => {
  const conditionId = '0x' + 'c'.repeat(64);
  let checked = false;
  const rule = { kind: 'probability_move', id: 'p1', name: '比特币 · No 价格异动', conditionId, outcome: 'No',
    conditionLabel: '15 分钟内下跌 ≥ 5 个百分点', threshold: .05, windowMinutes: 15, enabled: true };
  await page.route('**/api/v1/research/alerts', route => route.fulfill({ json: {
    rules: [{ ...rule, lastStatus: checked ? 'matched' : 'waiting' }], automatic: false, macroSeries: {}, nextCursor: null,
    history: checked ? [{ ...rule, id: 'trigger', triggeredAt: '2026-12-01T14:00:00Z', source: 'polymarket',
      observation: '50.00% → 44.00%（-6.00 个百分点）' }] : [],
  } }));
  await page.route('**/api/v1/research/alerts/check-markets', route => {
    checked = true;
    return route.fulfill({ json: { checked: 1, triggered: 1, unchanged: 0, closed: 0, unavailable: 0 } });
  });
  await page.goto('/alerts');
  await expect(page.getByRole('button', { name: '生成报告并检查' })).toHaveCount(0);
  await page.getByRole('button', { name: '核对市场异动' }).click();
  const history = page.getByRole('list', { name: '触发历史' });
  await expect(history).toContainText('-6.00 个百分点');
  await expect(history.getByRole('link', { name: '查看市场' })).toHaveAttribute('href', '/prediction-markets/' + conditionId);
});
