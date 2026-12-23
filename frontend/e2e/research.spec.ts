import { expect, test } from '@playwright/test';

test('generates a demo report and reopens its archived evidence', async ({ page }) => {
  await page.goto('/');
  const main = page.getByRole('main');
  await expect(main.getByRole('heading', { name: '市场总览', exact: true })).toBeVisible();
  await main.getByRole('button', { name: '盘后', exact: true }).click();
  await expect(main.getByRole('heading', { name: '暂无盘后报告' })).toBeVisible();
  await main.getByRole('button', { name: '生成研究', exact: true }).click();

  const headline = main.locator('#research-lead-title');
  await expect(headline).toBeVisible({ timeout: 15_000 });
  await expect(main.getByText('本地规则', { exact: true })).toBeVisible();
  const title = await headline.innerText();
  const marketMoves = main.locator('.dash-hero').getByRole('region', { name: '市场涨跌', exact: true });
  await expect(marketMoves.getByText('最近完整日线')).toBeVisible();
  await expect(marketMoves.getByRole('link', { name: /^QQQ / })).toHaveAttribute('href', '/stocks/XNAS%3AQQQ');
  const marketMatrix = main.getByRole('region', { name: '市场观测矩阵' });
  await main.getByRole('group', { name: '资产类别筛选' }).getByRole('button', { name: /^加密/ }).click();
  await expect(page).toHaveURL(/\?period=close&asset=crypto$/);
  await expect(marketMatrix.getByRole('link', { name: 'BTC/USD', exact: true })).toBeVisible();
  await expect(marketMatrix.getByRole('link', { name: 'QQQ', exact: true })).toHaveCount(0);
  const desktopViewport = page.viewportSize()!;
  await page.setViewportSize({ width: 390, height: 844 });
  await expect(marketMatrix).toHaveAttribute('data-overflow', 'start');
  await expect(marketMatrix).toHaveAccessibleDescription('可横向滚动查看其余列');
  const symbolCell = marketMatrix.getByRole('rowheader', { name: /BTC\/USD/ });
  const symbolX = await symbolCell.evaluate((cell) => cell.getBoundingClientRect().left);
  await marketMatrix.press('ArrowRight');
  await expect.poll(() => marketMatrix.evaluate((viewport) => viewport.scrollLeft)).toBeGreaterThan(0);
  expect(await symbolCell.evaluate((cell) => cell.getBoundingClientRect().left)).toBeCloseTo(symbolX);
  await page.setViewportSize(desktopViewport);
  const citation = main.getByRole('list', { name: '主要市场观察' })
    .getByRole('link', { name: '证据 1 · QQQ 收盘价', exact: true });
  await citation.click();
  await expect(main.getByRole('heading', { name: '研究证据', exact: true })).toBeVisible();
  const evidenceUrl = page.url();
  await expect(page).toHaveURL(/\/history\/evidence\/[^/?]+\?reportId=[^&]+$/);
  const reportId = new URL(evidenceUrl).searchParams.get('reportId');
  const savedReportPath = `/history/${reportId}`;
  await expect(main.getByRole('link', { name: '查看原报告' })).toHaveAttribute('href', savedReportPath);
  await expect(main.getByRole('link', { name: 'QQQ 收盘价', exact: true })).toBeVisible();
  await expect(main.getByText(/^本地样例/)).toBeVisible();

  await main.getByRole('link', { name: '研究历史', exact: true }).click();
  await expect(main.getByRole('heading', { name: '已保存的报告' })).toBeVisible();
  const savedReport = main.getByRole('link', { name: title, exact: true }).and(main.locator(`a[href="${savedReportPath}"]`));
  await expect(savedReport).toHaveAttribute('href', savedReportPath);
  await savedReport.click();
  await expect(main.getByRole('heading', { name: '盘后研究记录' })).toBeVisible();
  await expect(main.getByRole('link', { name: '查看本期自主研究' })).toHaveAttribute('href',
    `/agents?topicReport=${reportId}#agent-topics`);
  await expect(headline).toHaveText(title);
  await citation.click();
  await expect(page).toHaveURL(evidenceUrl);
  await expect(main.getByRole('link', { name: 'QQQ 收盘价', exact: true })).toBeVisible();

  await page.goto('/workspace');
  await main.getByRole('button', { name: '财报后表现' }).click();
  const question = main.getByLabel('研究问题');
  await expect(question).toBeFocused();
  await question.fill('MU 和 BTC/USD 最近 30 天的日收益相关性如何？');
  await question.press('Control+Enter');
  await expect(page).toHaveURL(/\/workspace\/[a-f0-9]+$/);
  const correlationCitation = main.getByRole('link', { name: /证据.*日收益相关性/ }).first();
  await correlationCitation.click();
  const drawer = page.getByRole('dialog', { name: '引用证据' });
  const samples = drawer.getByRole('table', { name: '计算使用的逐日收益' });
  await expect(samples.getByRole('columnheader', { name: 'XNAS:MU' })).toBeVisible();
  await expect(samples.getByRole('columnheader', { name: 'CRYPTO:BTC-USD' })).toBeVisible();
  await expect(samples.getByRole('row').nth(1)).toBeVisible();
  await expect(drawer.getByRole('link', { name: /查看完整精度数据/ })).toHaveAttribute('href', /\/api\/v1\/research\/evidence\/[a-f0-9]+$/);
  await page.setViewportSize({ width: 390, height: 844 });
  await drawer.getByRole('button', { name: '返回问答' }).press('Escape');
  await expect(drawer).toBeHidden();
  await expect(correlationCitation).toBeFocused();
});

test('restores the jump trigger after activation without pointer focus and respects a keyboard origin', async ({ page }) => {
  await page.goto('/macro');
  const heading = page.getByRole('heading', { name: '宏观经济', exact: true });
  const trigger = page.getByRole('button', { name: '快速跳转' });
  const dialog = page.getByRole('dialog', { name: '快速跳转' });
  await heading.focus();
  await trigger.evaluate(element => (element as HTMLButtonElement).click());
  await dialog.getByRole('searchbox').press('Escape');
  await expect(trigger).toBeFocused();
  await heading.focus();
  await page.keyboard.press('Control+k');
  await dialog.getByRole('searchbox').press('Escape');
  await expect(heading).toBeFocused();
});

test('searches and opens a page with the keyboard, and restores focus on Escape', async ({ page }) => {
  const desktopViewport = page.viewportSize()!;
  await page.goto('/macro');
  const trigger = page.getByRole('button', { name: '快速跳转' });
  await trigger.click();
  const jump = page.getByRole('dialog', { name: '快速跳转' });
  const search = jump.getByRole('searchbox', { name: '搜索页面' });
  await expect(search).toBeFocused();
  await search.fill('不存在的页面');
  await expect(jump.getByRole('status')).toHaveText('没有匹配的页面或标的');
  await search.press('Escape');
  await expect(jump).toBeHidden();
  await expect(trigger).toBeFocused();

  await page.keyboard.press('Control+k');
  await expect(search).toHaveValue('');
  const firstPage = jump.getByRole('button', { name: '市场总览' });
  const lastPage = jump.getByRole('button', { name: '系统设置' });
  await search.press('ArrowUp');
  await expect(lastPage).toBeFocused();
  await lastPage.press('Home');
  await expect(firstPage).toBeFocused();
  await firstPage.press('End');
  await expect(lastPage).toBeFocused();
  await lastPage.press('Escape');
  await expect(trigger).toBeFocused();
  await trigger.press('Enter');
  await expect(search).toBeFocused();
  await expect.poll(() => jump.locator('.terminal-jump-results').evaluate((list) => list.scrollTop)).toBe(0);
  await search.fill('holdings');
  await search.press('ArrowDown');
  const destination = jump.getByRole('button', { name: '个人持仓' });
  await expect(destination).toBeFocused();
  await destination.press('Enter');
  await expect(page).toHaveURL(/\/portfolio$/);
  await expect(page.getByRole('heading', { name: '个人持仓' })).toBeFocused();

  await page.setViewportSize({ width: 390, height: 844 });
  const menu = page.getByRole('button', { name: '打开终端导航' });
  const menuDrawer = page.getByRole('dialog', { name: '终端导航' });
  await menu.click();
  await expect(menuDrawer.getByRole('link', { name: '个人持仓' })).toBeFocused();
  await page.keyboard.press('Escape');
  await expect(menuDrawer).toBeHidden();
  await expect(menu).toBeFocused();
  await menu.press('Enter');
  await menuDrawer.getByRole('link', { name: '宏观经济' }).click();
  await expect(page).toHaveURL(/\/macro$/);
  await expect(menuDrawer).toBeHidden();
  await expect(page.getByRole('heading', { name: '宏观经济', exact: true })).toBeFocused();

  await page.setViewportSize({ width: 1000, height: 844 });
  await menu.click();
  await expect(menuDrawer).toBeVisible();
  await page.setViewportSize(desktopViewport);
  await expect(menuDrawer).toBeHidden();
  await expect(page.getByRole('navigation', { name: '终端导航' })).toBeVisible();
});

test('submits a dropdown filter by keyboard and clears a draft on an unfiltered URL', async ({ page }) => {
  await page.goto('/intelligence');
  const nature = page.getByRole('combobox', { name: '信息性质' });
  await nature.click();
  await page.keyboard.press('ArrowDown');
  await page.keyboard.press('Enter');
  await expect(nature).toHaveValue('official');
  await expect(nature).toBeFocused();
  await page.getByRole('button', { name: '应用筛选', exact: true }).click();
  await expect(page).toHaveURL(/nature=official/);

  const clear = page.getByRole('link', { name: '清除筛选', exact: true }).first();
  await clear.click();
  await expect(page).toHaveURL(/\/intelligence$/);
  const search = page.getByRole('searchbox', { name: '搜索事件' });
  await search.fill('QQQ');
  await clear.click();
  await expect(search).toHaveValue('');
});

test.describe('mobile archive filters', () => {
  test.use({ viewport: { width: 390, height: 844 }, isMobile: true, hasTouch: true });

  test('keeps date and search filters editable and clears them in one tap', async ({ page }) => {
    await page.goto('/intelligence?limit=2');
    const search = page.getByRole('searchbox', { name: '搜索事件' });
    const start = page.getByLabel('开始日期', { exact: true });
    const end = page.getByLabel('结束日期', { exact: true });
    const apply = page.getByRole('button', { name: '应用筛选', exact: true });
    const clear = page.getByRole('link', { name: '清除筛选', exact: true }).first();

    await search.fill('QQQ');
    await page.getByRole('button', { name: '清除事件关键词' }).tap();
    await expect(search).toHaveValue('');
    await expect(search).toBeFocused();
    await search.fill('MU');

    await page.getByRole('button', { name: '近 7 天' }).tap();
    await expect(start).toHaveValue(/^\d{4}-\d{2}-\d{2}$/);
    await expect(end).toHaveValue(/^\d{4}-\d{2}-\d{2}$/);
    await start.fill('2026-11-30');
    await end.fill('2026-11-29');
    await expect(end).toHaveAttribute('aria-invalid', 'true');
    await expect(page.getByText('结束日期须在开始日期当天或之后。')).toBeVisible();
    await apply.tap();
    await expect(page).toHaveURL(/\/intelligence\?limit=2$/);

    await end.fill('2026-11-30');
    await apply.tap();
    await expect(page).toHaveURL(/\blimit=2&q=MU&start=2026-11-30&end=2026-11-30(?:&|$)/);
    await clear.tap();
    await expect(page).toHaveURL(/\/intelligence\?limit=2$/);
    await expect(search).toHaveValue('');
    await expect(start).toHaveValue('');
    await expect(end).toHaveValue('');

    await search.fill('未提交的关键词');
    await start.fill('2026-11-30');
    await clear.tap();
    await expect(search).toHaveValue('');
    await expect(start).toHaveValue('');
  });
});

test('keeps the history filters when following the report return link after switching matrix tabs', async ({ page }) => {
  const source = '/history?instrument=XNAS%3AQQQ&limit=1';
  await page.goto(source);
  const main = page.getByRole('main');
  await main.getByRole('heading', { level: 3 }).getByRole('link').click();
  await main.getByRole('group', { name: '资产类别筛选' }).getByRole('button', { name: /^加密/ }).click();
  const back = main.getByRole('link', { name: '返回研究历史' });
  await expect(back).toHaveAttribute('href', source);
  await back.click();
  await expect(page).toHaveURL(source);
  await expect(main.getByRole('combobox', { name: '标的', exact: true })).toHaveValue('XNAS:QQQ');
  await expect(page).toHaveTitle('研究历史 · richman');
});
