import { expect, test } from '@playwright/test';
import type { Report } from '../src/research/contract';

function report(id: string, period: Report['period'], title: string): Report {
  return {
    id, period, createdAt: '2026-12-01T21:30:00Z', previousId: null, taskId: null, method: 'rules',
    model: null, modelDiagnostic: null, statusLabel: '样例', dailyStatusLabel: null, freshnessCheckedAt: null,
    focus: [], marks: [], changes: [], sources: [], events: [], relationships: [], analogues: [], theses: [],
    calendar: [], limitations: [], reading: { headline: title, summary: [], risks: [], nextChecks: [] },
    evidence: [{
      id: 'price-1', kind: 'price', title: 'QQQ 收盘价', source: 'demo', instruments: ['XNAS:QQQ'],
      value: 100, unit: 'USD', eventDate: '2026-12-01', publishedAt: null, observedAt: null, url: null,
      detail: null, nature: null, filing: null, calculation: null, polymarket: null, material: null,
    }],
    signals: [{ id: 'signal-1', title, kind: 'price', detail: '单日波动', instruments: ['XNAS:QQQ'], evidenceIds: ['price-1'] }],
  };
}

test('keeps radar signals and citations tied to the selected report until switching to latest', async ({ page }) => {
  const archive = report('archive:1', 'close', '盘后波动');
  let latest = report('weekly', 'weekly', '周报波动');
  let statusChecks = 0;
  await page.clock.install();
  await page.route('**/api/v1/research/overview*', (route) => route.fulfill({
    json: new URL(route.request().url()).searchParams.get('period') === 'close' ? archive : latest,
  }));
  await page.route('**/api/v1/research/history/archive%3A1', (route) => route.fulfill({ json: archive }));
  await page.route('**/api/v1/research/status', (route) => {
    statusChecks++;
    return route.fulfill({ json: { reportId: latest.id, markStatuses: {}, freshnessCheckedAt: latest.createdAt } });
  });

  await page.goto('/?period=close');
  const main = page.getByRole('main');
  const all = main.getByRole('link', { name: /^全部 1 条/ });
  const radarPath = '/radar?reportId=archive%3A1';
  await expect(all).toHaveAttribute('href', radarPath);
  await all.click();
  await expect(main.getByRole('heading', { name: '归档信号' })).toBeVisible();
  await expect(main.getByRole('heading', { name: '盘后波动' })).toBeVisible();
  await expect(main.getByRole('link', { name: /证据 1/ })).toHaveAttribute('href', '/history/evidence/price-1?reportId=archive%3A1');
  await page.clock.fastForward(6_000);

  const kind = main.getByRole('combobox', { name: '信号类型' });
  await kind.selectOption('volume');
  await expect(page).toHaveURL(`${radarPath}&kind=volume`);
  await main.getByRole('button', { name: '查看全部信号' }).click();
  await expect(page).toHaveURL(radarPath);
  await expect(main.getByRole('heading', { name: '盘后波动' })).toBeVisible();
  expect(statusChecks).toBe(0);
  await main.getByRole('link', { name: '查看原报告' }).click();
  await expect(page).toHaveURL('/history/archive%3A1');
  await expect(all).toHaveAttribute('href', radarPath);
  await main.getByRole('link', { name: /^机会雷达/ }).click();
  await expect(page).toHaveURL(radarPath);

  await main.getByRole('link', { name: '查看最新信号' }).click();
  await expect(main.getByRole('heading', { name: '周报波动' })).toBeVisible();
  latest = report('next', 'premarket', '盘前波动');
  await page.clock.fastForward(6_000);
  await expect(main.getByRole('heading', { name: '盘前波动' })).toBeVisible();
  await expect(main.getByRole('link', { name: '查看原报告' })).toHaveAttribute('href', '/history/next');
});

test('does not substitute the latest signals for a missing report', async ({ page }) => {
  await page.goto('/radar?reportId=missing');
  await expect(page.getByRole('heading', { name: '找不到研究记录' })).toBeVisible();
});
