import { expect, test } from '@playwright/test';

test('keeps a single focus outline on search and select fields', async ({ page }) => {
  await page.goto('/screener');
  const search = page.getByRole('searchbox', { name: '搜索标的' });
  const asset = page.getByRole('combobox', { name: '资产类别' });
  await search.click();
  for (const field of [search, asset]) {
    await expect(field).toBeFocused();
    await expect(field).toHaveCSS('outline-style', 'solid');
    await expect(field).toHaveCSS('box-shadow', 'none');
    expect(await field.evaluate(element => {
      const style = getComputedStyle(element);
      return parseFloat(style.outlineWidth) + parseFloat(style.outlineOffset);
    })).toBe(0);
    await field.press('Tab');
  }
});

test('opens the same keyboard picker on form fields and dashboard titles', async ({ page }) => {
  await page.goto('/screener');
  const asset = page.getByRole('combobox', { name: '资产类别' });
  await asset.press('Space');
  await expect(asset.getByRole('option', { name: '美股' })).toBeVisible();
  await page.keyboard.press('ArrowDown');
  await page.keyboard.press('Enter');
  await expect(asset).toHaveValue('equity');
  await expect(page).toHaveURL(/asset=equity/);

  await page.goto('/?view=market');
  const view = page.getByRole('combobox', { name: '切换首页视图' });
  await view.click();
  await expect(view.getByRole('option', { name: '财务总览' })).toBeVisible();
  await page.keyboard.press('ArrowDown');
  await page.keyboard.press('Escape');
  await expect(view).toHaveValue('market');
  await expect(view).toBeFocused();
});

test.describe('touch controls', () => {
  test.use({ hasTouch: true, reducedMotion: 'reduce', viewport: { width: 375, height: 800 } });

  test('leaves the native picker available and preserves validation on refocus', async ({ page }) => {
    await page.goto('/alerts');
    const instrument = page.getByRole('combobox', { name: '提醒标的' });
    await expect(instrument).toBeVisible();
    await expect(instrument).not.toHaveCSS('appearance', 'base-select');
    await instrument.selectOption('XNAS:AAPL');
    const threshold = page.getByRole('spinbutton', { name: /阈值/ });
    await threshold.pressSequentially('-1');
    await threshold.press('Tab');
    expect(await threshold.evaluate(element => element.matches(':user-invalid'))).toBe(true);
    const errorColor = await threshold.evaluate(element => getComputedStyle(element).borderTopColor);
    await threshold.focus();
    await expect(threshold).toHaveCSS('outline-color', errorColor);
  });
});
