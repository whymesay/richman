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
