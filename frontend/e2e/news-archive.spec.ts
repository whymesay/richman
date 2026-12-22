import { expect, test } from '@playwright/test';
import type { ArticleDetail } from '../src/research/contract';

test('opens the local archive from intelligence and keeps demo collection offline', async ({ page }) => {
  await page.goto('/intelligence');
  await page.getByRole('link', { name: '新闻档案' }).click();
  await expect(page.getByRole('heading', { name: '新闻档案' })).toBeVisible();
  await expect(page.getByText(/当前未启用正文采集/)).toBeVisible();
  await page.getByRole('link', { name: '采集设置' }).click();
  await expect(page.getByRole('combobox', { name: '新闻正文归档' })).toHaveValue('0');
  await page.goto('/settings?section=news');
  await expect(page.getByLabel('正文每日请求上限')).toHaveValue('200');
  await expect(page.getByLabel('正文采集间隔（秒）')).toHaveValue('15');
});

test('searches past text, switches versions and queues a retry on a narrow screen', async ({ page }) => {
  await page.setViewportSize({ width: 360, height: 800 });
  const article: ArticleDetail = {
    prioritized: false,
    id: 'a'.repeat(64), title: '芯片产能计划', publisher: '新闻室', author: '研究组',
    version: '1', versions: ['2', '1'], capturedAt: '2026-12-20T07:00:00Z', publishedAt: '2026-12-20T06:00:00Z',
    url: 'https://example.org/item', summary: '发布计划', sources: ['rss'], instruments: ['XNAS:NVDA'],
    state: 'failed', current: false, nextAttemptAt: null, attempts: 4, issue: 'http_503', origin: 'feed',
    body: '首版计划在苏州投产。<script>wrong()</script>',
  };
  let retried = false;
  await page.route('**/api/v1/research/news**', async route => {
    const url = new URL(route.request().url());
    if (url.pathname.endsWith('/retry')) {
      expect(route.request().method()).toBe('POST');
      retried = true;
      return route.fulfill({ status: 204 });
    }
    if (url.pathname.endsWith(article.id)) {
      return route.fulfill({ json: url.searchParams.get('version') === '2' ?
        { ...article, version: '2', current: true, body: '', origin: 'metadata', state: retried ? 'pending' : 'failed' } : article });
    }
    const items = url.searchParams.get('q') === '苏州' ? [article] : [];
    return route.fulfill({ json: { enabled: true, items, hasMore: false, dailyLimit: 40, requests: 3 } });
  });
  await page.goto('/intelligence/news');
  await page.getByRole('searchbox', { name: '全文检索' }).fill('苏州');
  await page.getByRole('button', { name: '检索', exact: true }).click();
  await page.getByRole('link', { name: '芯片产能计划' }).click();
  await expect(page.locator('.news-body')).toHaveText(article.body);
  await page.getByRole('button', { name: '定位正文关键词' }).click();
  await expect(page.locator('.news-body mark')).toHaveText('苏州');
  await expect(page.locator('.news-body mark')).toBeInViewport();
  await expect(page.locator('.news-body script')).toHaveCount(0);
  await page.getByLabel('历史版本').selectOption('2');
  await page.getByRole('button', { name: '补采正文' }).click();
  await expect(page.getByText('已加入采集队列。')).toBeVisible();
  expect(retried).toBe(true);
  await expect(page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).resolves.toBe(true);
  await page.getByRole('link', { name: '返回结果' }).click();
  await expect(page.getByRole('searchbox', { name: '全文检索' })).toHaveValue('苏州');
  await expect(page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).resolves.toBe(true);
});

test('个股阅读本地版本，保留标的筛选，采集状态变化后不替换已选版本', async ({ page }) => {
  const overview = await (await page.request.get('/api/v1/instruments/XNAS%3AAAPL/overview')).json();
  const first = {
    id: 'n1', title: '第一项更新', publisher: '研究室', url: 'https://example.test/update',
    publishedAt: '2026-12-20T07:00:00Z',
  };
  const second = { ...first, id: 'n2', title: '第二项更新', url: 'https://example.test/update-2' };
  const link = { id: 'b'.repeat(64), version: '25', hasBody: true };
  const pending = { id: 'c'.repeat(64), version: '26', hasBody: false };
  overview.news = [first, second];
  overview.newsMeta.source = 'yfinance';
  overview.archivedNews = { n1: link, n2: pending };
  const item: ArticleDetail = {
    prioritized: false,
    ...first, ...link, versions: ['25'], capturedAt: first.publishedAt, author: '', summary: '', sources: ['yfinance'],
    instruments: ['XNAS:AAPL'], state: 'ready', current: true, nextAttemptAt: null, attempts: 0, issue: null,
    origin: 'page', body: '已归档的原文内容',
  };
  let completed = false;
  await page.clock.install();
  await page.route('**/api/v1/instruments/*/overview', route => route.fulfill({ json: overview }));
  await page.route('**/api/v1/research/news**', route => {
    const url = new URL(route.request().url());
    if (url.pathname.endsWith(link.id)) return route.fulfill({ json: item });
    if (url.pathname.endsWith(pending.id)) {
      const current = !url.searchParams.has('version');
      return route.fulfill({ json: {
        ...item, ...second, ...pending, current: current || !completed, state: completed ? 'ready' : 'fetching',
        version: current ? '27' : '26', versions: completed ? ['27', '26'] : ['26'],
        origin: current ? 'page' : 'metadata', body: current ? '新采集的正文内容' : '',
      } });
    }
    return route.fulfill({ json: { enabled: true, items: [item], hasMore: false, requests: 4, dailyLimit: 150 } });
  });
  await page.goto('/stocks/XNAS%3AAAPL');
  const news = page.getByRole('region', { name: '个股新闻' });
  await expect(news.getByRole('link', { name: '第一项更新', exact: true })).toHaveAttribute('href', first.url);
  await expect(news.getByRole('link', { name: '本标的档案' })).toHaveAttribute('href', '/intelligence/news?instrument=XNAS%3AAAPL');
  await news.getByRole('link', { name: '阅读正文 · 第一项更新' }).click();
  await expect(page).toHaveURL('/intelligence/news?instrument=XNAS%3AAAPL&id=' + link.id + '&version=25');
  await expect(page.getByText(item.body)).toBeVisible();
  await page.getByRole('link', { name: '返回结果' }).click();
  await expect(page.getByLabel('标的 ID')).toHaveValue('XNAS:AAPL');
  await page.goBack();
  await page.goBack();
  await news.getByRole('link', { name: '查看采集状态 · 第二项更新' }).click();
  await expect(page.getByText('正在等候正文，采集进度将自动刷新。')).toBeVisible();
  completed = true;
  await page.clock.fastForward(31_000);
  await expect(page.getByText('此版本未收录正文。')).toBeVisible();
  await expect(page.getByLabel('历史版本')).toHaveValue('26');
  await page.getByRole('link', { name: '查看最新版本' }).click();
  await expect(page.getByText('新采集的正文内容')).toBeVisible();
  await expect(page.getByLabel('历史版本')).toHaveValue('27');
});

test('情报和盘前报告直接打开引用的正文版本，盘前跳转定位到对应事件', async ({ page }) => {
  const report = await (await page.request.get('/api/v1/research/overview?period=weekly')).json();
  const archive = { id: 'e'.repeat(64), version: '5' };
  const item = report.events[0];
  item.title = '今日重点情报';
  item.evidence = [{ ...item.evidence[0], title: item.title, kind: 'news',
    material: { excerpts: [{ label: '版本五', text: '历史正文摘要', archive, url: null }], financials: [] } }];
  report.events = [item];
  report.period = 'premarket';
  await page.route('**/api/v1/research/overview*', route => route.fulfill({ json: report }));
  await page.route('**/api/v1/research/status*', route => route.fulfill({ json: { reportId: report.id, markStatuses: {} } }));
  await page.route('**/api/v1/research/events*', route => route.fulfill({ json: [item] }));
  await page.goto('/?view=market&period=premarket');
  const main = page.getByRole('main');
  await main.getByRole('button', { name: '展开盘前准备' }).click();
  await main.getByRole('region', { name: '盘前准备' }).getByRole('link', { name: item.title }).click();
  await expect(page).toHaveURL('/?view=market&period=premarket#event-' + item.id);
  const entry = main.locator('li:target');
  await expect(entry).toBeInViewport();
  const path = '/intelligence/news?id=' + archive.id + '&version=5';
  await expect(entry.getByRole('link', { name: /阅读正文/ })).toHaveAttribute('href', path);
  await page.goto('/intelligence');
  await expect(main.getByRole('link', { name: /阅读正文/ })).toHaveAttribute('href', path);
});

test('全库状态独立于当前筛选，手动补采和额度限制均有明确反馈', async ({ page }) => {
  await page.setViewportSize({ width: 360, height: 800 });
  let prioritized = false;
  let requests = 19;
  const id = 'd'.repeat(64);
  const summary = { counts: { pending: 22, ready: 4, retry: 0, fetching: 1, failed: 3 }, withBody: 5, versions: 47,
    virtualDns: 2, blockedHosts: 1 };
  await page.route('**/api/v1/research/news**', route => {
    const url = new URL(route.request().url());
    const item: ArticleDetail = { id, version: '3', versions: ['3'], publishedAt: '2026-12-20T10:00:00Z',
      title: '第一篇公告', publisher: '每日消息', url: 'https://example.test/article', author: '', summary: '',
      capturedAt: '2026-12-20T11:00:00Z', instruments: [], sources: ['rss'], origin: 'metadata', prioritized,
      state: 'pending', issue: null, attempts: 0, current: true, nextAttemptAt: null, body: '' };
    if (url.pathname.endsWith('/retry')) {
      prioritized = true;
      requests = 20;
      return route.fulfill({ status: 204 });
    }
    if (url.pathname.endsWith(id)) return route.fulfill({ json: item });
    const data = { enabled: true, dailyLimit: 20, requests, hasMore: false, stats: summary, items: [item] };
    return route.fulfill({ json: data });
  });
  await page.goto('/intelligence/news?source=rss&offset=20');
  const stats = page.getByRole('region', { name: '全库采集概况' });
  await expect(stats).toContainText('全库 30 篇');
  await expect(stats).toContainText('当前有正文 5 篇');
  await expect(stats).toContainText('共 47 个版本');
  await expect(stats).toContainText('3 篇因地址校验失败');
  await expect(stats).toContainText('DNS');
  await stats.getByRole('link', { name: '待采集 22' }).click();
  await expect(page).toHaveURL('/intelligence/news?source=rss&state=pending');
  const firstLink = page.getByRole('link', { name: '第一篇公告' });
  await expect(firstLink).toBeInViewport({ ratio: 1 });
  expect((await firstLink.boundingBox())!.y).toBeLessThan(700);
  await expect(page.locator('.news-applied')).toContainText('rss · 待采集');
  await page.getByRole('button', { name: /展开筛选/ }).click();
  await expect(page.getByRole('combobox', { name: '采集状态' })).toHaveValue('pending');
  await page.getByRole('button', { name: /收起筛选/ }).click();
  await page.getByRole('link', { name: '第一篇公告' }).click();
  await page.getByRole('button', { name: '优先采集' }).click();
  await expect(page.getByText(/已优先排队/)).toBeVisible();
  await expect(page.getByText(/UTC 零点后继续处理/)).toBeVisible();
  await expect(page.getByText(/正在等候正文/)).toHaveCount(0);
  await expect(page.getByRole('button', { name: '优先采集' })).toHaveCount(0);
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true);
});

test('从个股直达档案时布局独立，检索保留筛选并在本地拦截无效日期', async ({ page }) => {
  await page.setViewportSize({ width: 1269, height: 714 });
  await page.goto('/intelligence/news?instrument=XNAS%3ANVDA');
  const filters = page.locator('.news-layout > section').first();
  const results = page.locator('.news-layout > section').last();
  expect((await results.boundingBox())!.width).toBeGreaterThan((await filters.boundingBox())!.width * 1.8);
  await page.getByRole('searchbox', { name: '全文检索' }).fill(' [rate]+  ');
  await page.getByLabel('发布起日').fill('2026-11-13');
  await page.getByLabel('发布止日').fill('2026-11-01');
  await page.getByRole('button', { name: '检索', exact: true }).click();
  await expect(page.getByRole('alert')).toContainText('发布止日不能早于发布起日');
  await expect(page).toHaveURL('/intelligence/news?instrument=XNAS%3ANVDA');
  await page.getByLabel('发布止日').fill('2026-11-15');
  await page.getByRole('button', { name: '检索', exact: true }).click();
  await expect(page).toHaveURL('/intelligence/news?q=%5Brate%5D%2B&instrument=XNAS%3ANVDA&start=2026-11-13&end=2026-11-15');
  await page.setViewportSize({ width: 360, height: 800 });
  await expect(page.getByLabel('标的 ID')).not.toBeVisible();
  await expect(page.locator('.news-applied')).toContainText('XNAS:NVDA');
  await page.getByRole('link', { name: '清除筛选' }).click();
  await expect(page).toHaveURL('/intelligence/news');
  await expect(page.getByRole('searchbox', { name: '全文检索' })).toHaveValue('');
  await expect(page.locator('.news-applied')).toHaveCount(0);
});

test('行情源为空时按标的补充档案，只展示七天内当前版本并直达正文', async ({ page }) => {
  const overview = await (await page.request.get('/api/v1/instruments/XNAS%3AAAPL/overview')).json();
  overview.newsMeta = { source: 'yfinance', status: 'empty', through: null, fetchedAt: '2026-12-21T09:30:00Z' };
  overview.news = [];
  const item: ArticleDetail = {
    id: 'a'.repeat(64), title: '产能计划延期', publisher: '新闻室', author: '研究组',
    version: '9', versions: ['9', '7'], capturedAt: '2026-12-20T07:00:00Z', publishedAt: '2026-12-20T06:00:00Z',
    url: 'https://example.org/item', summary: '发布计划', sources: ['rss'], instruments: ['XNAS:AAPL'],
    state: 'ready', current: true, nextAttemptAt: null, attempts: 1, issue: null, origin: 'page',
    body: '新产线将于本月启动。', prioritized: false,
  };
  await page.setViewportSize({ width: 360, height: 800 });
  await page.clock.install({ time: new Date('2026-12-21T09:35:00Z') });
  await page.route('**/api/v1/instruments/*/overview', route => route.fulfill({ json: overview }));
  await page.route('**/api/v1/research/news**', route => {
    const url = new URL(route.request().url());
    if (url.pathname.endsWith(item.id)) return route.fulfill({ json: item });
    expect(url.searchParams.get('instrument')).toBe('XNAS:AAPL');
    if (url.searchParams.has('start')) {
      expect(url.searchParams.get('start')).toBe('2026-12-14');
      expect(url.searchParams.get('end')).toBe('2026-12-21');
    }
    const unrelated = [
      { instruments: ['XNAS:QQQ'] }, { current: false },
      { publishedAt: '2026-12-14T07:00:00Z' }, { publishedAt: '2026-12-21T12:45:00Z' },
    ].map((props, i) => ({ ...item, ...props, title: '无关档案' + i, url: 'https://example.org/' + i, id: i.toString().repeat(64) }));
    const items = [item, ...unrelated, { ...item, id: 'b'.repeat(64) },
      { ...item, title: '同一版本', url: item.url + '?src=abc' },
      { ...item, id: 'c'.repeat(64), url: 'javascript:void(0)', title: '新线进展', origin: 'metadata', publishedAt: '2026-12-21T08:00:00Z' },
    ];
    return route.fulfill({ json: { enabled: true, items, hasMore: false, dailyLimit: 40, requests: 3 } });
  });
  await page.goto('/stocks/XNAS%3AAAPL');
  const news = page.getByRole('region', { name: '个股新闻' });
  await expect(news.getByRole('listitem')).toHaveCount(2);
  await expect(news.getByRole('listitem').first()).toContainText('新线进展');
  await expect(news.getByRole('link', { name: '新线进展', exact: true })).toHaveCount(0);
  await expect(news.getByRole('link', { name: '查看采集状态 · 新线进展' })).toBeVisible();
  await expect(news).toContainText('本地档案 · 新闻室');
  await expect(news).not.toContainText('暂无');
  await expect(page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).resolves.toBe(true);
  await news.getByRole('link', { name: '阅读正文 · 产能计划延期' }).click();
  await expect(page).toHaveURL('/intelligence/news?instrument=XNAS%3AAAPL&id=' + item.id + '&version=9');
  await expect(page.locator('.news-body')).toHaveText(item.body);
});

test('标的新闻在本地读取失败时保留行情快照，重试去重并在切换标的后清空', async ({ page }) => {
  const overview = await (await page.request.get('/api/v1/instruments/XNAS%3AAAPL/overview')).json();
  const publishedAt = new Date(Date.now() - 3_600_000).toISOString();
  const same = { id: 'm1', title: '今日公告', url: 'https://example.test/item', publisher: '通讯社', publishedAt };
  overview.news = [same];
  overview.newsMeta.source = 'yfinance';
  overview.archivedNews = { m1: { id: 'a'.repeat(64), version: '12', hasBody: true } };
  const item = {
    ...same, id: 'a'.repeat(64), version: '14', instruments: ['XNAS:AAPL'], current: true, origin: 'page',
    url: same.url + '?utm_medium=appp', title: '同一稿件新标题',
  };
  let error = true;
  await page.route('**/api/v1/instruments/*AAAPL/overview', route => route.fulfill({ json: overview }));
  await page.route('**/api/v1/research/news**', route => {
    if (error) return route.fulfill({ status: 503 });
    const items = [item, { ...item, id: 'd'.repeat(64), title: '相关联的另一条消息', url: same.url + '2' }];
    return route.fulfill({ json: { enabled: true, items, hasMore: false, dailyLimit: 40, requests: 3 } });
  });
  await page.goto('/stocks/XNAS%3AAAPL');
  const news = page.getByRole('region', { name: '个股新闻' });
  await expect(news).toContainText('暂时无法读取本地档案');
  await expect(news).toContainText('今日公告');
  error = false;
  await news.getByRole('button', { name: '重读档案' }).click();
  await expect(news.getByRole('listitem')).toHaveCount(2);
  await expect(news.getByRole('link', { name: '阅读正文 · 今日公告' })).toHaveAttribute('href', /version=12$/);
  await expect(news).toContainText('相关联的另一条消息');
  await expect(news).not.toContainText('同一稿件新标题');
  await page.goto('/stocks/XNAS%3AMSFT');
  await expect(news).toBeVisible();
  await expect(news).not.toContainText('相关联的另一条消息');
  await expect(news).not.toContainText('今日公告');
});

test('批量补采只提交本页失败且缺正文的当前版本，保留筛选并说明跳过项', async ({ page }) => {
  await page.setViewportSize({ width: 320, height: 720 });
  const writes: unknown[] = [];
  const item = {
    id: '1'.repeat(64), version: '11', publishedAt: '2026-12-20T10:00:00Z', capturedAt: '2026-12-20T11:00:00Z',
    title: '缺正文甲', publisher: '每日消息', url: 'https://example.test/article', author: '', summary: '',
    instruments: ['XNAS:MU'], sources: ['rss'], origin: 'metadata', prioritized: false,
    state: 'failed', issue: 'virtual_dns', attempts: 1, current: true, nextAttemptAt: null,
  };
  const other = { ...item, id: '2'.repeat(64), version: '14', title: '缺正文乙', sources: ['aihot:fed', 'rss'] };
  const hidden = { ...item, id: '3'.repeat(64), version: '15', title: '停用来源', sources: ['aihot:fed'] };
  const rows = [
    item, hidden, { ...item, id: '4'.repeat(64), title: '历史检索版本', current: false },
    { ...item, id: '5'.repeat(64), title: '已有正文', origin: 'page' }, other,
  ];
  await page.route('**/api/v1/research/news**', route => {
    const url = new URL(route.request().url());
    if (url.pathname.endsWith('/news/retry')) {
      writes.push(route.request().postDataJSON());
      if (writes.length === 1) return route.fulfill({ status: 503, json: {} });
      return route.fulfill({ json: { queued: 1, skipped: 1 } });
    }
    if (url.pathname.endsWith('/' + hidden.id)) {
      return route.fulfill({ json: { ...hidden, body: '', versions: ['15'] } });
    }
    const items = writes.length > 1 ? rows.slice(1, -1) : rows;
    return route.fulfill({ json: { enabled: true, aihotEnabled: false, hasMore: false, dailyLimit: 10, requests: 10,
      items, stats: { counts: { ready: 0, failed: items.length, pending: 3, fetching: 0, retry: 0 },
        versions: 18, virtualDns: 3, blockedHosts: 0, withBody: 2 } } });
  });
  const url = '/intelligence/news?state=failed&instrument=XNAS%3AMU&offset=20';
  await page.goto(url);
  const review = page.getByRole('button', { name: '补采本页失败正文（2）' });
  await review.click();
  const group = page.getByRole('group', { name: '确认批量补采' });
  await expect(group).toContainText('请先确认本机已恢复公网解析');
  await group.getByRole('button', { name: '取消' }).click();
  await expect(group).toHaveCount(0);
  expect(writes).toHaveLength(0);
  await review.click();
  await group.getByRole('button', { name: '确认加入队列' }).click();
  await expect(page.getByText(/操作未完成/)).toBeVisible();
  await group.getByRole('button', { name: '确认加入队列' }).click();
  await expect(page.getByText(/1 篇已加入补采队列.*已跳过 1 篇/)).toBeVisible();
  await expect(review).toHaveCount(0);
  const body = { items: [{ id: item.id, version: '11' }, { id: other.id, version: '14' }] };
  expect(writes).toEqual([body, body]);
  await expect(page).toHaveURL(url);
  await expect(page.getByText('缺正文甲')).toHaveCount(0);
  await expect(page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).resolves.toBe(true);
  await page.getByRole('link', { name: '停用来源' }).click();
  await expect(page.getByText(/该文章只来自 AIHOT/)).toBeVisible();
  await expect(page.getByRole('button', { name: '补采正文' })).toHaveCount(0);
  await expect(page.getByText(/已加入补采队列/)).toHaveCount(0);
  await page.getByRole('link', { name: '返回结果' }).click();
  await expect(page).toHaveURL(url);
});

test('复查仅提交失败版本，复查结果不自动入队，保留其余可补采条目的顺序', async ({ page }) => {
  await page.setViewportSize({ width: 320, height: 720 });
  const items = ['virtual_dns', 'network', 'blocked_host', 'virtual_dns'].map((issue, index) => ({
    id: String(index + 1).repeat(64), version: String(index + 1), publishedAt: '2026-12-20T10:00:00Z',
    capturedAt: '2026-12-20T11:00:00Z', title: '文章' + index, publisher: '每日消息',
    url: 'https://syndicated-business-news-' + index + '.example.test/story?secret=no', author: '', summary: '',
    instruments: [], sources: ['rss'], origin: 'metadata', prioritized: false,
    state: 'failed', issue, attempts: 1, current: true, nextAttemptAt: null,
  }));
  const refs = items.map(({ id, version }) => ({ id, version }));
  const checks: unknown[] = [];
  const writes: unknown[] = [];
  await page.route('**/api/v1/research/news**', route => {
    const url = new URL(route.request().url());
    if (url.pathname.endsWith('/news/check-addresses')) {
      checks.push(route.request().postDataJSON());
      if (checks.length === 1) return route.fulfill({ status: 409, json: { detail: 'news_address_check_unavailable' } });
      return route.fulfill({ json: { checkedAt: '2026-12-20T11:59:00Z', items: [
        { ...refs[0], result: 'virtual_dns' }, { ...refs[2], result: 'public' },
        { ...refs[3], version: '99', result: 'public' },
      ] } });
    }
    if (url.pathname.endsWith('/news/retry')) {
      writes.push(route.request().postDataJSON());
      return route.fulfill({ json: { queued: 2, skipped: 0 } });
    }
    return route.fulfill({ json: { enabled: true, aihotEnabled: false, hasMore: false, dailyLimit: 10, requests: 0,
      items, stats: { counts: { ready: 0, failed: 4, pending: 0, fetching: 0, retry: 0 },
        versions: 4, virtualDns: 2, blockedHosts: 1, withBody: 0 } } });
  });
  await page.goto('/intelligence/news?state=failed');
  const open = page.getByRole('button', { name: '补采本页失败正文（4）' });
  await open.click();
  const group = page.getByRole('group', { name: '确认批量补采' });
  const check = group.getByRole('button', { name: '复查本机解析' });
  expect(checks).toHaveLength(0);
  await check.click();
  await expect(group.getByRole('alert')).toContainText('未能完成复查');
  await expect(group.getByRole('button', { name: '确认加入队列' })).toBeDisabled();
  await check.click();
  const summary = group.getByRole('status');
  await expect(summary).toContainText('3 篇中 1 篇解析正常');
  await expect(summary).toContainText('syndicated-business-news-0.example.test · 仍是代理虚拟地址');
  await expect(summary).toContainText('状态已变，跳过');
  await expect(summary).not.toContainText('secret');
  expect(writes).toEqual([]);
  await expect(page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).resolves.toBe(true);
  await group.getByRole('button', { name: '取消' }).click();
  await open.click();
  await expect(summary).toHaveCount(0);
  await check.click();
  await group.getByRole('button', { name: '确认加入队列（2）' }).click();
  await expect(page.getByText('2 篇已加入补采队列。')).toBeVisible();
  expect(checks).toEqual(Array(3).fill({ items: [refs[0], refs[2], refs[3]] }));
  expect(writes).toEqual([{ items: [refs[1], refs[2]] }]);
});

test('AIHOT 档案保留查询条件，区分订阅额度、正文额度和未开启的功能', async ({ page }) => {
  await page.setViewportSize({ width: 320, height: 810 });
  let aihotEnabled = true;
  await page.route('**/api/v1/research/news**', route => {
    expect(route.request().method()).toBe('GET');
    return route.fulfill({ json: { enabled: true, aihotEnabled, items: [], hasMore: false, dailyLimit: 20, requests: 0 } });
  });
  await page.goto('/intelligence/news?q=NVDA&source=rss&offset=20');
  await page.getByRole('link', { name: '只看 AIHOT' }).click();
  await expect(page).toHaveURL('/intelligence/news?q=NVDA&source=aihot');
  await expect(page.getByText(/官方订阅使用主动预警的采集额度/)).toBeVisible();
  await expect(page.getByRole('link', { name: '查看订阅进度和剩余额度' }))
    .toHaveAttribute('href', '/workspace/radar?view=feeds#aihot-feeds');
  await page.getByRole('link', { name: '全部来源' }).click();
  await expect(page).toHaveURL('/intelligence/news?q=NVDA');
  aihotEnabled = false;
  await page.goto('/intelligence/news?source=aihot%3Anvda');
  await expect(page.getByRole('link', { name: '系统设置 → 功能开关' })).toHaveAttribute('href', '/settings?section=features');
  await expect(page.getByRole('link', { name: '查看订阅进度和剩余额度' })).toHaveCount(0);
  expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(320);
});
