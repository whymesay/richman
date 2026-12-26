import { readFile } from 'node:fs/promises';
import { expect, test } from '@playwright/test';
import type { Page } from '@playwright/test';

const path = '/stocks/research/validation?tab=breadth';

async function fits(page: Page) {
  await page.evaluate(() => document.fonts.ready);
  expect(await page.locator('html,.oos,.br,.oos-card,.oos-controls,.oos-list,.br-proof,.oos-returns,.br-timeline,.br-account')
    .evaluateAll(nodes => nodes.filter(n => n.clientWidth && n.scrollWidth - n.clientWidth > 1)
      .map(n => [n.className, n.scrollWidth - n.clientWidth]))).toEqual([]);
}

test('按日保持多空次数，成本切换与双基准曲线一致', async ({ page }) => {
  const requests: string[] = [];
  page.on('request', r => { if (r.method() === 'POST' || r.url().includes('/assets/shorts-')) requests.push(r.url()); });
  await page.goto('/stocks?view=judgment');
  await page.getByRole('link', { name: /等覆盖检验/ }).click();
  await expect(page).toHaveURL(path);
  await expect(page.getByRole('table', { name: '全部窗口命中率' })).toContainText('50.98%');
  const profits = page.getByRole('table', { name: '累计净回报与最大回撤' });
  await expect(profits).toContainText('-13.46%');
  await expect(profits).toContainText('+70.08%');
  await expect(profits).toContainText('+18.05%');
  await page.getByRole('button', { name: '双倍成本' }).click();
  await expect(profits).toContainText('-29.81%');
  await page.getByRole('button', { name: '零成本' }).click();
  await expect(profits).toContainText('+6.63%');
  await page.reload();
  await expect(page.getByRole('button', { name: '零成本' })).toHaveAttribute('aria-pressed', 'true');
  const range = page.getByRole('slider', { name: '查看组合到期日' });
  await range.press('Home');
  await expect(range).toHaveAttribute('aria-valuetext', '2021-04-05');
  await range.press('End');
  await expect(range).toHaveAttribute('aria-valuetext', '2026-12-24');
  await page.getByText('查看逐项通过条件与样本缺口').click();
  await expect(page.getByText('所有差值都要求配对区间下界', { exact: false })).toBeVisible();
  await fits(page);
  expect(requests.filter(s => /judgment|sync|prices|shorts-/.test(s))).toEqual([]);
});

test('错因复盘可切换模型、追溯事后公告、按换股及损益导出', async ({ page }) => {
  await page.goto(path + '&panel=failures');
  await expect(page.getByRole('table', { name: '看空分组表现' })).toBeVisible();
  await page.getByLabel('错因样本').selectOption('large');
  await expect(page.getByText('749 次', { exact: true })).toBeVisible();
  await page.getByLabel('错因模型').selectOption('trial');
  await page.getByLabel('错因样本').selectOption('small');
  await expect(page.getByText('701 次', { exact: true })).toBeVisible();
  await page.getByRole('button', { name: 'FWRD', exact: true }).click();
  await expect(page.getByRole('link', { name: 'FWRD 的 SEC 原文' })).toHaveAttribute('href', /^https:\/\/www\.sec\.gov\/Archives/);
  await page.getByRole('link', { name: '回看判断依据' }).click();
  await expect(page.getByRole('status').filter({ hasText: '结果筛选后 1 笔' })).toBeVisible();
  await page.getByRole('button', { name: /FWRD 2024-05-08 判断依据/ }).click();
  await expect(page.getByText('入场影响')).toBeVisible();
  await expect(page.locator('.br-proof')).toContainText('-40.17%');
  await page.getByRole('button', { name: '清空筛选' }).click();
  await page.getByLabel('小盘股判断', { exact: true }).selectOption('added');
  await expect(page.getByRole('status').filter({ hasText: '515 / 1,023' })).toBeVisible();
  await page.getByLabel('小盘股后续结果').selectOption('costly');
  await expect(page).toHaveURL(/which=added.*result=costly/);
  const [download] = await Promise.all([page.waitForEvent('download'), page.getByRole('button', { name: /导出 .* 条 CSV/ }).click()]);
  const csv = (await readFile(await download.path(), 'utf8')).trim().split(/\r?\n/);
  expect(csv[0]).toContain('次日开盘跳空');
  expect(csv.length).toBeGreaterThan(1);
  await expect(page.getByRole('status').filter({ hasText: '结果筛选后 ' + (csv.length-1) + ' 笔' })).toBeVisible();
  await fits(page);
});

test('新一期不混入已结算表现，窄屏可展开个股证据并切换因子', async ({ page }) => {
  await page.setViewportSize({ width: 375, height: 812 });
  await page.goto(path + '&panel=forward&side=candidate&page=5000');
  await expect(page.getByText(/24 家 · 候选看空 24/)).toBeVisible();
  await expect(page.getByText(/2027-01-26/)).toBeVisible();
  await expect(page.getByRole('table', { name: '待验证明细' })).not.toContainText('空头净回报');
  await page.getByRole('button', { name: /判断依据/ }).first().click();
  await expect(page.locator('.br-proof')).toContainText('FINRA');
  await fits(page);
  await page.getByRole('link', { name: '因子检验' }).click();
  await expect(page.getByRole('table', { name: '单因子排序能力' })).toContainText('回补天数');
  await expect(page.getByRole('table', { name: '去掉因子组的增量检验' })).toContainText('+26 次');
  await fits(page);
  await page.getByRole('link', { name: '看空错因', exact: true }).click();
  await expect(page.locator('.br-account')).toBeVisible();
  await fits(page);
  await page.getByRole('link', { name: '检验结果', exact: true }).click();
  await expect(page.getByText('盈亏变化来自哪一侧')).toBeVisible();
  await fits(page);
  await page.getByRole('link', { name: '逐笔复盘', exact: true }).click();
  await page.getByLabel('查找小盘股').fill('NO SUCH NAME');
  await expect(page.getByText(/没有符合筛选条件/)).toBeVisible();
  await page.getByRole('button', { name: '清空筛选' }).click();
  await page.getByRole('button', { name: /判断依据/ }).first().click();
  await fits(page);
});

test('IWM 补充复核保持原定口径，标准和压力成本、单股原始持仓、权重都能追溯', async ({ page }) => {
  await page.setViewportSize({ width: 1440, height: 920 });
  await page.goto(path);
  await page.getByRole('link', { name: 'IWM 补充复核', exact: true }).click();
  await expect(page).toHaveURL(path + '&panel=replication');
  await expect(page.getByRole('table', { name: 'IWM 样本全部命中率' })).toContainText('年度模型');
  await expect(page.locator('.oos-stamp')).toContainText('1,301');
  await page.getByText(/缺口能否逆转结论/).click();
  await expect(page.getByRole('table', { name: '整期恢复后的理论上界' })).toContainText('+44.85%');
  await expect(page.getByText(/全 87 期复利上限/)).toContainText('+1.53%');
  const table = page.getByRole('table', { name: 'IWM 净收益与基准' });
  const original = await table.innerText();
  await expect(table).toContainText('IWM 连续持有');
  await page.getByRole('button', { name: '双倍成本' }).click();
  await expect(page).toHaveURL(/cost=stress/);
  expect(await table.innerText()).not.toEqual(original);
  await page.getByRole('button', { name: '标准成本' }).click();
  expect(await table.innerText()).toEqual(original);
  const chart = page.getByRole('slider', { name: '查看组合到期日' });
  await chart.press('End');
  await expect(chart).toHaveAttribute('aria-valuetext', /2026-12-04/);
  await expect(page.getByRole('table', { name: 'IWM 新因子检验' })).toContainText('回补天数变化');
  await page.getByText(/核对 13 个输入/).click();
  await expect(page.getByRole('table', { name: '年度模型权重' })).toContainText('2025-12-05');
  const [quotas] = await Promise.all([page.waitForEvent('download'), page.getByRole('button', { name: /导出 174 组/ }).click()]);
  expect((await readFile(await quotas.path(), 'utf8')).trim().split(/\r?\n/).length).toEqual(175);
  await fits(page);

  await page.setViewportSize({ width: 375, height: 812 });
  await fits(page);
  await page.getByRole('link', { name: /核对三种看空判断/ }).click();
  await expect(page).toHaveURL(/view=cases/);
  await page.getByLabel('IWM 实际结果').selectOption('spike');
  await page.getByLabel('IWM 看空规则').selectOption('fixed');
  await page.getByRole('button', { name: /持仓与因子/ }).first().click();
  await expect(page.locator('.br-proof')).toContainText('回补天数');
  await expect(page.locator('.br-proof').getByRole('link', { name: /基金披露/ })).toHaveAttribute('href', /sec.gov\/Archives/);
  await expect(page.locator('.br-proof')).toContainText('事后最高价');
  await fits(page);
  await page.getByLabel('查找 IWM 样本').fill('NO SUCH NAME');
  await expect(page.getByText('没有符合筛选条件的记录。公司覆盖清单包含未能验证的原因。')).toBeVisible();
  await page.getByRole('button', { name: '清空筛选' }).click();
  await expect(page).toHaveURL(path + '&panel=replication&view=cases');
  await page.getByRole('link', { name: /返回 IWM 复核结果/ }).click();
  await page.getByRole('link', { name: /另看 .* 家待验证判断/ }).click();
  await expect(page.getByRole('table', { name: 'IWM 前瞻判断' })).not.toContainText('净收益');
  await page.getByLabel('前瞻方向').selectOption('bearish');
  await expect(page).toHaveURL(/side=bearish/);
  await page.reload();
  await expect(page.getByLabel('前瞻方向')).toHaveValue('bearish');
  await expect(page.getByRole('status').filter({ hasText: '未到期' })).toBeVisible();
  await fits(page);
});

test('63 日风险只读展示，按原规则追溯两批完整日期，区分大赚、大亏和方向', async ({ page }) => {
  await page.goto('/stocks?view=judgment');
  const table = page.getByRole('table', { name: '综合判断与历史验证' });
  await expect(table).toContainText('特有波动');
  await table.getByRole('link', { name: 'ALAB · 综合看空' }).click();
  await expect(page.getByText(/63 日特有波动 .*%/)).toBeVisible();
  await page.getByRole('link', { name: '核对历史盈亏分布' }).click();
  await expect(page).toHaveURL(path + '&panel=risk');
  const primary = page.getByRole('table', { name: '小盘主检验波动风险' });
  await expect(primary).toContainText('60.55%');
  const [results] = await Promise.all([page.waitForEvent('download'), page.getByRole('button', { name: '导出两批结果' }).click()]);
  expect((await readFile(await results.path(), 'utf8')).trim().split(/\r?\n/)).toHaveLength(9);
  await fits(page);
  await primary.getByRole('link', { name: /做空净亏/ }).click();
  await expect(page.getByRole('status').filter({ hasText: '结果筛选后 225 笔' })).toBeVisible();
  await page.getByRole('button', { name: /判断依据/ }).first().click();
  await expect(page.locator('.br-proof')).toContainText('当时 63 日特有波动');
  await page.setViewportSize({ width: 360, height: 800 });
  await page.getByRole('link', { name: '了解风险读数' }).click();
  const extra = page.getByRole('table', { name: 'IWM 补充复核波动风险' });
  await expect(extra).toContainText('62.34%');
  await fits(page);
  await extra.getByRole('link', { name: /做空净赚/ }).click();
  await expect(page.getByRole('status').filter({ hasText: '结果筛选后 163 笔' })).toBeVisible();
  await fits(page);
  await page.getByRole('link', { name: '波动风险', exact: true }).click();
  await page.getByRole('link', { name: '查看这批股票的前瞻读数' }).first().click();
  await expect(page.getByRole('table', { name: '待验证明细' })).toContainText('特有波动');
  await fits(page);
});

test('前瞻研究清单同窗合并，方向、估值和财报可复核，筛选和导出同步', async ({ page }) => {
  await page.goto('/stocks?view=judgment');
  await page.getByRole('link', { name: /前瞻研究清单/ }).click();
  await expect(page).toHaveURL(path + '&panel=watch&bias=bearish');
  const table = page.getByRole('table', { name: '两批前瞻研究清单' });
  await expect(table).toBeVisible();
  await expect(page.getByText('筛选后 38 家', { exact: false })).toBeVisible();
  const [file] = await Promise.all([page.waitForEvent('download'),
    page.getByRole('button', { name: '导出 38 家 CSV' }).click()]);
  const csv = (await readFile(await file.path(), 'utf8')).trim().split('\r\n');
  expect(csv).toHaveLength(39);
  expect(csv.slice(1).every(row => row.includes(',待验证,看空,'))).toBe(true);
  await page.getByRole('link', { name: '9 家共同看空' }).click();
  await expect(page.getByText('筛选后 9 家', { exact: false })).toBeVisible();
  await page.getByRole('button', { name: 'ASTE 研究依据' }).click();
  await expect(page.getByRole('table', { name: 'ASTE 滚动经营对照' })).toContainText('营业利润率');
  const slider = page.getByRole('slider', { name: '查看历史收盘日' });
  await slider.press('Home');
  await expect(slider).toHaveAttribute('aria-valuetext', '2026-10-15');
  await slider.press('End');
  await expect(slider).toHaveAttribute('aria-valuetext', '2026-12-24');
  await expect(page.getByRole('link', { name: /公司申报/ })).toHaveAttribute('href', /^https:\/\/www\.sec\.gov\/Archives\/edgar\/data\//);
  await fits(page);
  await page.setViewportSize({ width: 375, height: 812 });
  await fits(page);
  await expect(page.locator('.br-current-detail .oos-plot > span').first()).toHaveCSS('white-space', 'nowrap');
  expect(await page.locator('.br-current-detail .oos-scroll').evaluate(n => n.scrollWidth - n.clientWidth)).toBeLessThan(2);
  await page.getByRole('button', { name: '清空筛选' }).click();
  await page.getByLabel('清单对照').selectOption('unusual');
  await expect(page.getByText('筛选后 3 家', { exact: false })).toBeVisible();
  await page.getByRole('button', { name: 'ATEX 研究依据' }).click();
  await expect(table).toContainText('营业利润的绝对值超过营收');
  await fits(page);
  await page.getByRole('button', { name: '清空筛选' }).click();
  await page.getByLabel('搜索前瞻研究清单').fill('mama');
  await page.reload();
  await expect(page.getByLabel('搜索前瞻研究清单')).toHaveValue('mama');
  await page.getByRole('button', { name: 'MAMA 研究依据' }).click();
  await expect(page.getByRole('link', { name: /持仓申报/ })).toHaveAttribute('href', /0002071691-26-029078-index.htm$/);
  await page.getByRole('link', { name: /查看 MAMA 的封存分数/ }).click();
  await expect(page.getByText('当前 1 家 · 未到期')).toBeVisible();
  await expect(page).toHaveURL(/exact=1&q=MAMA/);
});

test('共同看空的成本对照能追到相同的两条历史样本，IWM 排除整期缺口', async ({ page }) => {
  for (const [sample, link, count, mean] of [
    ['小盘主检验', '固定候选看多', 88, '-2.69%'],
    ['IWM 持仓子集', '两者都看空', 308, '-0.40%'],
  ] as const) {
    await page.goto(path + '&panel=watch');
    await page.getByText('两套规则都看空时，历史上扣费后能赚钱吗？').click();
    const table = page.getByRole('table', { name: sample + '看空一致性对照' });
    await expect(table).toContainText(mean);
    await page.setViewportSize({ width: 375, height: 812 });
    await fits(page);
    await table.getByRole('link', { name: link + ' ↗' }).click();
    await expect(page.getByRole('status').filter({ hasText: '结果筛选后 ' + count + ' 笔' })).toBeVisible();
    await expect(page).toHaveURL(/scope=complete/);
    await fits(page);
  }
});
