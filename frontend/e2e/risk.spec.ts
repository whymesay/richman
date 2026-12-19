import { expect, test } from '@playwright/test';

test('reviews archived risk, handles currency groups and masks the full page on mobile', async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 844 });
  await page.route('**/api/v1/research/portfolio/risk?*', (route) => route.fulfill({ json: {
    asOf: '2026-12-02T18:00:00Z', flowSince: '2026-11-02T18:00:00Z', revision: 3, sessions: 60,
    groups: [{
      path: [{ sessionDate: '2026-11-10', changePct: null, weakDay: false, drawdownPct: 0 },
        { sessionDate: '2026-11-11', changePct: 3, weakDay: false, drawdownPct: 0 },
        { sessionDate: '2026-11-12', changePct: -4, weakDay: true, drawdownPct: -4 }],
      peakDate: '2026-11-10', troughDate: '2026-11-12', weakDayMeanPct: -4, recoveryDate: null,
      assetClass: 'equity', currency: 'USD', demo: true, issue: null, marketValue: 1324.5,
      volatilityPct: 12, maxDrawdownPct: -6, worstDay: '2026-11-12', worstReturnPct: -4,
      start: '2026-09-02', end: '2026-11-30', members: [{ instrumentId: 'XNAS:MU', priceDate: '2026-11-30',
        source: 'demo', dailyReturnsPct: [3, -4], stale: false, weightPct: 100, contributionPct: 100, volatilityPct: 12, cmf20: -0.12 }],
      cpiReactions: [{ referenceMonth: '2026-10', releasedAt: '2026-11-12T13:30:00Z', sourceUrl: null,
        baseDate: '2026-11-11', dayZero: '2026-11-12', returnD0Pct: -4, returnD5Pct: null,
        largestMover: 'XNAS:MU', contributionPp: -4 }] }],
    missing: ['XNAS:AMD'], leveraged: [],
    flows: [{ currency: 'USD', instrumentId: 'XNAS:MU', trades: 1, bought: 100, sold: 0, fees: 2, netInvested: 102 },
      { currency: 'USDT', instrumentId: 'CRYPTO:BTC-USDT', trades: 1, bought: 0, sold: 100, fees: 1, netInvested: -99 }],
  } }));
  await page.goto('/risk');
  const main = page.getByRole('main');
  await expect(main).toContainText('估值不完整');
  await expect(main).toContainText('1,324.50');
  await expect(main).toContainText('USD · 净投入 102.00');
  await expect(main).toContainText('USDT · 净收回 99.00');
  await expect(main.getByRole('table', { name: /CPI 窗口/ })).toContainText('−4.00%');
  await expect(main).toContainText('截至期末尚未收复');
  const slider = main.getByRole('slider', { name: '逐日查看回撤' });
  await expect(slider).toHaveAttribute('aria-valuetext', /2026-11-12/);
  await slider.press('Home');
  await expect(slider).toHaveAttribute('aria-valuetext', /2026-11-10/);
  const requests: string[] = [];
  page.on('request', req => { if (req.url().includes('/api/')) requests.push(req.url()); });
  await main.getByText('回撤与事件窗口归因 · 仅本机').click();
  await main.getByLabel('归因窗口').selectOption({ label: 'CPI 2026-11-12 当日' });
  const attributed = main.getByRole('table', { name: '区间涨跌贡献' });
  await expect(attributed).toContainText('−4.00 个百分点');
  await main.getByLabel('基准收盘').selectOption('0');
  await expect(main.getByLabel('归因窗口')).toHaveValue('');
  await expect(attributed).toContainText('−1.12 个百分点');
  await main.getByLabel('截止收盘').selectOption('1');
  await expect(attributed).toContainText('+3.00 个百分点');
  await main.getByText('转为现金的历史回看 · 仅本机').click();
  const replay = main.getByRole('slider', { name: '该持仓转为现金的比例' });
  await replay.press('End');
  await expect(main).toContainText('现金权重 100.00%');
  await expect(main).toContainText('模拟日收益相同');
  await expect(main.getByRole('table', { name: '转为现金前后的风险对比' })).toContainText('+4.00 个百分点');
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true);
  expect(requests).toEqual([]);
  await main.getByText('自定义压力测试 · 仅本机').click();
  await main.getByLabel('全组涨跌 %').fill('-10');
  await expect(main).toContainText('估算损益 -132.45 USD');
  await main.getByLabel('MU 单独涨跌 %').fill('20');
  await expect(main).toContainText('估算损益 264.90 USD');
  await main.getByLabel('MU 单独涨跌 %').fill('150');
  await expect(main).toContainText('请填写全组涨跌');
  await expect(main).not.toContainText('264.90 USD');
  await main.getByRole('button', { name: '重置假设' }).click();
  await expect(main.getByLabel('MU 单独涨跌 %')).toHaveValue('');
  await page.route('**/api/v1/research/earnings?*', route => route.fulfill({ json: {
    status: 'demo', checkedAt: '2026-12-02T18:00:00Z', rows: [
      { instrumentId: 'XNAS:MU', date: '2026-12-14', source: 'demo', confirmed: true },
    ],
  } }));
  const calendar = main.getByText('持仓财报日程 · 仅查本机归档');
  await calendar.click();
  await expect(main).toContainText('最集中日 2026-12-14（100.00%）');
  await main.getByLabel('财报窗口').selectOption('7');
  await expect(page).toHaveURL(/earningsDays=7/);
  await expect(main).toContainText('窗口内无记录');
  await expect(main).toContainText('合计权重 —');
  await expect(main.getByRole('link', { name: '查看同期财报日历' })).toHaveAttribute('href',
    '/earnings?start=2026-12-02&end=2026-12-08');
  expect(requests.map(url => new URL(url).pathname + new URL(url).search)).toEqual([
    '/api/v1/research/earnings?start=2026-12-02&end=2026-12-31',
  ]);
  await main.getByLabel('买卖记录').selectOption('90');
  await expect(page).toHaveURL(/days=90/);
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true);
  await main.getByRole('button', { name: '隐藏风险与资金金额' }).click();
  await expect(main).not.toContainText('1,324.50');
  await expect(calendar).toHaveCount(0);
  await expect(main.getByRole('table')).toHaveCount(0);
  await main.getByRole('button', { name: '显示风险与资金金额' }).click();
  await main.getByText('转为现金的历史回看 · 仅本机').click();
  await expect(replay).toHaveValue('0');
  await main.getByRole('link', { name: '市场量价' }).click();
  await expect(main.getByRole('columnheader', { name: /CMF 20/ })).toHaveAttribute('aria-sort', 'descending');
});

test('checks descriptive rate sensitivity locally without sending holdings to the research desk', async ({ page }) => {
  const calls: string[] = [];
  page.on('request', request => {
    if (request.url().includes('/research/claude/')) calls.push(request.url());
  });
  await page.route('**/api/v1/research/portfolio/risk?*', route => route.fulfill({ json: {
    asOf: '2026-12-02T18:00:00Z', flowSince: '2026-11-02T18:00:00Z', revision: 3, sessions: 20,
    publicSources: [
      { source: 'treasury', state: 'ok', observations: 121, through: '2026-11-21', fetchedAt: '2026-11-22T12:00:00Z' },
      { source: 'tips', state: 'unavailable', observations: 91, through: '2026-11-21', fetchedAt: '2026-11-22T12:00:00Z' },
      { source: 'fomc', state: 'ok', observations: 16, through: '2026-11-15', fetchedAt: '2026-11-26T12:00:00Z' },
    ],
    groups: [{
      path: Array.from({ length: 21 }, (_, i) => ({ sessionDate: new Date(Date.UTC(2026, 10, 1 + i)).toISOString().slice(0, 10),
        changePct: i ? .02 : null, weakDay: i === 1, drawdownPct: 0 })),
      peakDate: null, troughDate: null, weakDayMeanPct: .02, recoveryDate: null,
      assetClass: 'equity', currency: 'USD', demo: false, issue: null, marketValue: 1234,
      volatilityPct: 12, maxDrawdownPct: 0, worstDay: '2026-11-12', worstReturnPct: .02,
      start: '2026-11-01', end: '2026-11-21', members: [{ instrumentId: 'XNAS:MU', priceDate: '2026-11-21',
        source: 'market', stale: false, weightPct: 100, contributionPct: 100, volatilityPct: 12, cmf20: -.12 }],
      fomcReactions: [{ baseDate: '2026-11-19', dayZero: '2026-11-20', dayFive: null,
        decision: { dateOfStatement: '2026-11-20', lowerBp: 375, upperBp: 400, changeBp: -25 },
        afterD0Pct: null, twoYearD0Bp: -6, twoYearD5Bp: null,
        returnD0Pct: .02, returnD5Pct: null, tenYearD0Bp: 3, tenYearD5Bp: null, largestMover: 'XNAS:MU',
        contributionPp: .02, sourceUrl: 'https://www.federalreserve.gov/monetarypolicy/fomccalendars.htm' }],
      rateFactors: { paired: 20, start: '2026-11-01', end: '2026-11-21', issue: null,
        factorCorrelation: -.12, rSquared: .033,
        real: { per10Bp: -.2, omitOneMin: null, omitOneMax: null },
        compensation: { per10Bp: .05, omitOneMin: null, omitOneMax: null } },
      cpiReactions: [], rateExposure: { paired: 20, start: '2026-11-01', end: '2026-11-21',
        correlation: -.3, slopePpPer10Bp: -.24, largestMoves: [
          { start: '2026-11-02', end: '2026-11-03', moveBp: -12, groupReturnPct: 1.5 },
        ] },
    }], flows: [], missing: [], leveraged: [],
  } }));
  await page.goto('/risk?sessions=20');
  const main = page.getByRole('main');
  await main.getByText('利率与议息数据 · 3 / 3 个来源有记录').click();
  const sources = main.getByRole('table', { name: '本次持仓风险计算的宏观数据' });
  await expect(sources).toContainText('同步失败 · 沿用归档');
  await expect(sources.getByRole('link', { name: 'TIPS 实际利率' })).toHaveAttribute('href', '/workspace/claude?focus=realRates');
  await expect(main).toContainText('配对 20 / 20');
  await expect(main).toContainText('−0.24 个百分点');
  await main.getByText('利率变动幅度最大的 1 期').click();
  await expect(main.getByRole('table', { name: '美债利率变动与组内同期涨跌' })).toContainText('-12 bp');
  await main.getByText('拆分实际利率与通胀补偿 · 20 期').click();
  const factors = main.getByRole('table', { name: '十年期利率双因素敏感度' });
  await expect(factors).toContainText('−0.20 个百分点');
  await expect(factors).toContainText('样本不足或不稳定');
  await expect(main).toContainText('样本内 R² 3.30%');
  const events = main.getByRole('table', { name: '美股持仓与十年期美债的议息窗口' });
  await expect(events).toContainText('-6 bp / +3 bp');
  await expect(events).toContainText('-25 bp');
  await expect(events).toContainText('3.75%–4.00%');
  await expect(events).toContainText('观测不足');
  for (const width of [390, 320]) {
    await page.setViewportSize({ width, height: 810 });
    await expect.poll(() => page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true);
  }
  await expect(events.getByRole('link')).toHaveAttribute('href', /federalreserve\.gov/);
  await main.getByRole('button', { name: '隐藏风险与资金金额' }).click();
  await expect(events).toHaveCount(0);
  await expect(sources).toHaveCount(0);
  await expect(main).not.toContainText('同期相关系数');
  expect(calls).toEqual([]);
});

test('matches only local public filings on demand and masks all exposure on hide', async ({ page }) => {
  await page.setViewportSize({ width: 320, height: 810 });
  await page.route('**/api/v1/research/portfolio/risk?*', route => route.fulfill({ json: {
    asOf: '2026-12-18T18:00:00Z', flowSince: '2026-11-18T18:00:00Z', revision: 3, sessions: 60,
    groups: [{
      path: [], peakDate: null, troughDate: null, weakDayMeanPct: null, recoveryDate: null,
      assetClass: 'equity', currency: 'USD', demo: false, issue: 'short_history', marketValue: 12345,
      volatilityPct: null, maxDrawdownPct: null, worstDay: null, worstReturnPct: null,
      start: null, end: null, members: ['MU','AAPL','NVDA','MSFT','QQQ'].map((name, i) => ({
        instrumentId: 'XNAS:' + name, priceDate: '2026-12-17', snapshotId: 'local-only-' + i,
        source: 'market', stale: false, weightPct: [10, 20, 30, 15, 25][i], contributionPct: null,
        dailyReturnsPct: null, volatilityPct: null, cmf20: null,
      })),
      fomcReactions: [], rateFactors: null, cpiReactions: [], rateExposure: null,
    }], flows: [], missing: [], leveraged: [],
  } }));
  const requests: [string, string, string | null][] = [];
  const facts = [[80, 16, 10, 10], [100, 30, 20, 10]].flatMap((row, j) => row.map((value, k) => ({
    label: ['营业收入', '营业利润', '经营现金流', '净利润'][k], value,
    source: 'micron_ir', unit: 'USD', basis: '单季 · 未审计',
    date: (2026 - j) + '-09-30', filed: '2026-10-31', start: null, url: 'https://example.org',
  })));
  const amounts = [75e6, 50e6, 15e6, 25e6, 25e6, 1.5, .7];
  const pair = ['2026-09-30', '2026-06-30'].map(date =>
    ['流动资产合计', '流动负债合计', '应收款项', '存货', '营运资金', '流动比率', '剔除应收与存货后覆盖倍数'].map((label, i) =>
      ({ ...facts[0], label, date, value: amounts[i], unit: i < 5 ? 'USD' : '倍' })));
  const balance = pair.flatMap(rows => [{}, rows[2], rows[3], rows[0], rows[1], ...Array(7).fill({})]);
  const projection = pair.flat().map(row => ({ ...row, label: 'MU · ' + row.label }));
  await page.route('**/api/v1/research/claude/**', route => {
    const req = route.request();
    const url = new URL(req.url());
    requests.push([req.method(), url.pathname + url.search, req.postData()]);
    return route.fulfill({ json: {
      demo: false, asOf: '2026-12-18T18:00:01Z', consistent: true, topics: [{
        state: 'available', feedState: 'ok', packet: { subject: 'XNAS:MU', focus: 'balance', facts: balance, demo: false },
      }, {
        state: 'blocked', feedState: 'ok', packet: { subject: '营运资金与流动负债覆盖', focus: 'workingCapital', facts: projection, demo: false },
      }, {
        state: 'reusable', feedState: 'ok', reference: { id: 'frozen' },
        packet: { subject: 'XNAS:MU', focus: 'quality', facts, demo: false },
      }, {
        state: 'available', feedState: 'ok', reference: null,
        packet: { subject: 'XNAS:AAPL', focus: 'quality', facts: facts.map(f => ({ ...f, source: 'apple_ir' })), demo: false },
        rolling: {
          ends: ['2026-09-30', '2026-06-30', '2026-03-31', '2025-12-31'],
          priorEnds: ['2025-09-30', '2025-06-30', '2025-03-31', '2024-12-31'],
          current: { end: '2026-09-30', revenue: 500, net: 100, operating: 200 },
          prior: { end: '2025-09-30', revenue: 400, net: 80, operating: 200 },
          cash: { basis: 'difference',
            current: { operatingCash: 125, purchases: 50, principal: null, freeCash: 75 },
            prior: { operatingCash: 120, purchases: 40, principal: null, freeCash: 80 } },
        },
      }],
    } });
  });
  await page.goto('/risk');
  const main = page.getByRole('main');
  const trigger = main.getByText('持仓财报对照 · 仅在浏览器匹配');
  await expect(trigger).toBeVisible();
  expect(requests).toEqual([]);
  await trigger.click();
  const exposure = main.getByRole('table', { name: 'USD 业绩下降持仓权重' });
  await expect(exposure.getByRole('row').nth(1)).toContainText('营业收入30.00%30.00%');
  const matched = main.getByRole('table', { name: 'USD 持仓单季财报同比' });
  await expect(matched).toContainText('−100.00 个百分点');
  await expect(matched.getByRole('link', { name: '同版研判' })).toHaveAttribute('href', '/workspace/claude/frozen');
  await expect(matched.getByRole('link', { name: 'QQQ' })).toHaveCount(0);
  await main.getByRole('button', { name: '连续四季同比' }).click();
  const four = main.getByRole('table', { name: 'USD 持仓四季财报同比' });
  await expect(four.getByRole('link', { name: 'AAPL' })).toHaveAttribute('href', /#quarters$/);
  await expect(exposure.getByRole('row').nth(4)).toContainText('自由现金流率0.00%—');
  await main.getByRole('checkbox', { name: /纳入苹果相邻公告/ }).check();
  await expect(exposure.getByRole('row').nth(4)).toContainText('自由现金流率20.00%20.00%');
  await expect(four).toContainText('−5.00 个百分点');
  await main.getByText('持仓公司的流动负债覆盖 · 可核对权重 10.00%').click();
  await main.getByRole('slider', { name: /不计入的存货/ }).fill('100');
  await expect(main).toContainText('情景新增低于一倍 0.00%');
  await main.getByRole('slider', { name: /不计入的应收/ }).fill('1');
  await expect(main).toContainText('情景新增低于一倍 10.00%');
  await expect(main).toContainText('未覆盖 90.00%');
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true);
  await main.getByRole('button', { name: '隐藏风险与资金金额' }).click();
  await expect(exposure).toHaveCount(0);
  await expect(matched).toHaveCount(0);
  await expect(four).toHaveCount(0);
  await expect(main.getByRole('table', { name: 'USD 持仓公司流动负债覆盖试算' })).toHaveCount(0);
  expect(requests).toEqual([['GET', '/api/v1/research/claude/board', null]]);
});

test('shortens an incomplete risk window only by choice and preserves the selected trade range', async ({ page }) => {
  await page.setViewportSize({ width: 320, height: 800 });
  const requests: string[] = [];
  let mismatch = false;
  await page.route('**/api/v1/research/portfolio/risk?*', route => {
    const params = new URL(route.request().url()).searchParams;
    const sessions = Number(params.get('sessions'));
    requests.push(route.request().method() + ' ' + params);
    return route.fulfill({ json: {
      asOf: '2026-12-18T18:00:00Z', flowSince: '2026-09-19T18:00:00Z', revision: 5, sessions,
      missing: [], leveraged: [], flows: [], publicSources: [],
      groups: [{
        assetClass: 'equity', currency: 'USD', demo: false, issue: mismatch ? 'dates_mismatch' : 'short_history',
        alignedSessions: mismatch ? 0 : 27, marketValue: null, start: null, end: null, path: null,
        members: ['QQQ', 'MU'].map((symbol, i) => ({
          instrumentId: 'XNAS:' + symbol, priceDate: mismatch && i ? '2026-12-16' : '2026-12-17',
          availableSessions: i ? 27 : sessions, windowStart: i ? '2026-11-09' : '2026-09-23',
          snapshotId: 'local-' + i, source: 'market', stale: mismatch && !!i, weightPct: null,
          volatilityPct: null, contributionPct: null, cmf20: null, dailyReturnsPct: null,
        })), rateFactors: null, rateExposure: null, fomcReactions: [], cpiReactions: [],
      }],
    } });
  });
  await page.goto('/risk?sessions=60&days=90');
  const main = page.getByRole('main');
  await expect(main).toContainText('最短的是 MU');
  await main.getByText('连续收盘价覆盖 · 共同 27 / 60 期').click();
  const table = main.getByRole('table', { name: '回看窗口日线覆盖' });
  await expect(table.getByRole('row', { name: /MU/ })).toContainText('33');
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true);
  expect(requests).toEqual(['GET sessions=60&days=90']);
  mismatch = true;
  await main.getByRole('button', { name: '用共同的 27 期回看' }).click();
  await expect(page).toHaveURL(/sessions=27&days=90/);
  await expect(main).toContainText('最后收盘日不一致');
  await expect(main.getByRole('button', { name: /用共同的/ })).toHaveCount(0);
  expect(requests).toEqual(['GET sessions=60&days=90', 'GET sessions=27&days=90']);
});

test('freezes joint sensitivities at the start of each event and hides them with the portfolio', async ({ page }) => {
  const days = Array.from({ length: 27 }, (_, i) => new Date(Date.UTC(2026, 9, i + 1)).toISOString().slice(0, 10));
  const path = days.map((sessionDate, i) => ({ sessionDate, changePct: i === 0 ? null : i === 21 ? -4 : 0,
    drawdownPct: i < 21 ? 0 : -4, weakDay: i === 21 }));
  const checkpoints = days.map((sessionDate, i) => ({
    sessionDate, nominalPct: i < 21 ? 4.05 : 4, realPct: i < 21 ? 2 : 2.04,
    paired: i, issue: i < 20 ? 'short_history' : null, fit: i < 20 ? null : {
      start: days[0], through: sessionDate, interceptPp: .1, realPer10Bp: i === 20 ? 1.1 : -1.2,
      compensationPer10Bp: -.2, rSquared: .33, realRangeBp: [-4, 4], compensationRangeBp: [-5, 5],
    },
  }));
  const calls: string[] = [];
  page.on('request', req => { if (req.method() !== 'GET' || req.url().includes('/research/claude/')) calls.push(req.url()); });
  await page.route('**/api/v1/research/portfolio/risk?*', route => route.fulfill({ json: {
    asOf: '2026-11-02T18:00:00Z', flowSince: '2026-10-02T18:00:00Z', revision: 1, sessions: 26,
    groups: [{ assetClass: 'equity', currency: 'USD', demo: false, marketValue: 1200, path, issue: null,
      peakDate: days[20], troughDate: days[21], worstDay: days[21], worstReturnPct: -4, maxDrawdownPct: -4,
      start: days[0], end: days[26], weakDayMeanPct: -4, recoveryDate: null, volatilityPct: 12,
      members: [{ instrumentId: 'XNAS:MU', priceDate: days[26], source: 'fixture', snapshotId: 'test-window',
        dailyReturnsPct: path.slice(1).map(r => r.changePct), stale: false, weightPct: 100, contributionPct: 100,
        volatilityPct: 12, cmf20: -.12 }],
      rateCheckpoints: checkpoints, rateFactors: null, rateExposure: null, cpiReactions: [],
      fomcReactions: [{ baseDate: days[20], dayZero: days[21], dayFive: days[26], returnD0Pct: -4,
        returnD5Pct: -4, afterD0Pct: 0, twoYearD0Bp: null, twoYearD5Bp: null, tenYearD0Bp: -5, tenYearD5Bp: -5,
        largestMover: 'XNAS:MU', contributionPp: -4, sourceUrl: null }],
    }], flows: [], missing: [], leveraged: [],
  } }));
  await page.setViewportSize({ width: 320, height: 844 });
  await page.goto('/risk');
  const main = page.getByRole('main');
  await main.getByText('回撤与事件窗口归因 · 仅本机').click();
  const window = main.getByRole('combobox', { name: /归因窗口/ });
  const table = main.getByRole('table', { name: '按区间前的利率敏感度拆分组内涨跌' });
  await window.selectOption({ label: 'FOMC 2026-10-22 至 D5' });
  await expect(table).toContainText('+1.10 个百分点');
  await expect(table).toContainText('+0.44 个百分点');
  await expect(main).toContainText('有 1 期的利率或补偿变动超出估计样本范围');
  await expect(main.getByRole('link', { name: '打开公开议息分解' })).toHaveAttribute('href', '/workspace/claude?focus=policyPath');
  await window.selectOption({ label: '整个窗口' });
  await expect(table).toHaveCount(0);
  await expect(main).toContainText('不足 20 个可配对收益区间');
  await window.selectOption({ label: 'FOMC 2026-10-22 随后五日' });
  await expect(table).toContainText('−1.20 个百分点');
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true);
  await main.getByRole('button', { name: '隐藏风险与资金金额' }).click();
  await expect(table).toHaveCount(0);
  expect(calls).toEqual([]);
});
