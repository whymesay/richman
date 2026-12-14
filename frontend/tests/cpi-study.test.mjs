// Run with node --test frontend/tests/cpi-study.test.mjs. No browser or upstream service required.
import assert from 'node:assert/strict';
import { after, test } from 'node:test';
import { fileURLToPath } from 'node:url';
import { createElement } from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { MemoryRouter } from 'react-router';
import { createServer } from 'vite';

const server = await createServer({
  root: fileURLToPath(new URL('../', import.meta.url)),
  server: { middlewareMode: true, hmr: false, watch: null, ws: false },
  optimizeDeps: { noDiscovery: true },
});
after(() => server.close());
const { CpiStudyResult } = await server.ssrLoadModule('/src/research/CpiStudyResult.tsx');
const { cpiRequest } = await server.ssrLoadModule('/src/research/CpiStudyFields.tsx');

function summary(horizon, nReady, wins, nPending, nMissingQuote) {
  return {
    horizon, nReady, nPending, nMissingQuote, wins, winRate: nReady ? wins / nReady : null,
    nMissingActual: 0, nMissingExpectation: 3, winRateLow: null, winRateHigh: null,
    walkForward: { minHistory: 10, nEvaluated: 0, meanAbsoluteErrorRatio: null },
    medianSoxxReturnRatio: nReady ? 0.01 : null, medianQqqReturnRatio: nReady ? 0.02 : null,
    medianExcessReturnRatio: nReady ? -0.01 : null,
  };
}

function sample(referenceMonth, baseDate, targets, index) {
  const day = targets[0];
  const windows = [0, 1, 5].map((horizon) => ({
    horizon, baseDate, targetDate: targets[horizon],
    status: index === 2 && horizon !== 0 ? 'pending' : horizon === 5 ? 'missing_quote' : 'ready',
    quoteEvidence: [], reason: null,
  }));
  return {
    referenceMonth, releasedAt: day + 'T12:30:00Z', url: 'https://www.bls.gov/', sessionDates: [],
    actual: {
      id: 'initial-' + referenceMonth, source: 'bls:cpi', sourceUrl: 'https://www.bls.gov/', quality: 'initial',
      valuePp: 0.4, knownAt: day + 'T12:30:00Z', capturedAt: '2026-12-12T00:00:00Z', timePrecision: 'instant', rawHash: 'hash',
    }, expectation: null, revisions: [], vintage: null, missingReason: 'missing_expectation',
    surprisePp: null, surpriseClass: null, windows, calendarNotes: [],
    returns: windows.filter(({ status }) => status === 'ready').map(({ horizon }) => ({
      horizon, soxxReturnRatio: index + horizon < 2 ? 0.03 : 0.01, qqqReturnRatio: 0.02,
      excessReturnRatio: index + horizon < 2 ? 0.01 : -0.01,
    })),
  };
}
const study = {
  startMonth: '2025-06', endMonth: '2025-08', asOf: '2025-09-11T21:29:59Z',
  mode: 'strict_archive', metric: 'headline_mom', expectationKind: 'consensus', provider: 'manual_verified',
  expectedSamples: 3, samples: [
    sample('2025-06', '2025-07-14', { 0: '2025-07-15', 1: '2025-07-16', 5: '2025-07-22' }, 0),
    sample('2025-07', '2025-08-11', { 0: '2025-08-12', 1: '2025-08-13', 5: '2025-08-19' }, 1),
    sample('2025-08', '2025-09-10', { 0: '2025-09-11', 1: '2025-09-12', 5: '2025-09-18' }, 2),
  ],
  summaries: [summary(0, 3, 2, 0, 0), summary(1, 2, 1, 1, 0), summary(5, 0, 0, 1, 2)],
  groupSummaries: [], coverage: { nActual: 3, nExpectation: 0, nEligible: 0, missingMonths: [], exclusions: { missing_expectation: 3 } },
  pendingReleases: [], excludedReleases: [], sources: [], missingQuoteMonths: ['2025-06', '2025-07'],
};
function render(result) {
  return renderToStaticMarkup(createElement(MemoryRouter, null, createElement(CpiStudyResult, { study: result })));
}

test('each maturity has its own denominator, missing and pending counts, and window dates', () => {
  const html = render(study);
  assert.match(html, /D0<.*?2\/3（66.67%）/);
  assert.match(html, /D1<.*?1\/2（50.00%）/);
  assert.match(html, /D5<\/th><td[^>]*>0<\/td><td[^>]*>1<\/td><td[^>]*>2<\/td>.*?无样本/);
  assert.doesNotMatch(html, /0\/0|NaN|Infinity|1\/3（33.33%）/);
  assert.match(html, /待成熟/);
  assert.match(html, /缺行情/);
  assert.match(html, /<td>2025-09-10<\/td><td>2025-09-11<\/td>/);
  assert.match(html, /21:29:59 UTC/);
  assert.match(html, /不代表公告后可执行的交易收益/);
});

test('revision dates and sources appear alongside the immutable initial print', () => {
  const result = structuredClone(study);
  result.asOf = '2026-12-12T00:00:00Z';
  result.samples[2].revisions = [{
    id: 'revision', source: 'bls:cpi', sourceUrl: 'https://www.bls.gov/news.release/archives/cpi_02132026.htm',
    quality: 'revised', knownAt: '2026-02-13T13:30:00Z', capturedAt: result.asOf, timePrecision: 'instant', valuePp: 0.3,
  }];
  const html = render(result);
  assert.match(html, /官方初值 · \+0.4%/);
  assert.match(html, /修订值 · \+0.3%/);
  assert.match(html, /cpi_02132026.htm.*?2026-02-13/);
});

test('unverified exploratory evidence stays labeled and cannot display a strict rate', () => {
  const result = structuredClone(study);
  result.mode = 'exploratory';
  result.samples[0].expectation = {
    id: 'archive', source: 'test', sourceUrl: 'javascript:alert(1)', quality: 'historical_unverified',
    valuePp: -0.1, knownAt: null, capturedAt: '2026-12-12T00:00:00Z', timePrecision: 'unknown', rawHash: 'hash',
  };
  const html = render(result);
  assert.match(html, /历史预期未验证/);
  assert.match(html, /2026-12-12 <span class="market-time-clock">00:00:00 UTC/);
  assert.doesNotMatch(html, /javascript:|66.67%/);
});

test('a typed UTC cutoff is never interpreted as local browser time', () => {
  const form = new FormData();
  form.set('asOf', '2026-12-10T13:29:59');
  assert.equal(cpiRequest(form).asOf, '2026-12-10T13:29:59Z');
  form.set('asOf', '');
  assert.equal(cpiRequest(form).asOf, null);
});

test('source management reports persisted gaps and navigates directly to CPI replay', async () => {
  const { createStaticHandler, createStaticRouter, StaticRouterProvider } = await import('react-router');
  const { SourcesPage } = await server.ssrLoadModule('/src/research/ResearchPages.tsx');
  const settings = {
    configured: [], credentials: [], statuses: [], instruments: [], automatic: true, cpiProviders: ['scotiabank', 'smbc'],
    cpiStudySources: [{
      source: 'bls:cpi', status: 'stale', fetchedAt: '2026-12-09T14:00:00Z', through: '2026-11-10T13:30:00Z',
      coverageStart: '2023-11', coverageEnd: '2026-10', lastAttemptAt: '2026-12-10T14:00:00Z',
      missingSessions: null, pendingDue: 1, nextAttemptAt: '2026-12-10T14:15:00Z', errorCode: 'upstream_unavailable',
    }],
  };
  const { query, dataRoutes } = createStaticHandler([{ path: '/sources', Component: SourcesPage, loader: () => settings }]);
  const context = await query(new Request('http://localhost/sources'));
  const router = createStaticRouter(dataRoutes, context);
  const html = renderToStaticMarkup(createElement(StaticRouterProvider, { router, context, hydrate: false }));
  assert.match(html, /2026-12-09 <span class="market-time-clock">14:00 UTC/);
  assert.match(html, /2026-12-10 <span class="market-time-clock">14:00 UTC/);
  assert.match(html, /当前服务未提供数据源顺序/);
  assert.match(html, /到期未核实 1 期/);
  assert.match(html, /upstream_unavailable/);
  assert.match(html, /scotiabank、smbc/);
  assert.match(html, /同步 CPI 公告/);
  assert.match(html, /href="\/lab\?replay=cpi"/);
});

test('classification, capture cutoffs and release exclusions are explained in Chinese', () => {
  const result = structuredClone(study);
  result.mode = 'as_operated';
  result.coverage.exclusions = { not_captured_at_release: 1, late_expectation: 1, conflicting_expectations: 1 };
  result.samples[0].missingReason = 'unverified_expectation';
  result.samples[1].missingReason = 'non_comparable_two_month_change';
  result.samples[2].missingReason = 'missing_actual';
  result.samples[1].actual.missingReason = 'bls_not_reported';
  result.samples[2].vintage = { ...result.samples[2].actual, id: 'vintage', missingReason: 'missing_vintage_level' };
  result.excludedReleases = ['unknown_release_time', 'not_published', 'cancelled'].map((reason, i) => ({
    referenceMonth: '2025-0' + (i + 1), url: 'https://www.bls.gov/', reason,
  }));
  const html = render(result);
  for (const phrase of ['初值减去预期', '四舍五入到一位小数', '以公告时刻为决策点', '公告后采集的初值不参与预期差计算',
    '本机在公告时尚未采集初值', '公告时或公告后才可用', '同一时刻有不同预期', '无法验证预期在公告前已公开',
    '两个月累计变化', '缺少初值', 'BLS 未报告此项', '该历史版本缺少计算所需的指数', '无法确认公告时刻', '该月未发布公告', '发布计划已取消']) {
    assert.ok(html.includes(phrase), phrase);
  }
  result.expectationKind = 'nowcast';
  const model = render(result);
  assert.match(model, /绝对差小于 0.05 个百分点/);
  assert.doesNotMatch(model, /四舍五入到一位小数/);
});

test('full evidence identifiers remain available in expandable cells', () => {
  const result = structuredClone(study);
  const hash = 'f'.repeat(64);
  result.samples[0].actual.rawHash = hash;
  result.samples[0].windows[0].quoteEvidence = ['kibot:SOXX:adjusted:' + hash];
  const html = render(result);
  assert.ok(html.includes('<code>' + hash + '</code>'));
  assert.ok(html.includes('<code>kibot:SOXX:adjusted:' + hash + '</code>'));
});

test('walk-forward comparisons show percentage points, null errors and independent groups only in strict reconstruction', () => {
  const result = structuredClone(study);
  result.summaries[0].walkForward = { nEvaluated: 12, minHistory: 10, meanAbsoluteErrorRatio: 0.0123 };
  const row = summary(0, 11, 4, 0, 0);
  row.walkForward = { nEvaluated: 1, minHistory: 10, meanAbsoluteErrorRatio: 0 };
  result.groupSummaries = [{ surpriseClass: 'cool', summaries: [row] }];
  const html = render(result);
  assert.match(html, /公告美东日期之前.*?至少需要 10 期/);
  assert.match(html, /全部公告 · D0<\/th><td>12<\/td><td>1.23 个百分点/);
  assert.match(html, /全部公告 · D1<\/th><td>0<\/td><td>—/);
  assert.match(html, /低于预期 · D0<\/th><td>1<\/td><td>0.00 个百分点/);
  for (const mode of ['as_operated', 'exploratory']) {
    assert.doesNotMatch(render({ ...result, mode }), /逐期对照历史收益差/);
  }
});

test('archived daily plans identify confounding risk, link to the precise report and never imply publication', () => {
  const result = structuredClone(study);
  assert.match(render(result), /暂无同日发布计划的归档备注，仍可能有其他事件影响市场/);
  result.samples[2].calendarNotes = [{
    title: '就业数据发布计划', source: 'official', url: 'https://example.org/calendar',
    reportId: 'a/b', archivedAt: '2025-09-10T22:30:00Z', scheduledAt: '2025-09-11T13:30:00Z',
  }, {
    title: '同日公告', source: 'calendar', url: 'javascript:alert(1)',
    reportId: 'a/b', archivedAt: '2025-09-10T22:30:00Z', scheduledAt: null,
  }];
  const html = render(result);
  assert.match(html, /同日其他发布计划（涉及 1 期 CPI）/);
  assert.match(html, /无法确认计划是否实际发布/);
  assert.match(html, /href="https:\/\/example.org\/calendar"/);
  assert.match(html, /href="\/history\/a%2Fb"/);
  assert.match(html, /2025-09-10 <span class="market-time-clock">22:30:00 UTC/);
  assert.match(html, /2025-09-11 <span class="market-time-clock">13:30 UTC/);
  assert.match(html, /计划时刻未列明/);
  assert.doesNotMatch(html, /javascript:/);
});
