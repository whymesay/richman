import { expect, test } from '@playwright/test';

test('uses the last completed Chicago date offered by the API', async ({ page }) => {
  await page.route('**/api/v1/research/macro', route => route.fulfill({
    json: { latestVintageDate: '2026-12-11', macro: [], statuses: [], calendar: [] },
  }));
  await page.goto('/macro');
  const date = page.getByLabel('截至日期');
  await expect(date).toHaveAttribute('max', '2026-12-11');
  await expect(page.getByText(/最晚可查 2026-12-11/)).toBeVisible();
  await date.fill('2026-12-12');
  expect(await date.evaluate((input: HTMLInputElement) => input.validity.rangeOverflow)).toBe(true);
});

test('labels the ends of a year differently, follows actual dates and keeps narrow axes legible', async ({ page }) => {
  const days = ['2025-12-10', '2025-12-11', '2026-01-19', '2026-02-20', '2026-05-01', '2026-06-11',
    '2026-06-12', '2026-07-22', '2026-10-01', '2026-12-10'];
  const observations = days.map((date, index) => ({ date, value: 4 + index / 10, vintageDate: '2026-12-11' }));
  await page.route('**/api/v1/research/macro', route => route.fulfill({ json: {
    latestVintageDate: '2026-12-11', statuses: [], calendar: [],
    macro: [{ id: 'DGS10', title: '10Y', url: 'https://fred.stlouisfed.org/series/DGS10', unit: 'Percent', observations }],
  } }));
  await page.goto('/macro');
  const plot = page.getByRole('region', { name: '宏观走势' }).getByRole('slider');
  const dates = plot.locator('.trend-date:visible');
  await expect(dates.first()).toHaveText('2025/12');
  await expect(dates.last()).toHaveText('2026/12');
  await plot.press('Home');
  await expect(plot).toHaveAttribute('aria-valuetext', /2025-12-10，4.00 %/);
  await plot.press('ArrowRight');
  await expect(plot).toHaveAttribute('aria-valuetext', /2025-12-11，4.10 %/);
  const bounds = (await plot.boundingBox())!;
  await plot.hover({ position: { x: Math.round(bounds.width * .5), y: 20 } });
  await expect(plot).toHaveAttribute('aria-valuetext', /2026-06-11/);
  for (const width of [1440, 1100, 800, 580, 390, 320]) {
    await page.setViewportSize({ width, height: 820 });
    await expect.poll(() => dates.evaluateAll(nodes =>
      nodes.length >= 2 && nodes.every((node, index) => !index ||
        node.getBoundingClientRect().left >= nodes[index - 1].getBoundingClientRect().right + 3)
    )).toBe(true);
    expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true);
  }
});
