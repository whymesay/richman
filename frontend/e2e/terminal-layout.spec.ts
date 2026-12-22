import { expect, test } from '@playwright/test';

const sections = {
  '个人空间': ['/?view=market&period=weekly', '/?view=wealth&period=weekly', '/?view=portfolio&period=weekly',
    '/autopilot', '/watchlist', '/wealth', '/cashflow', '/portfolio', '/risk', '/daily'],
  '市场行情': ['/stocks', '/stocks/XNAS%3AAAPL', '/crypto', '/crypto/CRYPTO%3ABTC-USD', '/macro', '/prediction-markets'],
  '研究中心': ['/companies', '/workspace', '/workspace/radar', '/intelligence', '/intelligence/news', '/screener', '/radar'],
  '研究工具': ['/earnings', '/thesis', '/lab', '/alerts', '/agents', '/history', '/workspace/history', '/workspace/claude/board'],
  '系统与数据': ['/sources', '/quality', '/settings', '/settings?section=features', '/settings?section=news'],
};

for (const [section, paths] of Object.entries(sections)) {
  test(section + '的主页面在手机、平板和桌面可用', async ({ page }) => {
    const errors: string[] = [];
    page.on('pageerror', error => errors.push(error.message));
    for (const path of paths) {
      await test.step(path, async () => {
        await page.goto(path);
        const main = page.getByRole('main');
        await expect(main.locator('h1').first()).toBeVisible();
        await expect(main).not.toContainText(/页面发生错误|加载失败，请|页面暂时不可用|找不到此页面/);
        const duplicateIds = await main.locator('[id]').evaluateAll(elements => {
          const ids = elements.map(el => el.id).filter(Boolean);
          return ids.filter((id, i) => ids.indexOf(id) !== i);
        });
        expect.soft(duplicateIds, path).toEqual([]);
        for (const width of [320, 390, 820, 1050, 1440]) {
          await page.setViewportSize({ width, height: 845 });
          const bounds = await page.evaluate(async () => {
            await document.fonts.ready;
            await new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)));
            const overlaps = [...document.querySelectorAll('.ui-select-trigger > select')].filter(el => {
              const rect = el.getBoundingClientRect();
              if (!rect.width) return false;
              return [4, 24, 60].some(gap => document.elementsFromPoint(rect.x + rect.width / 2, rect.bottom + gap).includes(el));
            }).map(el => el.getAttribute('aria-label'));
            const compressed = [...document.querySelectorAll<HTMLSelectElement>('main select:not([multiple], [size])')]
              .filter(el => !el.closest('.ui-select-trigger') && el.getClientRects().length)
              .filter(el => el.offsetHeight > 64 || el.offsetWidth < 54)
              .map(el => [el.getAttribute('aria-label') || el.selectedOptions[0]?.textContent, el.offsetWidth, el.offsetHeight]);
            return { page: document.documentElement.scrollWidth, viewport: innerWidth, overlaps, compressed };
          });
          expect.soft(bounds.overlaps, path + ' ' + width).toEqual([]);
          expect.soft(bounds.compressed, path + ' ' + width).toEqual([]);
          expect.soft(bounds.page, path + ' ' + width).toBeLessThanOrEqual(bounds.viewport);
          if ([320, 1440].includes(width)) {
            const buttons = main.getByRole('button', { name: '', exact: true });
            const links = main.getByRole('link', { name: '', exact: true });
            const textboxes = main.getByRole('textbox', { name: '', exact: true });
            const blank = await buttons.or(links).or(textboxes).evaluateAll(elements => elements.map(el => el.outerHTML.slice(0, 140)));
            expect.soft(blank, path + ' ' + width).toEqual([]);
          }
        }
      });
    }
    expect(errors).toEqual([]);
  });
}

test('即使有三条长预警，工作台问题框与提醒表单仍在首屏', async ({ page }) => {
  await page.route('**/api/v1/research/radar/inbox', route => route.fulfill({ json: {
    enabled: true, paused: false, unread: 3, latest: [1, 2, 3].map(id => ({
      id: String(id).repeat(32), state: 'ready', title: '预警示例 ' + id, updatedAt: '2026-12-01T11:00:00Z',
      priority: true, brief: { direction: 'mixed', symbols: ['MU'], evidence: '这是已经核对过的历史信号。'.repeat(20),
        condition: '需要新的报告确认。', invalidation: '数据已变更。' },
    })),
  } }));
  const requests: string[] = [];
  page.on('request', request => { if (request.method() !== 'GET') requests.push(request.url()); });
  for (const [width, height] of [[320, 680], [360, 780], [1269, 714]]) {
    await page.setViewportSize({ width, height });
    for (const path of ['/workspace', '/alerts']) {
      await page.goto(path);
      const alerts = page.getByRole('region', { name: '重点预警摘要' });
      await expect(alerts.getByText('预警示例 1', { exact: false })).toBeVisible();
      const control = path === '/workspace' ? page.getByRole('textbox', { name: '研究问题' }) : page.getByLabel('提醒标的');
      const origin = await control.evaluate(el => el.getBoundingClientRect().bottom);
      expect(origin, path + ' at ' + width).toBeLessThan(height - 60);
      const title = await page.getByRole('main').getByRole('heading', { level: 1 }).boundingBox();
      expect(title!.y).toBeLessThan(140);
      expect((await alerts.boundingBox())!.y).toBeGreaterThan(origin);
    }
  }
  expect(requests).toEqual([]);
});

test('跨资产模板切回常规问题示例时，不会保留自主分析的提交方式', async ({ page }) => {
  await page.goto('/workspace');
  await page.getByRole('button', { name: '跨资产共振' }).click();
  await expect(page.getByRole('button', { name: '开始自主分析' })).toBeEnabled();
  await page.getByRole('button', { name: '价格回测' }).click();
  await expect(page.getByRole('button', { name: '规则研究' })).toHaveAttribute('aria-pressed', 'true');
  await expect(page.getByRole('button', { name: '开始研究' })).toBeEnabled();
  await expect(page.getByRole('textbox', { name: '研究问题' })).toHaveValue(/QQQ/);
});

test('市场时钟在窄屏仍可用，跨日、提前收盘的倒计时按交易日历更新', async ({ page }) => {
  await page.clock.install({ time: new Date('2026-12-24T16:30:00Z') });
  const session = {
    dataMode: 'demo', phase: 'intraday', extended: null, isOpen: true, asOf: '2026-12-24T16:30:00Z',
    nextChangeAt: '2026-12-24T18:00:00Z', opensAt: '2026-12-24T14:30:00Z', closesAt: '2026-12-24T18:00:00Z',
    lastClose: '2026-12-23T21:00:00Z', previousSessionClose: '2026-12-23T21:00:00Z',
    nextOpen: '2026-12-28T14:30:00Z',
  };
  await page.route('**/api/v1/research/session', route => route.fulfill({ json: session }));
  await page.goto('/stocks');
  const clock = page.getByLabel('查看市场时钟');
  const panel = page.locator('.session-popover');
  await expect(clock).toContainText('美股交易中');
  for (const width of [1280, 961, 900, 820, 780, 721, 720, 468, 390, 354, 320]) {
    await page.setViewportSize({ width, height: 750 });
    await clock.click();
    await expect(panel).toBeVisible();
    await expect(panel).toContainText('距常规收盘1 小时 30 分钟');
    await expect(panel).toContainText('本次收盘2026-12-24 18:00 UTC');
    await expect(panel).toContainText('当前为本地样例');
    const bounds = await panel.evaluate(el => {
      const { left, right, bottom } = el.getBoundingClientRect();
      return { left, right, bottom, overflow: document.documentElement.scrollWidth - innerWidth };
    });
    expect(bounds.left, String(width)).toBeGreaterThanOrEqual(0);
    expect(bounds.right, String(width)).toBeLessThanOrEqual(width);
    expect(bounds.bottom, String(width)).toBeLessThanOrEqual(750);
    expect(bounds.overflow, String(width)).toBeLessThanOrEqual(0);
    await clock.press('Escape');
    await expect(panel).toBeHidden();
    await expect(clock).toBeFocused();
  }
  await page.clock.fastForward(61_000);
  await clock.click();
  await expect(panel).toContainText('距常规收盘1 小时 29 分钟');
  await page.getByRole('heading', { name: '美股行情', exact: true }).focus();
  await expect(panel).toBeHidden();
});
