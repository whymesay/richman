import { expect, test } from '@playwright/test';
import type { Dashboard } from '../src/research/signals/contract';

const path = '/workspace/radar';
const api = '/api/v1/research/radar';

test('演示预警清楚标注假设，页面切换不请求模型或采集', async ({ page }) => {
  const posts: string[] = [];
  page.on('request', req => { if (req.method() !== 'GET') posts.push(req.url()); });
  await page.goto(path);
  await expect(page.getByRole('heading', { name: '主动预警' })).toBeVisible();
  await expect(page.getByText(/模拟事件与传导假设/)).toBeVisible();
  await expect(page.getByRole('button', { name: '电力监测' })).toHaveCount(0);
  const pathView = page.getByRole('region', { name: '传导假设与证据' });
  await expect(pathView).toContainText('客户增加投入');
  await page.getByRole('button', { name: /流动性与市场/ }).click();
  await expect(pathView).toContainText('融资成本');
  await expect(page).toHaveURL(/path=liquidity/);
  await page.getByRole('link', { name: '查看原始证据 →' }).click();
  await expect(page.locator('.signal-detail')).toContainText('准备金减少');
  await page.getByRole('button', { name: '预警收件箱' }).click();
  await expect(page.locator('.signal-detail')).toContainText('云利用率');
  await expect(page.locator('.signal-stage')).toContainText('回看早期偏离');
  await page.getByRole('link', { name: '核对这一阶段' }).click();
  await expect(page.locator('.signal-stage')).toContainText('后续已升级为重点');
  await page.getByRole('link', { name: '核对这一阶段' }).click();
  await expect(page.locator('.signal-stage')).toContainText('回看早期偏离');
  await expect(page.getByRole('button', { name: '暂停自动化' })).toHaveCount(0);
  await page.getByRole('button', { name: '信源动态' }).click();
  await page.getByRole('link', { name: /PJM 区域用电原始对照/ }).click();
  await expect(page).toHaveURL(/view=grid/);
  await expect(page.locator('.signal-windows article')).toHaveCount(3);
  const forecast = page.getByRole('region', { name: '日前用电预测' });
  await expect(forecast).toContainText('模拟预测');
  await expect(forecast).toContainText('预测偏低');
  await forecast.locator('summary').click();
  await expect(forecast).toContainText('每天只登记第一条');
  await page.getByText('什么时候会触发预警？').click();
  await expect(page.getByText(/中位绝对偏差/)).toBeVisible();
  await page.setViewportSize({ width: 375, height: 810 });
  for (const view of ['交叉研判', '事件传导', '信源动态', '自动化与预算', '预警收件箱']) {
    await page.getByRole('button', { name: view }).click();
    expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBeTruthy();
  }
  expect(posts).toEqual([]);
});

test('本地收件箱显示模型、引用和已读回执，修改限额不触发研判', async ({ page, request }) => {
  const sample: Dashboard = await (await request.get(api)).json();
  const event = sample.events[0];
  const claim = { text: '观察预测偏差。', refs: ['E9', 'E10', 'E12'] };
  event.result = {
    id: 'mock-report', createdAt: sample.now, model: 'fixture/gateway', estimatedUsd: 0.02,
    inputTokens: 202, outputTokens: 40, cached: false,
    reading: { observation: claim, nextCheck: claim, counterpoint: claim },
  };
  event.modelState = 'ready';
  event.ledgerEstimateUsd = 0.02;
  event.seen = false;
  sample.demo = false;
  sample.enabled = true;
  sample.unread = 1;
  sample.desktopStatus = { available: true, attemptedAt: null, state: null };
  sample.policy = { ...sample.policy, paused: false, dailyCalls: 1, dailyRequests: 16 };
  const posts: string[] = [];
  await page.route('**/api/v1/research/radar**', async route => {
    const r = route.request();
    const suffix = new URL(r.url()).pathname.slice(api.length);
    if (r.method() === 'POST') {
      posts.push(suffix);
      expect(r.headers()['x-richman-action']).toBe('research');
      if (suffix === '/policy') {
        sample.policy = { ...r.postDataJSON(), revision: 'a'.repeat(32) };
        return route.fulfill({ json: sample.policy });
      }
      expect(r.postDataJSON().items).toEqual([{ id: event.id, updatedAt: event.updatedAt }]);
      event.seen = true;
      sample.unread = 0;
    }
    if (suffix) return route.fulfill({ json: { enabled: true, paused: sample.policy.paused, unread: sample.unread, latest: [] } });
    return route.fulfill({ json: sample });
  });
  await page.goto(path + '?view=inbox');
  await expect(page.getByText(/实际模型 fixture\/gateway/)).toBeVisible();
  await page.locator('.signal-claim summary').first().click();
  await expect(page.locator('.signal-ref').first()).toContainText('实际电量');
  await page.getByRole('button', { name: '标为已读' }).click();
  await expect(page.getByRole('button', { name: '标为已读' })).toHaveCount(0);
  await page.getByRole('button', { name: '暂停自动化' }).click();
  await expect(page.getByRole('button', { name: '恢复自动化' })).toBeVisible();
  await page.getByRole('button', { name: '自动化与预算' }).click();
  await page.getByLabel('每日新 AI 研判上限').selectOption('0');
  await expect(page.getByLabel('持续研究最短复核间隔')).toHaveValue('0');
  await page.getByLabel('持续研究最短复核间隔').selectOption('4');
  await page.getByText('单项信源设置').click();
  await page.getByLabel('PJM 最短采集间隔').selectOption('3');
  await expect(page.getByText(/财报、宏观、资金与行业数据共享额度/)).toBeVisible();
  await page.getByLabel('每日自动数据请求上限').selectOption('1');
  await expect(page.getByText(/需要连续两次请求的信源可能无法更新/)).toBeVisible();
  await page.getByLabel('每日自动数据请求上限').selectOption('16');
  await expect(page.getByLabel('macOS 后台通知')).toHaveValue('off');
  await page.getByLabel('原生 WebFetch').selectOption('priority');
  await page.getByLabel('macOS 后台通知').selectOption('summary');
  await expect(page.getByText(/锁定屏幕/)).toBeVisible();
  await page.getByRole('button', { name: '保存设置' }).click();
  await expect.poll(() => sample.policy.dailyCalls).toBe(0);
  expect(sample.policy.webMode).toBe('priority');
  expect(sample.policy.gridHours).toBe(3);
  expect(sample.policy.reviewHours).toBe(4);
  expect(sample.policy.desktop).toBe('summary');
  await expect(page.getByText(/已选择 macOS/)).toBeVisible();
  await expect(page.getByRole('button', { name: '开启浏览器通知' })).toHaveCount(0);
  expect(posts).toEqual(['/seen', '/policy', '/policy']);
});

test('旧研判地址进入对应的只读预警监测页', async ({ page }) => {
  const previews: string[] = [];
  page.on('request', request => {
    if (request.url().includes('/claude/preview')) previews.push(request.url());
  });
  await page.goto('/workspace/claude?focus=grid');
  await expect(page).toHaveURL(/radar\?view=grid/);
  await expect(page.locator('.signal-windows article')).toHaveCount(3);
  await page.goto('/workspace/claude?focus=funding');
  await expect(page).toHaveURL(/radar\?view=feeds/);
  await expect(page.getByRole('button', { name: '信源动态' })).toHaveAttribute('aria-pressed', 'true');
  expect(previews).toEqual([]);
});

test('同版预警只提示一次，新复核会再次提示', async ({ page }) => {
  const notice = { id: 'd'.repeat(32), state: 'running', updatedAt: '2026-12-12T00:00:00Z', title: '用电异动', priority: true };
  let reads = 0;
  await page.route('**/api/v1/research/radar/inbox', route => {
    reads++;
    return route.fulfill({ json: { enabled: true, paused: false, unread: 1, latest: [notice] } });
  });
  await page.goto(path);
  const toast = page.locator('.radar-toast');
  await expect(toast).toContainText('用电异动');
  for (const width of [1280, 390]) {
    await page.setViewportSize({ width, height: 800 });
    await expect(toast).toBeInViewport({ ratio: 1 });
    const bounds = (await toast.boundingBox())!;
    expect(bounds.y).toBeGreaterThan(400);
    expect(bounds.y + bounds.height).toBeLessThan(width < 720 ? 730 : 799);
  }
  await toast.getByRole('button').click();
  await page.reload({ waitUntil: 'networkidle' });
  await expect(toast).toHaveCount(0);
  const already = reads;
  notice.state = 'quota';
  await page.evaluate(() => window.dispatchEvent(new Event('richman:alerts:changed')));
  await expect.poll(() => reads).toBeGreaterThan(already);
  await expect(toast).toHaveCount(0);
  notice.state = 'followup';
  notice.updatedAt = '2026-12-13T00:00:00Z';
  await page.evaluate(() => window.dispatchEvent(new Event('richman:alerts:changed')));
  await expect(toast).toContainText('预警有新复核');
  await toast.getByRole('link').click();
  await expect(page).toHaveURL(/eventId=dddd/);
});

test('风险和机会筛选保留在地址中', async ({ page }) => {
  await page.goto(path + '?view=inbox');
  const filter = page.getByLabel('预警状态');
  await filter.selectOption('risk');
  await expect(page).toHaveURL(/filter=risk/);
  await expect(page.locator('.signal-row')).toHaveCount(1);
  await filter.selectOption('opportunity');
  await expect(page).toHaveURL(/filter=opportunity/);
  await expect(page.locator('.signal-row')).toHaveCount(0);
  await page.goBack();
  await expect(filter).toHaveValue('risk');
});

test('双库预警只取匹配比例，隐藏金额即停止读取', async ({ page, request }) => {
  const sample: Dashboard = await (await request.get(api)).json();
  expect(sample.localImpactAvailable).toBe(false);
  sample.demo = false;
  sample.localImpactAvailable = true;
  sample.enabled = true;
  sample.policy.paused = false;
  const reads: URL[] = [];
  const unexpected: string[] = [];
  await page.route('**/api/v1/**', async route => {
    const req = route.request();
    const url = new URL(req.url());
    if (url.pathname === api) return route.fulfill({ json: sample });
    if (url.pathname.endsWith('/portfolio/alert-impact')) {
      reads.push(url);
      expect(req.headers()['x-richman-action']).toBe('research');
      return route.fulfill({ json: { checkedAt: sample.now, unavailable: 0, matched: ['MU'],
        shares: [{ symbol: 'MU', currency: 'USD', priceDate: '2026-12-18', weight: .25, leverageAdjusted: .5 }] } });
    }
    if (url.pathname.endsWith('/portfolio') || req.method() !== 'GET') unexpected.push(url.pathname);
    return route.continue();
  });
  await page.goto(path + '?view=inbox');
  await expect(page.locator('.signal-local')).toContainText('25.00%', { timeout: 12000 });
  await expect(page.locator('.signal-local')).toContainText('-2.50%');
  await page.getByLabel('关联标的同步变动').selectOption('10');
  await expect(page.locator('.signal-local')).toContainText('5.00%');
  expect(reads.length).toBeGreaterThan(0);
  expect(reads.every(url => url.searchParams.get('symbols') === 'IEF,MSFT,MU,NVDA,QQQ,SPY,XLF')).toBe(true);
  await page.getByRole('button', { name: '持续研究' }).click();
  const localReview = page.getByRole('region', { name: '持仓关联复核' });
  await expect(localReview).toContainText('25.00%');
  await expect(localReview).toContainText('50.00%');
  await localReview.locator('summary').first().click();
  await expect(localReview).toContainText('2026-12-18');
  const before = reads.length;
  await page.evaluate(() => {
    const key = 'richman.dashboard.hideAmounts';
    localStorage.setItem(key, 'true');
    window.dispatchEvent(new StorageEvent('storage', { key }));
  });
  await expect(localReview).toHaveCount(0);
  await page.getByRole('button', { name: '预警收件箱' }).click();
  await expect(page).toHaveURL(/view=inbox/);
  await expect(page.locator('.signal-detail')).toBeVisible();
  await expect(page.locator('.signal-local')).toHaveCount(0);
  await page.reload({ waitUntil: 'networkidle' });
  await expect(page.locator('.signal-detail')).toBeVisible();
  await expect(page.locator('.signal-local')).toHaveCount(0);
  expect(reads).toHaveLength(before);
  expect(unexpected).toEqual([]);
});

test('首页直接展示重点的触发证据、传导条件和原研判模型', async ({ page }) => {
  const event = { id: 'b'.repeat(32), updatedAt: '2026-12-18T12:00:00Z', title: '示例收入同比增长',
    state: 'ready', priority: true, brief: { direction: 'opportunity', symbols: ['MU'],
      evidence: '示例单季营收同比增长 18%。', condition: '若回款也改善，再看自由现金流。',
      invalidation: '若利润率转降则撤销。', actualModel: 'example/actual',
      review: { id: 'review-1', createdAt: '2026-12-18T12:00:00Z',
        nextCheck: { text: '核对下一季回款。', refs: ['E1', 'E2'] },
        counterpoint: { text: '可能受结算时点影响。', refs: ['E3'] } } } };
  const posts: string[] = [];
  page.on('request', req => { if (req.method() !== 'GET') posts.push(req.url()); });
  await page.route('**/api/v1/research/radar/inbox', route => route.fulfill({
    json: { enabled: true, paused: false, unread: 1, latest: [event] },
  }));
  await page.goto('/');
  const brief = page.getByRole('region', { name: '重点预警摘要' });
  await expect(brief).toContainText('单季营收同比增长 18%');
  await expect(brief).toContainText('若回款也改善');
  await expect(brief.getByText(/核对下一季回款/)).toBeVisible();
  await expect(brief.getByText(/可能受结算时点/)).not.toBeVisible();
  await expect(brief.getByRole('link', { name: /核对原证据 · E1 E2/ })).toHaveAttribute('href', '/workspace/claude/review-1');
  await brief.locator('summary').click();
  await expect(brief.getByText(/可能受结算时点/)).toBeVisible();
  await expect(brief.getByText(/example\/actual/)).toBeVisible();
  await page.setViewportSize({ width: 375, height: 812 });
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true);
  await brief.getByRole('link', { name: /示例收入/ }).click();
  await expect(page).toHaveURL(/eventId=bbbb/);
  expect(posts).toEqual([]);
});

test('重点提醒可以回看早期记录和当时的天气核对', async ({ page, request }) => {
  const sample: Dashboard = await (await request.get(api)).json();
  const event = sample.events[0];
  const id = 'e'.repeat(32);
  event.linkedStep = {
    id, level: 'watch', observedAt: event.lead.observedAt, openedAt: event.openedAt,
    observation: '先前的 3 小时出现偏差', checks: ['负荷窗口的气温核对'],
  };
  const first = { ...event, id, reason: 'escalated', linkedStep: null,
    lead: { ...event.lead, title: '较早的用电观察', level: 'watch' as const } };
  await page.route('**/api/v1/research/radar?**', route => {
    const showFirst = new URL(route.request().url()).searchParams.get('eventId') === id;
    return route.fulfill({ json: { ...sample, events: [showFirst ? first : event] } });
  });
  await page.goto(path + '?view=inbox');
  await expect(page.locator('.signal-stage')).toContainText('负荷窗口的气温核对');
  await page.getByRole('link', { name: '核对这一阶段' }).click();
  await expect(page).toHaveURL(new RegExp(id));
  await expect(page.locator('.signal-detail')).toContainText('较早的用电观察');
});

test('运行记录区分延迟和下载排期，展开记录不发起新操作', async ({ page, request }) => {
  const sample: Dashboard = await (await request.get(api)).json();
  const posts: string[] = [];
  sample.demo = false;
  sample.enabled = true;
  sample.running = false;
  sample.policy.paused = false;
  sample.lastScan = new Date(Date.parse(sample.now) - 180_000).toISOString();
  sample.nextScan = new Date(Date.parse(sample.now) - 120_000).toISOString();
  sample.activity = {
    lastHour: 58, scans: 144, issues: 1, since: sample.lastScan,
    nextReason: 'waiting', nextSource: 'Google Cloud', eligibleAt: sample.now,
    recent: [{ completed: sample.lastScan, source: 'PJM', outcome: 'limited', model: null, issue: null }],
  };
  await page.route('**/api/v1/research/radar?**', route => route.fulfill({ json: sample }));
  page.on('request', req => { if (req.method() !== 'GET') posts.push(req.url()); });
  await page.setViewportSize({ width: 320, height: 800 });
  await page.goto(path);
  const activity = page.locator('.signal-activity');
  await expect(activity).toContainText('扫描已延迟');
  await expect(activity).toContainText('下次可采集 · Google Cloud');
  await activity.locator('summary').click();
  await expect(activity.getByText(/最近 1 小时扫描 58 次/)).toBeVisible();
  await expect(activity.getByText('PJM · 限流')).toBeVisible();
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBeTruthy();
  sample.running = true;
  sample.activity.nextReason = 'running';
  await page.reload();
  await expect(activity).toContainText('正在检查到期任务');
  await expect(activity).not.toContainText('扫描已延迟');
  expect(posts).toEqual([]);
});

test('两条美债曲线错期时显示数据日期和名义异动，不混算通胀补偿', async ({ page, request }) => {
  const sample: Dashboard = await (await request.get(api)).json();
  sample.rateWatch = {
    state: 'unpaired', nominalDate: '2026-12-17', realDate: '2026-12-16',
    start: '2026-12-10', nominalBp: 19, realBp: null, compensationBp: null, trigger: 'nominal',
  };
  await page.route('**/api/v1/research/radar?**', route => route.fulfill({ json: sample }));
  await page.setViewportSize({ width: 320, height: 820 });
  await page.goto(path + '?view=feeds');
  const panel = page.getByRole('region', { name: '美债观测对照' });
  await expect(panel).toContainText('名义利率达到重点门槛');
  await expect(panel).toContainText('等待同日配对');
  await expect(panel.locator('dd')).toHaveText(['+19.0 bp', '—', '—']);
  await panel.locator('summary').click();
  await expect(panel.getByRole('link', { name: '核对配对观测 →' })).toHaveAttribute('href', '/workspace/claude?focus=realRates');
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true);
});

test('早期观察直接进入站内摘要，更新后显示复核，不触发桌面通知', async ({ page }) => {
  await page.addInitScript(() => {
    localStorage.setItem('richman:alerts:desktop', 'yes');
    class Capture {
      static permission = 'granted';
      constructor() { localStorage.setItem('sentTestNotice', 'yes'); }
    }
    Object.defineProperty(window, 'Notification', { value: Capture });
  });
  const event = {
    id: 'e'.repeat(32), updatedAt: '2026-12-18T12:00:00Z', title: '示例预计负荷偏低', early: 'forecast',
    state: 'local', priority: false, brief: { direction: 'mixed', symbols: ['MSFT'], evidence: '未来三小时仅有预测',
      condition: '到期核对实测', invalidation: '预测撤回', actualModel: null, review: null },
  };
  await page.route('**/api/v1/research/radar/inbox', route => route.fulfill({
    json: { enabled: true, paused: false, unread: 1, latest: [event] },
  }));
  await page.goto('/');
  const box = page.locator('.radar-brief');
  await expect(box).toContainText('日前观察 · 待实测');
  await expect(page.locator('.radar-toast')).toContainText('日前观察 · 待实测');
  event.early = 'missed';
  event.updatedAt = '2026-12-18T18:00:00Z';
  event.state = 'followup';
  event.title = '负荷未延续';
  event.brief.evidence = '实际偏差在门槛内';
  await page.evaluate(() => window.dispatchEvent(new Event('richman:alerts:changed')));
  await expect(box).toContainText('实测未确认负荷偏离');
  await expect(box).not.toContainText('仅有预测');
  await expect(page.locator('.radar-toast')).toContainText('负荷未延续');
  expect(await page.evaluate(() => localStorage.getItem('sentTestNotice'))).toBeNull();
});

test('分区异动、复核进度与无账本试算可以只读查看', async ({ page }) => {
  const writes: string[] = [];
  page.on('request', req => {
    if (req.method() !== 'GET' || req.url().includes('alert-impact')) writes.push(req.url());
  });
  await page.goto(path + '?view=grid');
  const split = page.getByRole('region', { name: '分区用电对照' });
  await expect(split).toContainText('分区偏低');
  await expect(split).toContainText('其余地区 0.00%');
  await page.getByRole('button', { name: '复核进度' }).click();
  const review = page.locator('.review-desk');
  await review.getByRole('button', { name: /待核对/ }).click();
  await expect(page).toHaveURL(/state=waiting/);
  await expect(review.locator('li')).toHaveCount(11);
  await expect(review).toContainText('云厂商扩张');
  await review.locator('header a').first().click();
  await page.getByText('查看复核进度').click();
  await expect(review.locator('article')).toHaveCount(1);
  await page.getByRole('button', { name: '交叉研判' }).click();
  await page.getByRole('link', { name: '标的风险', exact: true }).click();
  await page.getByLabel('MU 假设权重百分比').fill('25');
  await expect(page.locator('.scenario-impact')).toContainText('-1.25%');
  await page.getByLabel('NVDA 假设权重百分比').fill('80');
  await expect(page.locator('.theme-desk').getByRole('alert')).toContainText('合计不能超过');
  await page.getByRole('link', { name: '议息传导' }).click();
  await expect(page.locator('.theme-desk')).toContainText('等待 AIHOT');
  await page.getByRole('link', { name: '标的风险', exact: true }).click();
  await expect(page.getByLabel('MU 假设权重百分比')).toHaveValue('');
  expect(writes).toEqual([]);
});

test('本页简报保留演示标记，切换筛选时不以其他事件替代失效链接', async ({ page }) => {
  await page.goto(path + '?view=inbox');
  const [file] = await Promise.all([
    page.waitForEvent('download'),
    page.getByRole('button', { name: '导出本页简报' }).click(),
  ]);
  expect(file.suggestedFilename()).toContain('richman-radar-demo-');
  const chunks = [];
  for await (const block of await file.createReadStream()) chunks.push(block);
  const report = Buffer.concat(chunks).toString('utf8');
  expect(report).toContain('模拟预警');
  expect(report).toContain('失效条件');
  expect(report).not.toContain('假设权重');
  await page.goto(path + '?eventId=' + '9'.repeat(32));
  await expect(page.getByText('当前筛选中找不到该预警')).toBeVisible();
  await expect(page.locator('.signal-detail')).toHaveCount(0);
  await page.getByRole('button', { name: '查看全部记录' }).click();
  await expect(page.locator('.signal-detail')).toBeVisible();
});

test('持续研究汇总费用，区分自动用量并展示跨日反证', async ({ page, request }) => {
  const data: Dashboard = await (await request.get(api)).json();
  data.demo = false;
  data.enabled = data.agentEnabled = true;
  data.policy = { ...data.policy, paused: false, dailyCalls: null };
  data.usage = {
    calls: 2, requests: 3, remainingRequests: 9,
    plan: { weeklyFor: null, flexibleLeft: 7, released: 2, nextRelease: null },
    sharedRequests: 5, sharedLimit: 24, sharedReservedUsd: 0.1, sharedLimitUsd: null,
    perCallUsd: null, modelRoom: null, sharedEstimatedUsd: 0.075, sharedUnpriced: 1, sharedCalls: 3,
    sharedInputTokens: 12000, sharedOutputTokens: 456, incompleteTokens: 1,
    sharedMonthUsd: 0.2, sharedMonthLimitUsd: null, configuredModel: 'gateway/sample', gatewayReady: true, gatewayReachable: true,
    estimatedUsd: 0.05, unpriced: 0, reservedUsd: 0,
  };
  const watch = data.events.find(item => item.lead.packet)!.lead.packet!.facts[0];
  const next = { ...watch, value: watch.value - 1 };
  data.missions = [{
    gridSlots: Array.from({ length: 6 }, (_, i) => ({
      hour: '2026-12-19T0' + (i + 1) + ':00:00Z', demand: 100000, forecast: i === 5 ? null : 99000, dominion: null,
    })),
    studyCost: { calls: 3, published: 1, estimatedUsd: 0.042, unpriced: 1 },
    crossWatch: { topic: 'reserves', trigger: 'increase', baseline: watch, dueAt: null, receivedAt: null, consumed: false,
      latest: { fact: next, direction: 'decrease', matched: false } },
    failureStage: null, eventId: data.events[0].id, title: '补充观察', startedAt: data.now, reportId: 'report',
    recoveredTopic: null, opportunity: { confirmation: 'outsideRange', hypothesis: '订单改善或可缓解产能压力。', expected: 'increase', alternative: '也可能受季节性影响。' },
    pursueEvent: data.events[0].id, pursueTopic: 'positions', proposedBy: null, failedThrough: '2026-10-01',
    previousId: null, sourceRequest: { topic: 'pjmForecast', sourceName: 'EIA · PJM', dueAt: null, receivedAt: data.now },
    alsoWaiting: [{ topic: 'MU.cash', sourceName: '美光 · 季报', dueAt: null, receivedAt: null }],
    progress: [], state: 'changed', mode: 'automatic', detectedAt: data.now, changes: [], reviewAfter: null,
    watchRange: { low: watch.value, high: watch.value + 1, registeredAt: data.now,
      points: [{ date: watch.date, value: watch.value }, { date: '2025-01-01', value: watch.value + 1 }] },
    firstObservation: { fact: watch, direction: 'unchanged', matched: false, detectedAt: data.now },
    checkpoint: { fact: next, direction: 'decrease', matched: false }, model: 'actual/sample',
    estimatedUsd: 0.02, inputTokens: 500, outputTokens: 110, verdict: 'challenges',
    comparison: '出现相反变化。', watch, watchTopic: 'funding', trigger: 'increase',
    turns: 3, tools: ['evidence'], timeline: [], localSeries: null, nextCheck: null, sourceName: null, sameDayRevision: false,
  }];
  const posts: string[] = [];
  page.on('request', req => { if (req.method() !== 'GET') posts.push(req.url()); });
  data.missions.push({ ...data.missions[0], reportId: 'active', title: '查证中', state: 'running',
    sourceRequest: null, alsoWaiting: [],
    opportunity: null, pursueEvent: null, pursueTopic: null, proposedBy: 'report', failedThrough: null,
    model: null, estimatedUsd: null, checkpoint: null, trigger: null, verdict: null, watch: null, tools: [],
    inputTokens: null, outputTokens: null, turns: null,
    progress: [{ at: data.now, tool: 'web_fetch', topic: 'curve', outcome: 'pending', observations: 0 }],
  });
  data.running = true;
  data.activity = { scans: 1, since: data.now, lastHour: 1, issues: 0, recent: [],
    nextReason: 'running', nextSource: null, eligibleAt: null };
  data.toolActivity = { webWindow: 'used', steps: [
    { tool: 'web_fetch', outcome: 'snapshot', calls: 2, observations: 8 },
    { tool: 'WebFetch', outcome: 'consulted', calls: 1, observations: 0 },
    { tool: 'web_fetch', outcome: 'pending', calls: 1, observations: 0 },
  ] };
  await page.route(url => url.pathname === api, r => r.fulfill({ json: data }));
  await page.goto(path + '?view=agent');
  const desk = page.locator('.agent-desk');
  await expect(page.locator('.signal-progress')).toContainText('第 1 步 · 核对官网数据 · 美债收益率曲线 · 查询中');
  await expect(desk).toContainText('低于登记范围');
  await desk.getByText('今日工具记录', { exact: false }).click();
  await expect(desk.getByRole('row', { name: /原生 WebFetch 已查阅官网/ })).toBeVisible();
  for (const label of ['今日工具记录 · 4 步', '复用本地数据 2 次', '原生 WebFetch · 今日已占用一次', '今日模型估算 · 3 次', '$0.075', '其中自动研判 · 2 次', '12,000 / 456',
    '第二跟踪条件', '即使主指标未变也可进入复核', '本预警累计 · 3 次会话 · 1 份报告 · 已知费用 $0.042', '另有 1 次费用待定',
    '同一期数据已修订', '指标方向与预期相反', '高于登记上限', '也可能受季节性影响',
    'Agent 建议另行核查', '机构期货持仓', '查看立项依据', '同一份证据不重试',
    '美光 · 季报', 'Agent 申请补采 · MU · 现金流与资本开支', '原窗口补证', '正在查询公开来源', '核对官网数据 · 美债收益率曲线 · 查询中', '等待费用回执',
    '每月不限额', '今日另有 1 次费用未知', 'actual/sample', '与关注方向相反', '隔夜融资与准备金利差']) {
    await expect(desk).toContainText(label);
  }
  await page.route('**/api/v1/research/radar/inbox', route => route.fulfill({ json: {
    enabled: true, paused: false, unread: 1, latest: [{
      id: data.events[0].id, updatedAt: data.now, state: 'ready', priority: true, title: '补充观察',
      brief: { direction: 'mixed', symbols: ['MU'], evidence: '本期变化。', condition: '仍需复核。',
        watch: { baseline: watch, trigger: 'increase', supplement: '两期窗口不同。' },
        invalidation: '变化未延续。', actualModel: 'actual/sample',
        review: { id: 'report', createdAt: data.now, watchLabel: watch.label, opportunityGap: 'timing',
          nextCheck: { text: '跟踪指标变化。', refs: ['E1'] }, counterpoint: { text: '存在反例。', refs: ['E2'] } } },
    }],
  } }));
  await page.goto('/');
  await expect(page.locator('.brief-match')).toContainText('本机核查 两期窗口不同');
  await expect(page.getByText(/观测时段错位/)).toBeVisible();
  await expect(page.locator('.brief-baseline')).toContainText('关注上升');
  await page.getByRole('link', { name: /持续跟踪 ·/ }).click();
  await expect(page).toHaveURL(new RegExp('study=' + data.events[0].id));
  await expect(desk).toContainText('研究记录 · 2 轮');
  await expect(desk).toContainText('预测 5/6');
  await desk.getByRole('link', { name: /全部持续研究/ }).click();
  await expect(desk).toContainText('今日模型估算');
  expect(posts).toEqual([]);
});


test('离线任务与失败后的本地核查不混淆，浏览进度不会请求模型', async ({ page, request }) => {
  const data: Dashboard = await (await request.get(api)).json();
  data.enabled = data.agentEnabled = true;
  data.demo = false;
  data.policy.paused = false;
  data.policy.dailyCalls = null;
  data.missions = [];
  const [one, two] = data.events;
  for (const event of [one, two]) {
    event.lead.level = 'priority';
    event.closedAt = null;
    event.validUntil = new Date(Date.parse(data.now) + 3600000).toISOString();
  }
  one.modelState = 'offline';
  two.modelState = 'failed';
  data.tracking = {
    items: [{ id: two.id, topic: two.lead.topic, title: two.lead.title, openedAt: two.openedAt,
      observedAt: two.lead.observedAt, closed: false, symbols: [], steps: [
        { kind: 'region', question: '核对最新分区', state: 'waiting', feed: 'dom', targetAt: null, check: null },
      ] }], truncated: false, excluded: 0,
  };
  data.usage = { gatewayReachable: false, gatewayReady: false } as Dashboard['usage'];
  const writes: string[] = [];
  page.on('request', req => { if (req.method() !== 'GET') writes.push(req.url()); });
  await page.route(url => url.pathname === api, r => r.fulfill({ json: data }));
  await page.goto(path + '?view=agent');
  const panel = page.getByRole('region', { name: '研究进度' });
  await expect(panel).toContainText('等网关恢复');
  await expect(panel).toContainText('研判失败');
  await panel.getByText(/本地继续核查/).click();
  await expect(page).toHaveURL(new RegExp('track=' + two.id));
  expect(writes).toEqual([]);
});

test('只读扫描进度不重载未变的研究，断线保留页面并在恢复时同步', async ({ page, request }) => {
  const data: Dashboard = await (await request.get(api)).json();
  Object.assign(data, { demo: false, enabled: true, running: true, scanVersion: 'v1' });
  data.policy.paused = false;
  let reads = 0;
  let checks = 0;
  await page.clock.install();
  await page.route(url => url.pathname === api, route => {
    reads++;
    return route.fulfill({ json: data });
  });
  await page.route(api + '/scan-version', route => {
    checks++;
    if (checks === 2) return route.abort();
    return route.fulfill({ json: { scanVersion: data.scanVersion } });
  });
  await page.goto(path);
  await expect(page.locator('.signal-stats')).toContainText('扫描中');
  await page.clock.fastForward(2200);
  await expect.poll(() => checks).toBe(1);
  expect(reads).toBe(1);
  await page.clock.fastForward(2200);
  await expect(page.getByText(/暂时无法读取本机进度/)).toBeVisible();
  await expect(page.locator('.signal-stats')).toContainText('扫描中');
  data.scanVersion = 'v2';
  data.running = false;
  data.nextScan = null;
  await page.clock.fastForward(8200);
  await expect(page.locator('.signal-stats')).toContainText('监测中');
  await expect(page.getByText(/暂时无法读取本机进度/)).toHaveCount(0);
  expect(reads).toBe(2);
});

test('同一预警能同时列出有利条件和原判断的反证，浏览和导出只读', async ({ page, request }) => {
  const data: Dashboard = await (await request.get(api)).json();
  const group = data.paths.find(p => p.key === 'investment')!;
  const event = data.events.find(e => group.events.includes(e.id))!;
  data.demo = false;
  data.enabled = true;
  data.events = [event];
  data.paths = [{ ...group, events: [event.id] }];
  const claim = { text: '客户回款进度仍需核实。', refs: ['E1'] };
  const fact = { label: '应收款项', value: 1800, unit: 'USD', basis: '期末余额', date: data.now.slice(0, 10),
    start: null, filed: null, source: 'fixture', url: null };
  event.result = {
    id: 'mock-evidence', model: 'fixture/gateway', createdAt: data.now, inputTokens: 100, outputTokens: 200,
    estimatedUsd: 0.01, cached: false, reading: { observation: claim, counterpoint: claim, nextCheck: claim },
    agent: { watchRef: 'X1', verdict: 'challenges', trigger: 'decrease', previousId: null, priorDate: null,
      steps: [], turns: 2, comparison: { ...claim, refs: ['E1', 'X1'] },
      evidence: [{ ref: 'X1', topic: 'MU.balance', fact }], opportunity: {
        expected: 'decrease', hypothesis: '若客户付款加快，营运资金占用可能下降。', alternative: '也可能来自销售放缓。',
      } },
  };
  event.assessment = { status: 'challenged', challenging: 1, supporting: 0, undecided: 0, updatedAt: data.now,
    headline: '交叉核对', evidence: '应收增速超过营收增速。', nextCheck: '核对下一季度。' };
  const writes: string[] = [];
  page.on('request', r => { if (r.method() !== 'GET') writes.push(r.url()); });
  await page.route('**/api/v1/research/radar?**', route => route.fulfill({ json: data }));
  await page.goto(path + '?view=paths&brief=ideas');
  const digest = page.getByRole('region', { name: '主动研究摘要' });
  await expect(digest).toContainText('应收款项低于基准');
  await expect(digest).toContainText('应收增速超过营收增速');
  await expect(digest).toContainText('还需核对收入');
  const download = page.waitForEvent('download');
  await digest.getByRole('button', { name: '导出这 1 条' }).click();
  expect((await download).suggestedFilename()).toMatch(/^richman-radar-/);
  await digest.getByRole('button', { name: /原判断有反证/ }).click();
  await expect(page).toHaveURL(/brief=contrary/);
  await expect(digest).toContainText('失效条件');
  await digest.getByRole('link', { name: /查看传导路径/ }).click();
  await expect(page).toHaveURL(new RegExp('focus=' + event.id));
  await expect(page.getByRole('region', { name: '传导假设与证据' })).toContainText('机会假设');
  expect(writes).toEqual([]);
});

test('AIHOT 开启但未拿到首轮额度时解释原因并直达本地归档', async ({ request, page }) => {
  const sample: Dashboard = await (await request.get(api)).json();
  sample.demo = false;
  sample.enabled = sample.aihotEnabled = true;
  sample.policy = { ...sample.policy, paused: false, dailyRequests: 16 };
  sample.feeds = ['cloud', 'nvda'].map(key => ({
    group: 'aihot', name: key, key, state: 'empty', items: null, dueAt: null, checkedAt: null, fetchedAt: null,
  }));
  sample.headlines = [];
  sample.usage = { remainingRequests: 0, requests: 16, estimatedUsd: 0, calls: 0 } as Dashboard['usage'];
  await page.route('**/api/v1/research/radar?**', route => route.fulfill({ json: sample }));
  await page.setViewportSize({ width: 360, height: 780 });
  await page.goto('/settings?section=news');
  await page.getByRole('link', { name: 'AIHOT 采集状态' }).click();
  await expect(page).toHaveURL(/view=feeds#aihot-feeds/);
  const group = page.getByRole('group', { name: 'AIHOT 采集进度' });
  await expect(group).toContainText('已检查 0/2 个来源');
  await expect(group).toContainText('今日剩余自动请求 0 次');
  await expect(group).toContainText('UTC 零点后重新分配');
  await expect(group.getByRole('link', { name: '查看采集预算' })).toHaveAttribute('href', /view=controls/);
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true);
  sample.usage!.remainingRequests = 7;
  sample.usage!.plan = { flexibleLeft: 7, nextRelease: '2026-12-21T11:20:00Z', released: 0, weeklyFor: null };
  sample.feeds[0].checkedAt = sample.now;
  sample.feeds[0].state = 'failed';
  await page.reload();
  await expect(group).toContainText('已检查 1/2 个来源');
  await expect(group).toContainText('1 个来源检查失败');
  await expect(group).toContainText('等待下一批额度');
  await group.getByRole('link', { name: '查看 AIHOT 新闻档案' }).click();
  await expect(page.locator('.news-applied')).toHaveText('aihot');
  await page.getByRole('button', { name: /展开筛选/ }).click();
  await expect(page.getByRole('textbox', { name: '来源' })).toHaveValue('aihot');
});

test('长预警只占一行，键盘阅读时保留，离开后自动消失且未读入口可用', async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 844 });
  await page.clock.install();
  const item = { id: 'f'.repeat(32), updatedAt: '2026-12-12T12:00:00Z', title: '负荷出现较大变化'.repeat(10), priority: true };
  await page.route('**/api/v1/research/radar/inbox', route => route.fulfill({
    json: { enabled: true, paused: false, unread: 1, latest: [item] },
  }));
  await page.goto('/');
  const toast = page.locator('.radar-toast');
  await expect(toast).toContainText(item.title);
  expect((await toast.boundingBox())!.height).toBeLessThanOrEqual(48);
  await toast.getByRole('link').focus();
  await page.clock.fastForward(10_000);
  await expect(toast).toBeVisible();
  const bell = page.getByRole('link', { name: '主动预警，1 条未读' });
  await bell.focus();
  await page.clock.fastForward(9_000);
  await expect(toast).toHaveCount(0);
  await expect(bell).toHaveAttribute('href', /filter=unread/);
});

test('首页加载完成不会抢走正在阅读的预警焦点，按 Esc 后可继续查看未读', async ({ page }) => {
  let finish!: () => void;
  const loading = new Promise<void>(resolve => { finish = resolve; });
  await page.route('**/api/v1/research/overview*', async route => {
    await loading;
    await route.continue();
  });
  const item = { id: 'f'.repeat(32), updatedAt: '2026-12-12T12:00:00Z', title: '负荷变化', priority: true };
  await page.route('**/api/v1/research/radar/inbox', route => route.fulfill({
    json: { enabled: true, paused: false, unread: 1, latest: [item] },
  }));
  await page.goto('/');
  const toast = page.locator('.radar-toast');
  const link = toast.getByRole('link');
  await link.focus();
  finish();
  await expect(page.locator('main h1')).toBeVisible();
  await expect(link).toBeFocused();
  await page.keyboard.press('Tab');
  await expect(toast.getByRole('button')).toBeFocused();
  await page.keyboard.press('Escape');
  await expect(toast).toHaveCount(0);
  await expect(page.getByRole('link', { name: '主动预警，1 条未读' })).toBeFocused();
});
