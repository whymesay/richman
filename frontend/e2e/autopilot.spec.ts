import { expect, test } from '@playwright/test';
import type { Page } from '@playwright/test';
import type { AutopilotDashboard, AutopilotPreferences } from '../src/research/contract';

const path = '/api/v1/research/autopilot';
test.use({ serviceWorkers: 'block' });

async function dashboard(page: Page) {
  const base: AutopilotDashboard = await (await page.request.get(path)).json();
  const info = { reads: 0, failed: false, writes: [] as AutopilotPreferences[] };
  base.dataMode = 'live';
  base.preferences.notifyBrowser = false;
  base.automatic = true;
  Object.assign(base.portfolio, {
    positionCount: 1, pricedPositionCount: 1, riskPositionCount: 1, baseCurrency: 'USD', marketValue: 12345.67,
    fxMissingPositionCount: 0, missingPositionCount: 0, dayPnl: 345.67, dayReturnRatio: 345.67 / 12000,
    unrealizedPnl: -654.33, unrealizedReturnRatio: -654.33 / 13000,
    dayStartAt: '2026-12-01T21:00:00Z', dayEndAt: '2026-12-02T21:00:00Z',
  });
  await page.route('**' + path, route => {
    info.reads++;
    return info.failed ? route.fulfill({ status: 503 }) : route.fulfill({ json: base });
  });
  await page.route('**' + path + '/preferences', route => {
    const next = route.request().postDataJSON() as AutopilotPreferences;
    info.writes.push(next);
    if (next.revision !== base.preferences.revision) {
      return route.fulfill({ status: 409, json: { detail: 'autopilot_preferences_changed' } });
    }
    base.preferences = { ...next, revision: next.revision + 1 };
    return route.fulfill({ json: base.preferences });
  });
  return { info, base };
}

test('日线估算分开金额与收益率，隐藏选择贯穿摘要和持仓', async ({ page }) => {
  await page.setViewportSize({ width: 320, height: 764 });
  const { base } = await dashboard(page);
  await page.goto('/autopilot');
  const summary = page.getByRole('region', { name: '日线持仓估算' });
  await expect(summary).toContainText('12,345.67 USD');
  await expect(summary).toContainText('+345.67 USD');
  await expect(summary).toContainText('2.88%');
  await expect(summary).toContainText('-654.33 USD');
  await expect(summary).not.toContainText('345.67%');
  await expect(summary.getByRole('link')).toHaveAttribute('href', '/portfolio');
  await expect(page.getByRole('link', { name: /后台调度运行中/ })).toHaveAttribute('href', '/agents');
  await page.locator('.autopilot-settings-panel summary').click();
  await expect(page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).resolves.toBe(true);
  await page.getByRole('button', { name: '隐藏自动驾驶金额' }).click();
  await expect(page.getByRole('main')).not.toContainText(/345\.67|654\.33|2\.88%/);
  await page.goto('/daily');
  await expect(page.getByText('已隐藏持仓分布和风险估算。')).toBeVisible();
  await page.getByRole('button', { name: '显示摘要金额' }).click();
  Object.assign(base.portfolio, {
    missingPositionCount: 1, pricedPositionCount: 0, marketValue: null, dayPnl: null, unrealizedPnl: null,
    dayStartAt: null, dayEndAt: null, dayReturnRatio: null, unrealizedReturnRatio: null,
  });
  await page.goto('/autopilot');
  await expect(summary).toContainText('成本或估值不完整');
  await expect(summary).toContainText('缺少同一时段的有效估值');
  await expect(summary).not.toContainText('0 USD');
});

test('只切换本页轮询，暂停后仍能重试，保存冲突保留输入', async ({ page }) => {
  await page.clock.install({ time: new Date('2026-12-02T23:00:00Z') });
  const { info, base } = await dashboard(page);
  await page.goto('/autopilot');
  const toggle = page.getByRole('button', { name: '本页自动刷新' });
  await expect(toggle).toHaveAttribute('aria-pressed', 'true');
  await page.locator('.autopilot-settings-panel summary').click();
  const cap = page.getByLabel('单标的仓位上限 (%)');
  const submit = page.getByRole('button', { name: '保存自动驾驶配置' });
  await expect(submit).toBeDisabled();
  await cap.fill('47.5');
  const reads = info.reads;
  base.automatic = false;
  await page.clock.fastForward(61_000);
  await expect(page.getByRole('link', { name: /后台调度已暂停/ })).toBeVisible();
  await expect(cap).toHaveValue('47.5');
  expect(info.reads).toBe(reads + 1);
  await toggle.click();
  await expect(toggle).toHaveAttribute('aria-pressed', 'false');
  await page.clock.fastForward(190_000);
  expect(info.reads).toBe(reads + 1);
  info.failed = true;
  await page.getByRole('button', { name: '刷新面板' }).click();
  await expect(page.getByText(/面板刷新失败/)).toBeVisible();
  await expect(cap).toHaveValue('47.5');
  info.failed = false;
  await page.getByRole('button', { name: '重新读取' }).click();
  await expect(page.getByText(/面板刷新失败/)).toHaveCount(0);
  base.preferences = { ...base.preferences, revision: base.preferences.revision + 1, maxPositionWeightPct: 66 };
  await submit.click();
  await expect(page.getByText(/保留了未保存的草稿/)).toBeVisible();
  await expect(cap).toHaveValue('47.5');
  await expect(submit).toBeDisabled();
  await page.getByRole('button', { name: '放弃草稿并载入最新配置' }).click();
  await expect(cap).toHaveValue('66');
  await cap.fill('45');
  await submit.click();
  await expect(page.getByText('偏好已保存。')).toBeVisible();
  await expect(cap).toHaveValue('45');
  expect(info.writes).toHaveLength(2);
  expect(info.writes[1].revision).toBe(info.writes[0].revision + 1);
  await page.reload();
  await expect(toggle).toHaveAttribute('aria-pressed', 'false');
  await expect(page.getByRole('link', { name: /后台调度已暂停/ })).toBeVisible();
});

test('未启用时不申请通知，拒绝授权后不显示无效的订阅按钮', async ({ page }) => {
  const { base } = await dashboard(page);
  await page.addInitScript(() => {
    Object.defineProperty(window, 'Notification', { configurable: true, value: {
      permission: 'default', requestPermission: async () => {
        localStorage.setItem('test-permission', 'called');
        return 'denied';
      },
    } });
  });
  const push: string[] = [];
  page.on('request', req => { if (req.url().includes('/autopilot/push/')) push.push(req.method()); });
  await page.goto('/autopilot');
  await expect(page.getByText('浏览器提醒已关闭')).toBeVisible();
  const allow = page.getByRole('button', { name: '允许浏览器提醒' });
  await expect(allow).toHaveCount(0);
  base.preferences.notifyBrowser = true;
  await page.getByRole('button', { name: '刷新面板' }).click();
  await expect(allow).toBeVisible();
  expect(await page.evaluate(() => localStorage.getItem('test-permission'))).toBeNull();
  await allow.click();
  await expect(page.getByText(/通知被浏览器阻止/)).toBeVisible();
  await expect(allow).toHaveCount(0);
  await expect(page.getByRole('button', { name: /订阅 Web Push/ })).toHaveCount(0);
  expect(push).toEqual([]);
});

test('行动队列的证据和报告链接均可回到原始版本', async ({ page }) => {
  await page.goto('/autopilot');
  const report = page.getByRole('main').getByRole('link', { name: /原报告/ });
  await expect(report).toBeVisible();
  const url = await report.getAttribute('href');
  const evidence = page.locator('.autopilot-action-card').getByRole('link', { name: '证据 1', exact: true }).first();
  const first = await evidence.getAttribute('href');
  expect(first).toContain('?reportId=' + url?.split('/').at(-1));
  await evidence.click();
  await expect(page).toHaveURL(first!);
  await expect(page.getByRole('main')).not.toContainText(/加载失败|不可用|找不到此页面|证据不存在/);
});

async function browserPush(page: Page, existing = false) {
  const { base } = await dashboard(page);
  base.preferences.notifyBrowser = true;
  await page.addInitScript(({ existing }) => {
    const record = (action: string) => localStorage.setItem('test-actions', (localStorage.getItem('test-actions') ?? '') + action + ' ');
    const subscription = {
      toJSON: () => ({ endpoint: 'https://test.example/push', keys: { p256dh: 'p'.repeat(32), auth: 'a'.repeat(16) } }),
      unsubscribe: async () => {
        record('unsubscribe');
        localStorage.setItem('test-active', 'false');
        return true;
      },
    };
    const worker = {
      periodicSync: { register: async () => record('periodic'), unregister: async () => record('stop') },
      pushManager: {
        getSubscription: async () => (localStorage.getItem('test-active') ?? String(existing)) === 'true' ? subscription : null,
        subscribe: async () => {
          record('subscribe');
          localStorage.setItem('test-active', 'true');
          return subscription;
        },
      },
    };
    Object.defineProperty(window, 'Notification', { configurable: true, value: { permission: 'granted' } });
    Object.defineProperty(window, 'PushManager', { configurable: true, value: {} });
    Object.defineProperty(navigator, 'serviceWorker', { configurable: true, value: {
      getRegistration: async () => worker, register: async () => worker,
    } });
  }, { existing });
  const info = { registered: existing, failed: false, failSave: false, failStatus: false, writes: [] as string[], checks: 0 };
  const config = () => ({
    enabled: true, publicKey: 'QUJD', subscribed: info.registered, subscriptionCount: info.registered ? 1 : 0,
    failedCount: info.failed ? 1 : 0, lastSentAt: null, lastError: null, updatedAt: null,
  });
  await page.route('**' + path + '/push/config', route => route.fulfill({ json: config() }));
  await page.route('**' + path + '/push/subscription/status', route => {
    info.checks++;
    return info.failStatus ? route.fulfill({ status: 503 }) :
      route.fulfill({ json: { registered: info.registered, failed: info.failed } });
  });
  await page.route('**' + path + '/push/subscription', route => {
    const method = route.request().method();
    info.writes.push(method);
    if (info.failSave) return route.fulfill({ status: 503 });
    info.registered = method === 'PUT';
    info.failed = false;
    return route.fulfill({ json: config() });
  });
  return { info, actions: () => page.evaluate(() => localStorage.getItem('test-actions')) };
}

test('Web Push 仅由按钮授权登记，取消后恢复周期检查，打开页面不重写订阅', async ({ page }) => {
  const { info, actions } = await browserPush(page);
  await page.goto('/autopilot');
  const controls = page.getByRole('group', { name: '浏览器提醒' });
  const subscribe = controls.getByRole('button', { name: '订阅 Web Push', exact: true });
  await expect(subscribe).toBeVisible();
  await expect(controls).toContainText('已注册后台检查');
  expect(await actions()).toBe('periodic ');
  expect(info.writes).toEqual([]);
  await subscribe.click();
  await expect(controls).toContainText('此浏览器已订阅 Web Push');
  expect(await actions()).toBe('periodic subscribe stop ');
  expect(info.writes).toEqual(['PUT']);
  await page.reload();
  await expect(controls).toContainText('此浏览器已订阅 Web Push');
  expect(info.checks).toBe(1);
  expect(info.writes).toEqual(['PUT']);
  await controls.getByRole('button', { name: '取消本机 Web Push' }).click();
  await expect(controls).toContainText('已注册后台检查');
  await expect(subscribe).toBeVisible();
  expect(info.writes).toEqual(['PUT', 'DELETE']);
  expect(await actions()).toContain('unsubscribe periodic');
});

test('保留投递错误和已移除状态，服务故障允许重试，避免静默重新登记', async ({ page }) => {
  const { info } = await browserPush(page, true);
  info.failed = true;
  info.failStatus = true;
  await page.goto('/autopilot');
  const controls = page.getByRole('group', { name: '浏览器提醒' });
  await expect(controls).toContainText('后台提醒不可用');
  info.failStatus = false;
  await controls.getByRole('button', { name: '重试后台注册' }).click();
  await expect(controls).toContainText('上次 Web Push 投递失败');
  expect(info.writes).toEqual([]);
  info.registered = false;
  info.failed = false;
  await page.reload();
  await expect(controls).toContainText('服务端未登记');
  const retry = controls.getByRole('button', { name: '重新登记 Web Push' });
  expect(info.writes).toEqual([]);
  info.failSave = true;
  await retry.click();
  await expect(controls).toContainText('未能完成操作');
  info.failSave = false;
  await retry.click();
  await expect(controls).toContainText('此浏览器已订阅 Web Push');
  expect(info.writes).toEqual(['PUT', 'PUT']);
});

test('行动队列按中文别名和动作过滤，保留网址并跟随后台刷新', async ({ page }) => {
  const { base, info } = await dashboard(page);
  await page.goto('/autopilot');
  const search = page.getByRole('searchbox', { name: '搜索行动队列' });
  const filter = page.getByLabel('行动类型');
  const rows = page.locator('.autopilot-action-card');
  await search.fill('美光');
  await expect(rows).toHaveCount(1);
  await expect(rows).toContainText('MU');
  await filter.selectOption('review');
  await expect(page).toHaveURL(/queue=review/);
  await expect(rows).toHaveCount(0);
  await expect(page.getByRole('button', { name: '清除筛选' })).toBeVisible();
  expect(info.reads).toEqual(1);
  base.actions.find(item => item.instrumentId === 'XNAS:MU')!.action = 'review';
  await page.getByRole('button', { name: '刷新面板' }).click();
  await expect(rows).toHaveCount(1);
  await expect(rows).toContainText('人工复核');
  await page.reload();
  await expect(search).toHaveValue('美光');
  await expect(filter).toHaveValue('review');
  await search.fill('无结果');
  await page.getByRole('button', { name: '清除筛选' }).click();
  await expect(rows).toHaveCount(base.actions.length);
  await expect(page).toHaveURL('/autopilot');
});

test('本期自主研究遵循原报告范围，结果与方向核查可直接回看', async ({ page }) => {
  await page.setViewportSize({ width: 360, height: 800 });
  const { base } = await dashboard(page);
  base.reportId = 'report-id_01';
  const entry = {
    taskId: 'follow', topic: 'XNAS:MU', status: 'completed' as const, asOf: base.generatedAt,
    reason: '价格异动', headline: '相对表现发生逆转', nextCheck: '下期收盘后核对。', issue: null,
    previousTaskId: 'original', previousHeadline: '上期表现较强', updates: 2,
    checkResult: 'missed' as const, tracking: { watch: 'price' as const, verdict: 'challenged' as const, condition: null },
    waitingForEvidence: false,
  };
  base.reportResearch = { items: [entry], total: 1, pages: 1, page: 1, filter: 'all', reportId: base.reportId,
    history: null, outcomes: null };
  await page.route('**/api/v1/research/agent/tasks?limit=40&compact=true*', route => {
    const query = new URL(route.request().url()).searchParams;
    const match = query.get('topicReport') === base.reportId;
    const filter = query.get('topicFilter') || 'all';
    return route.fulfill({ json: {
      compact: true, tasks: [], latestFinding: null,
      metrics: { queued: 0, running: 0, completed: 2, failed: 0, needsReview: 0, concurrency: 2 },
      topics: { ...base.reportResearch, filter, reportId: query.get('topicReport'), items: match ? [entry] : [] },
    } });
  });
  await page.goto('/autopilot');
  const panel = page.getByRole('region', { name: '本期自主研究' });
  await expect(panel).toContainText('条件未满足');
  await expect(panel.getByRole('link', { name: entry.headline })).toHaveAttribute('href', '/workspace?agentTask=follow');
  await expect.poll(() => page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(360);
  await page.getByRole('button', { name: '隐藏自动驾驶金额' }).click();
  await expect(panel).not.toContainText(entry.headline);
  await expect(panel).not.toContainText(entry.nextCheck);
  await panel.getByRole('link', { name: '查看全部 1 项' }).click();
  await expect(page).toHaveURL('/agents?topicReport=report-id_01#agent-topics');
  const section = page.locator('#agent-topics');
  await expect(section).toContainText('本期自主研究 · 1 项');
  await expect(section.getByRole('link', { name: '查看原报告' })).toHaveAttribute('href', '/history/report-id_01');
  await expect(page.locator('#latest-findings')).toHaveCount(0);
  await section.getByRole('link', { name: '条件未满足' }).click();
  await expect(page).toHaveURL(/topicReport=report-id_01&topicFilter=missed#agent-topics/);
  await expect(section).toContainText('条件核对 · 未满足');
  await expect(section.getByRole('link', { name: '查看主题历史' })).toHaveAttribute('href', '/agents?topicHistory=XNAS%3AMU#agent-topics');
  await expect(section.getByRole('link', { name: '← 返回所有主题' })).toHaveAttribute('href', '/agents#agent-topics');
  await expect.poll(() => page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(360);
});
