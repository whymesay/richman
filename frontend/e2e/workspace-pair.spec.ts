import { expect, test } from '@playwright/test';
import { correlationPath } from '../src/research/researchActions';

test('prefills an editable pair and only archives the submitted research question', async ({ page }) => {
  const submissions: string[] = [];
  page.on('request', (request) => {
    if (request.method() === 'POST' && request.url().endsWith('/api/v1/research/workspace')) {
      submissions.push(request.postDataJSON().question);
    }
  });
  await page.goto(correlationPath('XNAS:QQQ', 'CRYPTO:BTC-USD'));
  const main = page.getByRole('main');
  const question = main.getByRole('textbox', { name: '研究问题' });
  await expect(question).toHaveValue('QQQ 和 BTC/USD 最近 30 天的日收益相关性如何？');
  await expect(main.getByText(/按提交时可用的日线计算/)).toBeVisible();
  expect(submissions).toEqual([]);

  const edited = 'QQQ 和 BTC/USD 最近 15 天的日收益相关性如何？';
  await question.fill(edited);
  await question.press('Control+Enter');
  await expect(page).toHaveURL(/\/workspace\/[a-f0-9]+$/);
  await expect(main.getByText('XNAS:QQQ、CRYPTO:BTC-USD', { exact: true })).toBeVisible();
  await expect(main.getByText('15 个自然日', { exact: true })).toBeVisible();
  await expect(main.getByRole('link', { name: /证据.*日收益相关性/ }).first()).toBeVisible();
  await page.reload();
  await expect(main.getByText(edited, { exact: true })).toBeVisible();
  await expect(question).toHaveValue('');
  expect(submissions).toEqual([edited]);
});

test('keeps the quote currency distinct and ignores incomplete or duplicate selections', async ({ page }) => {
  const question = page.getByRole('textbox', { name: '研究问题' });
  await page.goto(correlationPath('CRYPTO:ETH-USDT', 'CRYPTO:ETH-USD'));
  await expect(question).toHaveValue('ETH/USDT 和 ETH/USD 最近 30 天的日收益相关性如何？');
  await page.getByRole('button', { name: '开始研究' }).click();
  await expect(page.getByText('CRYPTO:ETH-USD、CRYPTO:ETH-USDT', { exact: true })).toBeVisible();
  await page.goto(correlationPath('XNAS:QQQ', 'XNAS:QQQ'));
  await expect(question).toHaveValue('');
  await page.goto('/workspace?left=XNAS%3AQQQ');
  await expect(question).toHaveValue('');
});

test('inserts and updates a cutoff without losing the question or a fiscal period', async ({ page }) => {
  await page.goto('/workspace');
  const question = page.getByRole('textbox', { name: '研究问题' });
  const add = page.getByRole('button', { name: '加入研究问题' });
  const update = page.getByRole('button', { name: '更新问题日期' });
  await question.fill('MU 的收入是多少？');
  await page.getByLabel('信息截止日').fill('2025-12-31');
  await add.click();
  await expect(question).toHaveValue('截至 2025-12-31，MU 的收入是多少？');
  await expect(question).toBeFocused();
  await page.getByLabel('信息截止日').fill('2025-11-30');
  await update.click();
  await expect(question).toHaveValue('截至 2025-11-30，MU 的收入是多少？');
  await page.setViewportSize({ width: 360, height: 760 });
  await page.getByRole('button', { name: '会计期间' }).click();
  await page.getByLabel('会计期初').fill('2025-01-01');
  await page.getByLabel('会计期末').fill('2024-12-31');
  await expect(add).toBeDisabled();
  await expect(page.getByText('会计期初不能晚于期末。')).toBeVisible();
  await page.getByLabel('会计期末').fill('2025-09-30');
  await add.click();
  await expect(question).toHaveValue('会计期间 2025-01-01 至 2025-09-30，截至 2025-11-30，MU 的收入是多少？');
  await page.getByRole('button', { name: '会计期末' }).click();
  await update.click();
  await expect(question).toHaveValue('会计期末 2025-09-30，截至 2025-11-30，MU 的收入是多少？');
  await expect.poll(() => page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true);
  await question.fill('长'.repeat(232));
  await expect(add).toBeDisabled();
  await expect(page.getByText(/请先缩短问题/)).toBeVisible();
});
