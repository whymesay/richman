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

test('从首页定位本期的一条信号，按标的和类型组合筛选并保留报告证据与对比范围', async ({ page }) => {
  const archive = report('archive:12', 'close', 'QQQ 波动');
  const day = {
    category: 'equity', value: 100, unit: 'USD', move: 1, moveUnit: 'percent', asOf: null, date: '2026-12-01',
    source: 'demo', status: 'fresh', currentStatus: null, liquidity: null, quality: null, evidenceId: 'price-1',
  } as const;
  archive.marks = [{ ...day, id: 'XNAS:QQQ', name: 'QQQ' }, { ...day, id: 'ARCX:SPY', name: 'SPY' }];
  archive.signals.push(
    { ...archive.signals[0], id: 'price:2', title: 'SPY 波动', instruments: ['ARCX:SPY'] },
    { ...archive.signals[0], id: 'pair', title: '两只 ETF 方向分化', instruments: ['ARCX:SPY', 'XNAS:QQQ'], kind: 'relative' },
    { ...archive.signals[0], id: 'orphan', title: '缺少观测记录', instruments: ['OTHER:UNKNOWN'], kind: 'event' },
  );
  await page.route('**/api/v1/research/overview*', route => route.fulfill({ json: archive }));
  await page.route('**/api/v1/research/status*', route => route.fulfill({ json: { reportId: archive.id, markStatuses: {} } }));
  let reads = 0;
  await page.route('**/api/v1/research/history/archive%3A12', route => {
    reads++;
    return route.fulfill({ json: archive });
  });
  await page.goto('/?view=market&period=close');
  const main = page.getByRole('main');
  await main.getByRole('button', { name: '展开收盘复盘' }).click();
  await main.getByRole('region', { name: '收盘复盘' }).getByRole('link', { name: 'SPY 波动' }).click();
  const archiveURL = '/radar?reportId=archive%3A12';
  await expect(page).toHaveURL(archiveURL + '&signal=price%3A2');
  await expect(main.getByRole('heading', { name: 'SPY 波动' })).toBeVisible();
  await expect(main.getByRole('heading', { name: 'QQQ 波动' })).toHaveCount(0);
  await expect(main.getByRole('link', { name: /SPY 行情/ })).toHaveAttribute('href', '/stocks/ARCX%3ASPY');
  await expect(main.getByRole('link', { name: /证据 1/ })).toHaveAttribute('href', '/history/evidence/price-1?reportId=archive%3A12');
  await main.getByLabel('关联标的').selectOption('XNAS:QQQ');
  await expect(page).toHaveURL(archiveURL + '&instrument=XNAS%3AQQQ');
  await expect(main.getByText('2 / 4 条信号')).toBeVisible();
  await main.getByLabel('信号类型').selectOption('relative');
  await expect(main.getByRole('link', { name: /对比本期走势/ })).toHaveAttribute('href',
    '/screener/compare?compare=ARCX%3ASPY%2CXNAS%3AQQQ&reportId=archive%3A12');
  await expect(main.getByText('1 / 4 条信号')).toBeVisible();
  await main.getByRole('button', { name: '查看全部信号' }).click();
  await expect(page).toHaveURL(archiveURL);
  await expect(main.getByText('4 / 4 条信号')).toBeVisible();
  await expect(main.getByRole('link', { name: /UNKNOWN/ })).toHaveCount(0);
  expect(reads).toBe(1);
  await page.goBack();
  await expect(main.getByLabel('关联标的')).toHaveValue('XNAS:QQQ');
  await expect(main.getByLabel('信号类型')).toHaveValue('relative');
  await page.goto(archiveURL + '&signal=gone');
  await expect(main.getByText('本期没有这条信号')).toBeVisible();
  await expect(main.getByText('SPY 波动')).toHaveCount(0);
  await main.getByRole('button', { name: '查看全部信号' }).click();
  await expect(page).toHaveURL(archiveURL);
});
