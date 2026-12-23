import { readFile } from 'node:fs/promises';
import { expect, test } from '@playwright/test';
import type { AgentTaskResult } from '../src/research/contract';

const path = '**/api/v1/research/agent/tasks';
const id = '1234testagent';
const question = '研究队列中的原始问题';
const resource = path + '/' + id;
const url = '/workspace?agentTask=' + id;
const stamp = '2026-12-02T22:00:00Z';

function task(status: AgentTaskResult['status'], key = id) {
  return {
    status, question, id: key, createdAt: stamp, priority: 50, nextRetryAt: null,
    rounds: 0, toolCalls: 0, attempts: 1, model: '测试模型', template: null,
    steps: [], limitations: [], reading: null, evidence: [],
  };
}

function completed() {
  return {
    ...task('completed'), rounds: 2, toolCalls: 1,
    reading: { headline: '完成了本次研究', summary: [{ text: '本次快照中记录了价格。', evidenceIds: ['price:1'] }],
      risks: [], nextChecks: [] },
    evidence: [{ id: 'price:1', kind: 'price', source: 'demo', title: '测试日线', detail: '保存时的原始数据',
      eventDate: '2026-12-02', observedAt: stamp, value: 235, unit: 'USD', url: null, instruments: ['XNAS:MU'] }],
    steps: [{ round: 1, status: 'ok', tool: 'quote', evidenceIds: ['price:1'], durationMs: 120 }],
  };
}

test('工作台按所选优先级提交自主分析，缺少任务编号时保留输入供核对', async ({ page }) => {
  const submissions: unknown[] = [];
  await page.route(path, route => {
    if (route.request().method() !== 'POST') return route.fallback();
    submissions.push(route.request().postDataJSON());
    return route.fulfill({ status: 202, json: submissions.length === 1 ? { status: 'queued' } : task('queued') });
  });
  await page.route(resource, route => route.fulfill({ json: completed() }));
  await page.goto('/workspace');
  await page.getByRole('button', { name: '自主分析', exact: true }).click();
  const input = page.getByRole('textbox', { name: '研究问题' });
  await input.fill(question);
  await page.getByRole('combobox', { name: '任务优先级' }).selectOption('80');
  const send = page.getByRole('button', { name: '开始自主分析' });
  await send.click();
  await expect(page.getByText('未能确认任务是否已创建。请先查看自主分析队列，避免重复提交。')).toBeVisible();
  await expect(page).toHaveURL('/workspace');
  await expect(input).toHaveValue(question);
  expect(submissions).toEqual([{ question, priority: 80 }]);
  await page.getByRole('button', { name: '跨资产共振', exact: true }).click();
  const prompt = await input.inputValue();
  await send.click();
  await expect(page).toHaveURL(url);
  await expect(page.getByRole('heading', { name: '完成了本次研究' })).toBeVisible();
  expect(submissions).toEqual([{ question, priority: 80 }, { question: prompt, priority: 80, template: 'cross_asset' }]);
});

test('工作台接收服务端具名事件，任务完成后可核对本次问答的证据', async ({ page }) => {
  const reads: string[] = [];
  await page.route(resource, route => {
    reads.push(route.request().url());
    return route.fulfill({ json: task('queued') });
  });
  await page.route(resource + '/events', route => route.fulfill({
    contentType: 'text/event-stream',
    body: [task('running'), completed()].map(item => `event: ${item.status}\ndata: ${JSON.stringify(item)}\n\n`).join(''),
  }));
  await page.goto(url);
  await expect(page.getByRole('heading', { name: '完成了本次研究' })).toBeVisible();
  await expect(page.getByRole('button', { name: '取消任务' })).toHaveCount(0);
  await expect(page.getByRole('button', { name: '导出研究记录' })).toHaveCount(0);
  await expect(page.getByText('第 1 轮 · quote')).toBeHidden();
  await page.getByText(/^工具轨迹 ·/).click();
  await expect(page.getByText('第 1 轮 · quote')).toBeVisible();
  const citation = page.getByRole('link', { name: /证据 1 · 测试日线/ }).first();
  await citation.click();
  await expect(page).toHaveURL(url + '#evidence=price%3A1');
  const drawer = page.getByRole('dialog', { name: '引用证据' });
  await expect(drawer).toContainText('保存时的原始数据');
  await expect(drawer).toContainText('235.00 USD');
  await drawer.getByRole('button', { name: '返回问答' }).click();
  await expect(page).toHaveURL(url);
  await expect(drawer).toBeHidden();
  await expect(citation).toBeFocused();
  expect(reads).toHaveLength(1);
});

test('移动端可复算跟踪条件并核对失败重试和反证复核的模型回执', async ({ page }) => {
  await page.setViewportSize({ width: 360, height: 780 });
  const result = completed();
  const price = result.evidence[0];
  const call = { attempt: 1, round: 1, phase: 'analysis', outcome: 'error', startedAt: stamp, httpStatus: 429,
    durationMs: 210, inputTokens: null, outputTokens: null, cacheReadTokens: null, cacheWriteTokens: null,
    estimatedUsd: null, reportedModel: null };
  await page.route(resource, route => route.fulfill({ json: {
    ...result, attempts: 2, origin: { reportId: 'report', asOf: stamp, topic: 'XNAS:MU', instruments: ['XNAS:MU'],
      reason: 'MU · 收盘更新', trigger: 'follow_up', evidenceIds: [price.id], newEvidenceIds: [price.id],
      focusEvidenceIds: [price.id], previousTaskId: 'earlier', previousHeadline: '收盘价走势待确认',
      previousCheck: '下次收盘时核对是否继续走高。' },
    tracking: { verdict: 'challenged', watch: 'price', condition: null },
    evidence: [price, { ...price, id: 'old', eventDate: '2026-12-01', title: '前期收盘', value: 239, detail: '保存在旧任务中的观测' },
      { ...price, id: 'diff', title: '收盘变化量', value: -4, kind: 'calculation' }],
    comparison: { condition: { evidenceId: 'old', direction: 'higher' }, result: 'missed',
      observedId: price.id, deltaId: 'diff' },
    modelCalls: [call, { ...call, httpStatus: null, attempt: 2, round: 3, phase: 'challenge', outcome: 'final',
      requestedModel: 'reviewer/alias', reportedModel: 'fixture/verified', inputTokens: 480, outputTokens: 61, cacheReadTokens: 32, estimatedUsd: 0.004 }],
  } }));
  await page.goto(url);
  const trail = page.getByRole('region', { name: '研究脉络' });
  await expect(trail).toContainText('条件核对 · 未满足');
  await expect(trail).toContainText('下一期高于');
  await expect(trail).toContainText('235.00 USD');
  await expect(trail).toContainText('4.00 USD');
  await trail.getByRole('link', { name: /前期收盘 · 239/ }).click();
  const drawer = page.getByRole('dialog', { name: '引用证据' });
  await expect(drawer).toContainText('保存在旧任务中的观测');
  await drawer.getByRole('button', { name: '返回问答' }).click();
  await page.getByText(/^模型调用 ·/).click();
  const receipts = page.locator('.agent-model-calls');
  await expect(receipts).toContainText('HTTP 429');
  await expect(receipts).toContainText('输入 未报告');
  await expect(receipts).toContainText('尝试 2 · 第 3 轮 · 反证复核');
  await expect(receipts).toContainText('请求模型 reviewer/alias');
  await expect(receipts).toContainText('fixture/verified');
  await expect(receipts).toContainText('输入 480');
  await expect(receipts).toContainText('缓存读取 32');
  await expect(receipts).toContainText('0.004');
  await expect.poll(() => page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(360);
});

test('任务首屏展示已完成的结论，较新的执行中任务不覆盖它，引用定位到这次分析', async ({ page }) => {
  await page.setViewportSize({ width: 360, height: 780 });
  const answer = completed();
  const point = (text: string) => ({ text, evidenceIds: ['price:1'] });
  const reading = { ...answer.reading, headline: '仅凭单日收盘价无法确认趋势',
    risks: [point('仅有一天的记录。')], nextChecks: [point('核对下一次收盘价。')] };
  await page.route(path + '?limit=40&compact=true', route => route.fulfill({ json: {
    metrics: { queued: 0, running: 1, failed: 0, cancelled: 0, needsReview: 0, concurrency: 2,
      total: 2, completed: 1, activeWorkers: 1, updatedAt: stamp },
    compact: true, latestFinding: { ...answer, reading, evidenceNumbers: [3] },
    tasks: [{ ...task('running', 'newer'), question: '正在核查的新问题' }, { ...answer, reading, evidence: [] }],
  } }));
  await page.route(resource, route => route.fulfill({ json: { ...answer, reading, evidence: [
    { ...answer.evidence[0], id: 'unrelated', title: '未引用的价格' },
    { ...answer.evidence[0], id: 'earlier', title: '前次收盘' },
    ...answer.evidence,
  ] } }));
  await page.goto('/agents');
  const findings = page.getByRole('region', { name: '最新研究结论' });
  await expect(findings.getByRole('heading', { name: reading.headline })).toBeInViewport();
  await expect(findings).toContainText('仅有一天的记录。');
  await expect(findings).toContainText('核对下一次收盘价。');
  await expect(findings).not.toContainText('正在核查的新问题');
  await expect(page.getByText('正在核查的新问题')).toBeHidden();
  await expect.poll(() => page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(360);
  const cited = findings.getByRole('link', { name: '证据 3 · 测试日线' });
  await expect(cited).toHaveCount(3);
  await expect(cited.first()).toHaveText('E3');
  await cited.first().click();
  await expect(page).toHaveURL(url + '#evidence=price%3A1');
  const exact = page.getByRole('dialog', { name: '引用证据' });
  await expect(exact).toContainText('保存时的原始数据');
  await expect(exact.getByText('E3', { exact: true })).toBeVisible();
});

test('报告摘要和归档共用原始判断，手机上结论在行情之前', async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 844 });
  await page.goto('/agents');
  const findings = page.getByRole('region', { name: '最新研究结论' });
  const link = findings.getByRole('link', { name: /查看完整报告/ });
  await expect(link).toBeVisible();
  const title = await findings.getByRole('heading', { level: 3 }).innerText();
  const citation = await findings.getByRole('link', { name: /^证据/ }).first().getAttribute('href');
  await link.click();
  const lead = page.locator('#research-lead-title');
  await expect(lead).toBeInViewport();
  await expect(lead).toHaveText(title);
  await expect(page.locator('.research-lead').getByRole('link', { name: /^证据/ }).first()).toHaveAttribute('href', citation!);
  await expect.poll(() => page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(390);
});

test('拒收串号事件，掉线后重新读取并保留已显示的任务', async ({ page }) => {
  let reads = 0;
  await page.route(resource, route => {
    reads++;
    if (reads === 2) return route.fulfill({ status: 502 });
    return route.fulfill({ json: reads === 1 ? task('running') : completed() });
  });
  await page.route(resource + '/events', route => route.fulfill({
    contentType: 'text/event-stream',
    body: `event: completed\ndata: ${JSON.stringify({ ...completed(), id: 'another', question: '无关问题' })}\n\n`,
  }));
  await page.goto(url);
  await expect(page.getByText(/任务进度刷新失败/)).toBeVisible();
  await expect(page.getByRole('main')).not.toContainText('无关问题');
  await expect(page.getByText(question)).toBeVisible();
  await page.getByRole('button', { name: '重新读取' }).click();
  await expect(page.getByRole('heading', { name: '完成了本次研究' })).toBeVisible();
  await expect(page.getByText(/任务推送中断/)).toHaveCount(0);
});

test('取消失败后仍可重试，取消成功停止查询', async ({ page }) => {
  await page.clock.install({ time: new Date(stamp) });
  let reads = 0;
  let attempts = 0;
  await page.route(resource, route => {
    reads++;
    return route.fulfill({ json: task('running') });
  });
  await page.route(resource + '/events', route => route.fulfill({ status: 503 }));
  await page.route(resource + '/cancel', route => {
    attempts++;
    return attempts === 1 ? route.fulfill({ status: 503 }) : route.fulfill({ json: task('cancelled') });
  });
  await page.goto(url);
  const cancel = page.getByRole('button', { name: '取消任务' });
  await expect(page.getByText(/任务推送中断/)).toBeVisible();
  await cancel.click();
  await expect(page.getByText(/取消结果未确认/)).toBeVisible();
  await cancel.click();
  await expect(cancel).toHaveCount(0);
  await expect(page.getByText('已取消', { exact: true })).toBeVisible();
  const after = reads;
  await page.clock.fastForward(60_000);
  expect(reads).toBe(after);
});

test('队列独立加载和恢复，重试任务后更新指标，可展开并回到原任务', async ({ page }) => {
  await page.clock.install({ time: new Date(stamp) });
  let fail = true;
  let status: AgentTaskResult['status'] = 'failed';
  const tokens: string[] = [];
  await page.route(path + '?limit=40&compact=true', route => {
    if (fail) return route.fulfill({ status: 502 });
    const more = Array.from({ length: 8 }, (_, i) => ({ ...task('completed', 'older' + i), question: '历史问题 ' + i }));
    return route.fulfill({ json: {
      metrics: { queued: 0, running: 0, failed: 0, cancelled: 0, needsReview: 0, concurrency: 2,
        total: 9, completed: 8, activeWorkers: 1, updatedAt: stamp, [status]: status === 'completed' ? 9 : 1 },
      tasks: [task(status), ...more],
    } });
  });
  await page.route(resource + '/retry', route => {
    tokens.push(route.request().headers()['x-richman-admin'] ?? '');
    if (tokens.length === 1) return route.fulfill({ status: 403, json: { detail: 'agent_admin_required' } });
    status = 'queued';
    return route.fulfill({ json: task(status) });
  });
  await page.route(resource, route => route.fulfill({ json: completed() }));
  await page.goto('/agents');
  const queue = page.getByRole('region', { name: '自主分析队列' }).first();
  await expect(queue).toContainText('暂时无法读取分析队列');
  fail = false;
  await queue.getByRole('button', { name: '刷新队列' }).click();
  await expect(queue).toContainText('失败 1');
  const retry = queue.getByRole('button', { name: '管理员重试' });
  await retry.click();
  await expect(queue).toContainText('请核对管理员令牌');
  await queue.getByLabel(/管理员令牌/).fill('test-only');
  await retry.click();
  await expect(queue).toContainText('排队 1');
  expect(tokens).toEqual(['', 'test-only']);
  await queue.getByRole('button', { name: '展开最近 9 条任务' }).click();
  await expect(queue.getByText('历史问题 7')).toBeVisible();
  status = 'completed';
  await page.clock.fastForward(5100);
  await expect(queue).toContainText('完成 9');
  await queue.getByRole('link', { name: question }).click();
  await expect(page).toHaveURL(url);
  await expect(page.getByRole('heading', { name: '完成了本次研究' })).toBeVisible();
});

test('自主选题可在本机暂停并跨刷新恢复，保留后台研究设置', async ({ page }) => {
  await page.setViewportSize({ width: 360, height: 780 });
  await page.goto('/agents');
  const panel = page.getByRole('region', { name: '持续自主研究' });
  await expect(panel).toContainText('后台调度未开启');
  await expect(panel).toContainText('默认不设 Token 上限');
  await panel.getByText('运行设置与检查记录').click();
  await panel.getByRole('button', { name: '暂停自主选题' }).click();
  await expect(panel).toContainText('选题已暂停');
  await page.reload();
  await expect(panel).toContainText('选题已暂停');
  await panel.getByRole('button', { name: '恢复自主选题' }).click();
  await expect(panel).toContainText('后台调度未开启');
  await expect.poll(() => page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(360);
});

test('自动选题预览优先并列方向分歧，完整引用保留编号并能展开余下的数据', async ({ page }) => {
  await page.setViewportSize({ width: 360, height: 780 });
  const base = completed();
  const origin = { reportId: 'latest-report', asOf: stamp, topic: 'XNAS:MU', instruments: ['XNAS:MU'],
    reason: 'MU · 价格异动', trigger: 'signal', evidenceIds: ['raw0'], newEvidenceIds: ['raw0'],
    focusEvidenceIds: ['raw0'] };
  const rows = Array.from({ length: 8 }, (_, i) => ({ ...base.evidence[0], id: 'raw' + i,
    title: '观测' + (i + 1), value: i + 1, detail: '原始第' + (i + 1) + '项' }));
  const evidence = [...rows,
    { ...rows[0], id: 'own', kind: 'calculation', title: 'MU 20 期收益', value: 1.76, unit: '%' },
    { ...rows[0], id: 'spread', kind: 'calculation', title: 'MU 相对基准的收益差', value: -4.38, unit: 'pp' }];
  const result = { ...base, origin, evidence, tracking: { verdict: 'initial', watch: 'price' },
    reading: { ...base.reading, summary: [{ text: '本期的收益与价差有分歧。',
      evidenceIds: [...rows.slice(0, 6).map(row => row.id), 'own', 'spread'] }],
      nextChecks: [{ text: '后续核对相邻两个交易日的观测值。', evidenceIds: ['raw6'] }],
      pendingJudgments: [{ text: '最新的收盘价待核对。', evidenceIds: ['raw7'] }] },
    crossChecks: [{ kind: 'relative_return', detail: '标的上涨，但跑输同期基准。', evidenceIds: ['own', 'spread'] }] };
  await page.route(path + '?limit=40&compact=true*', route => route.fulfill({ json: {
    metrics: { queued: 0, running: 0, failed: 0, cancelled: 0, needsReview: 0, concurrency: 2,
      total: 1, completed: 1, activeWorkers: 0, updatedAt: stamp },
    compact: true, tasks: [], latestFinding: { ...result, evidenceNumbers: [1, 3, 5, 7, 9, 11, 13, 15, 17, 21] },
  } }));
  await page.route(resource, route => route.fulfill({ json: result }));
  await page.goto('/agents');
  const finding = page.getByRole('region', { name: '最新研究结论' });
  const featured = finding.getByRole('group', { name: '引用数据', exact: true });
  await expect(featured.getByRole('link')).toHaveCount(2);
  await expect(featured).toContainText('E17');
  await expect(featured).toContainText('E21');
  await expect(featured).not.toContainText('观测1');
  await expect(finding).toContainText('标的上涨，但跑输同期基准。');
  await page.goto(url);
  await page.getByText('其余 2 项引用数据').click();
  const extra = page.getByRole('group', { name: '更多引用数据' });
  await expect(extra).toContainText('E8');
  await expect.poll(() => page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(360);
  await extra.getByRole('link', { name: /观测8/ }).click();
  await expect(page.getByRole('dialog', { name: '引用证据' })).toContainText('原始第8项');
});

test('不同区间收益方向反转时，手机预览、详情和证据链接使用同一组归档日线', async ({ page }) => {
  await page.setViewportSize({ width: 360, height: 780 });
  const base = completed();
  const origin = { reportId: 'report', asOf: stamp, topic: 'XNAS:MU', instruments: ['XNAS:MU'],
    reason: '价格异动', trigger: 'signal', evidenceIds: ['price:1'], newEvidenceIds: [], focusEvidenceIds: ['price:1'] };
  const dates = ['2026-11-25', '2026-11-27', '2026-11-30', '2026-12-01', '2026-12-02'];
  const pairedReturns = dates.map((sessionDate, index) => ({
    sessionDate, leftReturn: [0.1, 0, 0, 0, -0.02][index], rightReturn: index === 4 ? 0.01 : 0,
  }));
  const spread = { ...base.evidence[0], kind: 'calculation', id: 'spread:5', title: 'MU 相对 SPY · 5 期收益差',
    value: 6.8, unit: '个百分点', instruments: ['XNAS:MU', 'ARCX:SPY'], detail: '已复核的区间收益差',
    calculation: { formula: '标的区间收益率 − 对照区间收益率', inputEvidenceIds: [], window: {
      sampleCount: 5, pairedReturns, startDate: '2026-11-24', endDate: dates[4], firstSampleDate: dates[0],
      lastSampleDate: dates[4], sources: { 'XNAS:MU': 'demo', 'ARCX:SPY': 'demo' }, alignment: '按交易日逐项匹配',
    } } };
  const result = { ...base, origin, tracking: { verdict: 'initial', watch: 'price' },
    evidence: [...base.evidence, spread], reading: { ...base.reading,
      summary: [{ text: '单日跑输，近5期跑赢。', evidenceIds: ['price:1', 'spread:5'] }] } };
  await page.route(path + '?limit=40&compact=true*', route => route.fulfill({ json: {
    metrics: { queued: 0, running: 0, failed: 0, cancelled: 0, needsReview: 0, concurrency: 2,
      total: 1, completed: 1, activeWorkers: 0, updatedAt: stamp },
    compact: true, tasks: [], latestFinding: { ...result, evidenceNumbers: [1, 2] },
  } }));
  await page.route(resource, route => route.fulfill({ json: result }));
  await page.goto('/agents');
  const finding = page.getByRole('region', { name: '最新研究结论' });
  await expect(finding.getByText('MU 相对 SPY · 单日 −3.00 个百分点，近5期 +6.80 个百分点')).toBeVisible();
  await page.goto(url);
  const section = page.getByRole('region', { name: '收盘收益对照' });
  const table = section.getByRole('table', { name: 'MU 与 SPY 的区间对照' });
  await expect(table.getByRole('row').nth(1).getByRole('cell')).toHaveText(['−2.00%', '+1.00%', '−3.00']);
  await expect(table.getByRole('row').nth(2).getByRole('cell')).toHaveText(['+7.80%', '+1.00%', '+6.80']);
  await expect.poll(() => page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(360);
  await section.getByRole('link', { name: '查看 E2 逐日数据' }).click();
  await expect(page.getByRole('dialog', { name: '引用证据' })).toContainText('已复核的区间收益差');
});

test('主题进展按网址筛选，手机上可查看上次判断和这次触发的原始数据', async ({ page }) => {
  await page.setViewportSize({ width: 360, height: 780 });
  const origin = { reportId: 'latest-report', asOf: stamp, topic: 'XNAS:MU', instruments: ['XNAS:MU'],
    reason: 'MU · 价格异动', trigger: 'follow_up', evidenceIds: ['price:1'], newEvidenceIds: ['price:1'],
    focusEvidenceIds: ['price:1'], previousTaskId: 'previous', previousHeadline: '上个观察日的结论',
    previousCheck: '下一交易日开盘后核对价格方向。' };
  const tracking = { verdict: 'challenged', watch: 'price' };
  const result = { ...completed(), origin, tracking,
    reviews: [{ round: 3, outcome: 'verified', detail: '已完成反证复核与引用校验。' }] };
  const item = { ...origin, taskId: id, status: 'completed', updates: 2, tracking, issue: null,
    headline: '前次判断受到挑战', nextCheck: '等下次收盘后再检查。' };
  await page.route(path + '?limit=40&compact=true*', route => {
    const params = new URL(route.request().url()).searchParams;
    const filter = params.get('topicFilter') || 'all';
    const current = Number(params.get('topicPage') || 1);
    return route.fulfill({ json: {
      metrics: { queued: 0, running: 0, failed: 0, cancelled: 0, needsReview: 0, concurrency: 2,
        total: 1, completed: 1, activeWorkers: 0, updatedAt: stamp },
      compact: true, tasks: [], latestFinding: result,
      topics: { filter, page: current, pages: filter === 'all' ? 2 : 1, total: filter === 'all' ? 9 : 1,
        unverifiedOnPage: filter === 'all' && current === 1 ? 1 : 0,
        items: [{ ...item, headline: current === 1 ? item.headline : '下一页的结论' }] },
    } });
  });
  await page.route(resource, route => route.fulfill({ json: result }));
  await page.goto('/agents');
  const findings = page.getByRole('region', { name: '最新研究结论' });
  await expect(findings.getByRole('group', { name: '引用数据' })).toContainText('235.00 USD');
  await page.getByText('主题进展 · 9 个 · 有归档未通过核验').click();
  await expect(page.getByText(/本页有 1 项归档无法核对原值或引用/)).toBeVisible();
  await page.getByRole('navigation', { name: '主题进展翻页' }).getByText('下一页').click();
  await expect(page).toHaveURL(/topicPage=2#agent-topics/);
  await expect(page.getByText('下一页的结论')).toBeVisible();
  await expect(page.getByText(/本页有 1 项归档/)).toHaveCount(0);
  await page.getByRole('link', { name: '判断受挑战' }).click();
  await expect(page).toHaveURL(/agents\?topicFilter=challenged#agent-topics/);
  await page.reload();
  await expect(page.getByText('等下次收盘后再检查。')).toBeVisible();
  await expect(page.getByRole('link', { name: /上次判断 · 上个观察日/ })).toHaveAttribute('href', /agentTask=previous/);
  await expect.poll(() => page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(360);
  await page.getByRole('link', { name: '前次判断受到挑战' }).click();
  const trail = page.getByRole('region', { name: '研究脉络' });
  await expect(trail).toContainText('下一交易日开盘后核对价格方向。');
  await expect(trail.getByRole('link', { name: '触发报告' })).toHaveAttribute('href', '/history/latest-report');
  await page.getByText('质量检查 · 1 次').click();
  await expect(page.getByText('已完成反证复核与引用校验。')).toBeVisible();
  await page.getByRole('group', { name: '引用数据' }).getByRole('link').click();
  await expect(page.getByRole('dialog', { name: '引用证据' })).toContainText('保存时的原始数据');
});

test('风险指标保存逐日输入，能核对期中回撤并回到当时的收盘价', async ({ page }) => {
  const result = completed();
  const prices = [100, 120, 90, 110, 130, 117].map((value, index) => ({
    ...result.evidence[0], id: 'p' + index, eventDate: '2026-11-' + [16, 17, 18, 19, 20, 23][index],
    title: '收盘价 ' + (index + 1), value,
  }));
  const worst = { ...result.evidence[0], kind: 'calculation', title: 'MU · 5 期最大回撤', unit: '%', value: -25,
    calculation: { formula: '窗口内最深的收盘回撤', inputEvidenceIds: prices.map(row => row.id), window: null } };
  await page.route(resource, route => route.fulfill({ json: { ...result, evidence: [worst, ...prices] } }));
  await page.goto(url + '#evidence=price%3A1');
  const drawer = page.getByRole('dialog', { name: '引用证据' });
  const table = drawer.getByRole('table', { name: '风险计算使用的逐日收盘价' });
  await expect(drawer.getByText('窗口收盘价 · USD')).toBeVisible();
  await expect(table.getByRole('row')).toHaveCount(7);
  await expect(table.getByRole('row', { name: /2026-11-18/ })).toContainText('-25.00%');
  await table.getByRole('link', { name: '2026-11-18' }).click();
  await expect(drawer).toContainText('90.00 USD');
  await expect(drawer).not.toContainText('窗口收盘价');
  await drawer.getByRole('button', { name: '返回问答' }).click();
  await expect(page).toHaveURL(url);
});

test('跨期风险差额同时显示等长窗口，链接到各自的收盘路径', async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 844 });
  const result = completed();
  const prices = [100, 100, 80, 100, 100, 100, 100, 90, 96, 100, 102].map((value, index) => ({
    ...result.evidence[0], id: 'p' + index,
    eventDate: '2026-11-' + [9, 10, 11, 12, 13, 16, 17, 18, 19, 20, 23][index].toString().padStart(2, '0'),
    title: '收盘价 ' + (index + 1), value,
  }));
  const windows = [0, 5].map(start => ({ ...result.evidence[0], id: 'metric' + start, kind: 'calculation',
    title: 'MU · 5 期最大回撤', unit: '%', value: start ? -10 : -20, eventDate: prices[start + 5].eventDate,
    calculation: { formula: '收盘最大回撤', inputEvidenceIds: prices.slice(start, start + 6).map(row => row.id), window: null } }));
  const delta = { ...result.evidence[0], kind: 'calculation', title: 'MU · 相邻 5 期最大回撤变化',
    unit: '个百分点', value: 10, calculation: { formula: '本期最大回撤 − 前期最大回撤',
      inputEvidenceIds: ['metric5', 'metric0'], window: null } };
  await page.route(resource, route => route.fulfill({ json: { ...result, evidence: [delta, ...windows, ...prices] } }));
  await page.goto(url + '#evidence=price%3A1');
  const drawer = page.getByRole('dialog', { name: '引用证据' });
  const table = drawer.getByRole('table', { name: '相邻窗口的风险指标' });
  await expect(table.getByRole('row', { name: /前期/ })).toContainText('2026-11-09 至 2026-11-16');
  await expect(table.getByRole('row', { name: /本期/ })).toContainText('2026-11-16 至 2026-11-23');
  await expect(table.getByRole('row', { name: /前期/ })).toContainText('-20');
  await expect(table.getByRole('row', { name: /本期/ })).toContainText('-10');
  await table.getByRole('link', { name: '前期 · 5 期' }).click();
  const samples = drawer.getByRole('table', { name: '风险计算使用的逐日收盘价' });
  await expect(samples.getByRole('row', { name: /2026-11-11/ })).toContainText('-20.00%');
  await expect(samples).not.toContainText('2026-11-23');
});

test('合约主题在窄屏显示结果与缩写，展开可核对完整标识，筛选仍保留原值', async ({ page }) => {
  const topic = '0x' + '12345678'.repeat(8) + ':Yes';
  await page.setViewportSize({ width: 360, height: 780 });
  await page.route(path + '?limit=40&compact=true*', route => {
    const params = new URL(route.request().url()).searchParams;
    return route.fulfill({ json: {
      metrics: { queued: 0, running: 0, failed: 0, cancelled: 0, needsReview: 0, concurrency: 2,
        total: 1, completed: 1, activeWorkers: 0, updatedAt: stamp },
      compact: true, tasks: [], latestFinding: null,
      topics: { history: params.get('topicHistory'), filter: params.get('topicFilter') || 'all',
        page: 1, pages: 1, total: 1, items: [{
          topic, taskId: id, status: 'completed', updates: 2, asOf: stamp,
          reason: '示例合约 · Yes · 盘口观测更新', headline: '盘口观测未变', nextCheck: '核对下期报价。',
        }] },
    } });
  });
  await page.goto('/agents?topicHistory=' + encodeURIComponent(topic) + '#agent-topics');
  await expect(page.getByText('主题历史 · Polymarket · Yes · 0x1234…345678 · 1 次研究')).toBeVisible();
  await page.getByText('查看完整合约标识').click();
  await expect(page.getByText(topic, { exact: true })).toBeVisible();
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth)).toBeTruthy();
  await page.getByRole('link', { name: '跟进复核', exact: true }).click();
  await expect(page).toHaveURL('/agents?topicHistory=' + encodeURIComponent(topic) + '&topicFilter=follow_up#agent-topics');
});

test('在长期主题历史中可以筛选程序验算的未满足条件，独立于模型判断', async ({ page }) => {
  await page.setViewportSize({ width: 375, height: 812 });
  const item = { topic: 'XNAS:MU', taskId: id, status: 'completed', updates: 43,
    asOf: stamp, reason: 'MU · 价格更新', headline: '同口径方向核查', nextCheck: '检查后续披露。',
    tracking: { verdict: 'inconclusive', watch: 'news' }, checkResult: 'missed',
    metricChecks: [{ status: 'changed' }, { status: 'pending' }],
    eventWindows: [{ status: 'observed', sessions: 1 }, { status: 'pending', endDate: '2026-12-09', sessions: 5 }] };
  await page.route(path + '?limit=40&compact=true*', route => {
    const params = new URL(route.request().url()).searchParams;
    const history = params.get('topicHistory');
    const filter = params.get('topicFilter') || 'all';
    const items = history && filter === 'all' ? [item, { ...item, taskId: 'other', updates: 42,
      headline: '此前的研究', checkResult: 'met' }] : [item];
    return route.fulfill({ json: {
      metrics: { queued: 0, running: 0, failed: 0, cancelled: 0, needsReview: 0, concurrency: 2,
        total: 43, completed: 43, activeWorkers: 0, updatedAt: stamp },
      compact: true, tasks: [], latestFinding: null,
      topics: { history, filter, page: 1, pages: 1, total: items.length, items, outcomes: history ? {
        inspected: 24, items: [
          { taskId: id, asOf: stamp, kind: 'price', metric: 'MU 收盘价', expected: 'higher', observed: 'lower', result: 'missed' },
          { taskId: 'other', asOf: stamp, kind: 'price', metric: 'MU 收盘价', expected: 'lower', observed: 'lower', result: 'met' },
        ],
      } : null },
    } });
  });
  await page.goto('/agents#agent-topics');
  await page.getByRole('link', { name: '查看主题历史' }).click();
  await expect(page).toHaveURL(/agents\?topicHistory=XNAS%3AMU#agent-topics/);
  await expect(page.getByRole('link', { name: '此前的研究' })).toBeVisible();
  await page.getByText('近期方向条件 · 1 次满足，1 次未满足').click();
  await expect(page.getByText(/预期上升\s+实际下降/)).toBeVisible();
  await expect(page.getByText(/条件满足次数不能代表交易胜率/)).toBeVisible();
  await expect(page.getByRole('link', { name: /MU 收盘价 ·/ }).first()).toHaveAttribute('href', url);
  expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(375);
  await page.getByRole('link', { name: '条件未满足' }).click();
  await expect(page).toHaveURL('/agents?topicHistory=XNAS%3AMU&topicFilter=missed#agent-topics');
  await page.reload();
  await expect(page.getByText('条件核对 · 未满足')).toBeVisible();
  await expect(page.getByRole('listitem').filter({ hasText: '条件核对 · 未满足' })).toContainText('仍待验证');
  await expect(page.getByRole('link', { name: '此前的研究' })).toHaveCount(0);
  await page.getByRole('link', { name: '公告后复盘' }).click();
  await expect(page).toHaveURL('/agents?topicHistory=XNAS%3AMU&topicFilter=events#agent-topics');
  await expect(page.getByText(/已有结果\s+下次 2026-12-09/)).toBeVisible();
  await page.getByRole('link', { name: '指标复测' }).click();
  await expect(page).toHaveURL('/agents?topicHistory=XNAS%3AMU&topicFilter=retests#agent-topics');
  await expect(page.getByText('指标复测 · 方向改变、等待新收盘')).toBeVisible();
  await page.getByRole('link', { name: /返回所有主题/ }).click();
  await expect(page).toHaveURL(/agents#agent-topics/);
});

test('从历史结果重试后立即接收同一任务的新进度，已替代的任务没有重试按钮', async ({ page }) => {
  await page.route(resource, route => route.fulfill({ json: task('needs_review') }));
  await page.route(resource + '/retry', route => route.fulfill({ status: 202, json: task('queued') }));
  await page.route(resource + '/events', route => route.fulfill({
    contentType: 'text/event-stream', body: 'event: completed\ndata: ' + JSON.stringify(completed()) + '\n\n',
  }));
  await page.goto(url);
  await page.getByRole('button', { name: '管理员重试' }).click();
  await expect(page.getByRole('heading', { name: '完成了本次研究' })).toBeVisible();
  await page.route(resource, route => route.fulfill({ json: { ...task('failed'), retryBlocked: 'superseded' } }));
  await page.reload();
  await expect(page.getByText(/该主题已有后续任务/)).toBeVisible();
  await expect(page.getByRole('button', { name: '管理员重试' })).toHaveCount(0);
  await page.route(resource, route => route.fulfill({ json: { ...task('cancelled'), retryBlocked: 'expired' } }));
  await page.reload();
  await expect(page.getByText(/原报告已超过 48 小时/)).toBeVisible();
  await expect(page.getByRole('button', { name: '管理员重试' })).toHaveCount(0);
});

test('近期质量按自动研究取样，单独显示资料不足、无效回复和用量覆盖', async ({ page }) => {
  await page.setViewportSize({ width: 360, height: 780 });
  const automation = { policy: { revision: 1, paused: false }, state: 'watching', adminRequired: false,
    model: 'fixture', provider: 'local_model', active: 0, completed: 18, pending: 0, tracked: 12, needsAttention: 2 };
  const quality = { sampled: 24, published: 18, revised: 3, checkedDirections: 14, automaticRetries: 2,
    calls: 89, challengeCalls: 20, invalidReplies: 6, p50Ms: 450, p95Ms: 4500,
    inputTokens: 120000, outputTokens: 4820, usageSamples: 76,
    unverifiedFollowUps: 1, followUps: [
      { topic: 'XNAS:MU', taskId: 'later:2', sourceTaskId: 'prior:1', sourceEvidenceId: 'old#1',
        observedEvidenceId: 'change/2', asOf: stamp, metric: 'MU 收盘价', referenceValue: null,
        referenceDirection: 'higher', observedDirection: 'lower', result: 'missed' },
      { topic: 'XNAS:WDC', taskId: 'again', sourceTaskId: 'first', sourceEvidenceId: 'volume',
        observedEvidenceId: 'volume-next', asOf: stamp, metric: '本期成交量相对此前均量', referenceValue: 1,
        referenceDirection: 'higher', observedDirection: 'lower', result: 'changed' },
      { topic: 'CRYPTO:ETH-USD', taskId: 'asset', sourceTaskId: 'source', sourceEvidenceId: 'level',
        observedEvidenceId: 'level-next', asOf: stamp, metric: '相对 BTC 收益差', referenceValue: 0,
        referenceDirection: 'lower', observedDirection: 'lower', result: 'continued' },
    ],
    issues: [{ reason: 'waiting', count: 3, latestTaskId: 'hold' },
      { reason: 'invalid_reply', count: 2, latestTaskId: 'bad:result' },
      { reason: 'archive', count: 1, latestTaskId: null }] };
  await page.route(path + '?limit=40&compact=true', route => route.fulfill({ json: {
    compact: true, tasks: [], automation, quality, metrics: { queued: 0, running: 0, completed: 18, concurrency: 1 },
  } }));
  await page.goto('/agents');
  const panel = page.getByRole('region', { name: '持续自主研究' });
  await panel.getByText('近期质量 · 最近 24 项中 18 项已发布').click();
  await expect(panel.getByText('76 / 89 次调用报告用量')).toBeVisible();
  await expect(panel.getByText('输入 120,000 Token')).toBeVisible();
  await expect(panel.getByText(/P95\s+4.5 秒/)).toBeVisible();
  await panel.getByText('方向条件 · 0 次满足，1 次未满足').click();
  const directions = panel.getByRole('list', { name: '近期条件核查' });
  await expect(directions.getByText('预期上升，实际下降')).toBeVisible();
  await expect(directions.getByRole('link', { name: '原始基准' })).toHaveAttribute('href',
    '/workspace?agentTask=prior%3A1#evidence=old%231');
  await expect(directions.getByRole('link', { name: '本次计算' })).toHaveAttribute('href',
    '/workspace?agentTask=later%3A2#evidence=change%2F2');
  await panel.getByText('指标复测 · 1 次延续，1 次改变').click();
  const metrics = panel.getByRole('list', { name: '近期指标复测' });
  await expect(metrics.getByText('上期高于均量，本期低于均量')).toBeVisible();
  await expect(metrics.getByText('上期为负，本期为负')).toBeVisible();
  await expect(panel.getByText(/1 项无法与原登记核对/)).toBeVisible();
  const issues = panel.getByRole('list', { name: '未发布原因' });
  await expect(issues.getByRole('link')).toHaveCount(2);
  await expect(issues.getByText(/归档校验失败\s+1 项/)).toBeVisible();
  await expect(issues.getByRole('link', { name: /回复未通过校验/ })).toHaveAttribute('href', '/workspace?agentTask=bad%3Aresult');
  expect(await panel.evaluate(el => el.scrollWidth <= el.clientWidth + 1)).toBeTruthy();
});

test('只有用户明确发起才验收多轮研究，令牌不进网址，停止后可重新测试', async ({ page }) => {
  await page.setViewportSize({ width: 360, height: 780 });
  const policy = { revision: 8, paused: false, allowAcp: false, acpRoute: null };
  const automation = { policy, state: 'scheduler_off', adminRequired: true, model: 'fixture', reviewModel: 'safety-check',
    provider: 'local_model', active: 0, completed: 0, pending: 0, tracked: 0, needsAttention: 0 };
  const calls: string[] = [];
  await page.route(path + '?limit=40&compact=true', route => route.fulfill({ json: {
    compact: true, tasks: [], automation, metrics: { queued: 0, running: 0, completed: 0, concurrency: 2 },
  } }));
  let unblock: (() => void) | undefined;
  const gate = new Promise<void>(resolve => { unblock = resolve; });
  await page.route('**/api/v1/research/agent/probe', async route => {
    const request = route.request();
    const headers = request.headers();
    expect(headers['x-richman-action']).toBe('research');
    expect(request.postDataJSON()).toEqual({ policy, model: 'fixture', provider: 'local_model', reviewModel: 'safety-check' });
    calls.push(headers['x-richman-admin']);
    if (calls.length === 1) await gate;
    await route.fulfill({ json: {
      verified: true, benchmarkCited: true, drawdownCited: true, challengePassed: true, model: 'fixture',
      calls: [{}, {}, { reportedModel: 'local/report' }], toolCalls: 2, detail: '演练已完成。',
    } });
  });
  await page.goto('/agents');
  const panel = page.getByRole('region', { name: '持续自主研究' });
  await panel.getByText('运行设置与检查记录').click();
  await expect(panel.getByText('复核模型 safety-check', { exact: true })).toBeVisible();
  const probe = panel.getByRole('button', { name: '验收多轮研究' });
  await expect(probe).toBeDisabled();
  const token = panel.getByLabel('自主研究管理员令牌');
  await token.fill('test-in-memory');
  expect(calls).toEqual([]);
  await probe.click();
  await expect.poll(() => calls.length).toBe(1);
  await panel.getByRole('button', { name: '停止验收' }).click();
  unblock?.();
  await expect(panel.getByText(/已停止等待/)).toBeVisible();
  await probe.click();
  const receipt = panel.getByRole('status', { name: '多轮研究验收结果' });
  await expect(receipt).toContainText('流程验收通过');
  await expect(receipt).toContainText('最大回撤引用 · 通过');
  await expect(receipt).toContainText('返回模型 local/report');
  await expect(token).toHaveValue('');
  expect(calls).toEqual(['test-in-memory', 'test-in-memory']);
  expect(page.url()).not.toContain('test-in-memory');
  await expect.poll(() => page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(360);
});

test('新闻正文触发的跟进分列行情和新闻时点，可打开当时引用的版本', async ({ page }) => {
  await page.setViewportSize({ width: 360, height: 740 });
  const ref = { id: 'b'.repeat(64), version: '107' };
  const result = completed();
  const story = { id: 'article', kind: 'news', source: 'vendor', title: '当时已归档的公告正文',
    instruments: ['XNAS:MU'], publishedAt: '2026-12-02T21:50:00Z', observedAt: stamp, unit: null, value: null,
    nature: 'official', url: null, material: { financials: [], outlook: null, reportedFrom: null,
      excerpts: [{ label: '原文版本 107', text: '公司更新了供应安排。', archive: ref, url: null }] } };
  await page.route(resource, route => route.fulfill({ json: {
    ...result, origin: { reportId: 'morning', reportAsOf: '2026-12-02T20:00:00Z', asOf: stamp, articleVersions: [ref],
      topic: 'XNAS:MU', instruments: ['XNAS:MU'], reason: '正文更新', trigger: 'disclosure',
      evidenceIds: ['article', 'price:1'], newEvidenceIds: ['article'], focusEvidenceIds: ['article'] },
    evidence: [story, ...result.evidence],
    reading: { ...result.reading, summary: [{ text: '公司更新了供应安排。', evidenceIds: ['article'] }] },
  } }));
  await page.goto(url);
  const trail = page.getByRole('region', { name: '研究脉络' });
  await expect(trail).toContainText('行情报告截止');
  await expect(trail).toContainText('新闻正文截止');
  await expect(trail).toContainText('无法说明新闻发布后的市场反应');
  await expect(trail.getByRole('link', { name: '行情报告' })).toHaveAttribute('href', '/history/morning');
  const permalink = '/intelligence/news?id=' + ref.id + '&version=107';
  await expect(trail.getByRole('link', { name: '查看正文版本 107' })).toHaveAttribute('href', permalink);
  await page.getByRole('link', { name: /证据 1 · 当时已归档的公告正文/ }).first().click();
  const drawer = page.getByRole('dialog', { name: '引用证据' });
  await expect(drawer.getByRole('link', { name: '原文版本 107' })).toHaveAttribute('href', permalink);
  expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(360);
});

test('成交量证据区分当期和对照均量，保留真实零值及每期原始链接', async ({ page }) => {
  await page.setViewportSize({ width: 360, height: 760 });
  const result = completed();
  const entry = result.evidence[0];
  const inputs = Array.from({ length: 21 }, (_, index) => {
    const day = new Date(Date.UTC(2026, 10, 12 + index)).toISOString().slice(0, 10);
    return { ...entry, id: `vol-${index}`, title: `BTC 成交量 · ${day}`, kind: 'volume', eventDate: day,
      value: index === 20 ? 19000.00000001 : index * 1000, unit: 'BTC', instruments: ['CRYPTO:BTC-USD'] };
  });
  const ratio = { ...entry, id: 'ratio', kind: 'calculation', unit: '倍', value: 2, title: 'BTC 相对成交量',
    instruments: ['CRYPTO:BTC-USD'], calculation: { formula: '当期成交量 / 此前 20 期成交量的算术平均值',
      inputEvidenceIds: inputs.map(row => row.id) } };
  await page.route(resource, route => route.fulfill({ json: {
    ...result, evidence: [ratio, ...inputs],
    steps: [{ ...result.steps[0], tool: 'volume_window', requestedBy: 'system',
      evidenceIds: [ratio.id, ...ratio.calculation.inputEvidenceIds] }],
    reading: { ...result.reading, summary: [{ text: '本期放量。', evidenceIds: [ratio.id] }] },
  } }));
  await page.goto(url);
  await page.getByText(/^工具轨迹 ·/).click();
  await expect(page.getByText('第 1 轮 · 相对成交量 · 程序核对')).toBeVisible();
  const last = page.getByRole('link', { name: '证据 22 · BTC 成交量 · 2026-12-02' });
  await expect(last).toBeHidden();
  await page.getByText('查看计算输入 · 21 条').click();
  await expect(last).toHaveText('E22');
  await page.getByRole('link', { name: '证据 1 · BTC 相对成交量' }).first().click();
  const drawer = page.getByRole('dialog', { name: '引用证据' });
  await expect(drawer).toContainText('虚线为此前 20 期均量');
  const table = drawer.getByRole('table', { name: '成交量倍数的逐日输入' });
  await expect(table.getByRole('cell', { name: '计算均量' })).toHaveCount(20);
  await expect(table.getByRole('cell', { name: '当期' })).toHaveCount(1);
  await expect(table.getByRole('cell', { name: '0', exact: true })).toBeVisible();
  await expect(table.getByRole('cell', { name: '12,000', exact: true })).toBeVisible();
  await expect(table.getByRole('columnheader', { name: '成交量（BTC）' })).toBeVisible();
  await table.getByRole('link', { name: '2026-12-02' }).click();
  await expect(drawer).toContainText('19,000.00000001 BTC');
  await expect(drawer).not.toContainText('计算均量');
  expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(360);
});

test('接近比较基准时展示原值，逐项反证不会把有差异的数都显示为零或一', async ({ page }) => {
  const result = completed();
  const [price] = result.evidence;
  await page.route(resource, route => route.fulfill({ json: {
    ...result, evidence: [price,
      { ...price, kind: 'calculation', id: 'small', title: '模拟收益差', value: -0.001, unit: '个百分点' },
      { ...price, kind: 'calculation', id: 'near', title: '模拟相对量', value: 1.0002, unit: '倍' }],
    reviews: [{ round: 3, outcome: 'verified', detail: '逐项验证。', directionChecks: [
      { evidenceId: 'small', referenceValue: 0, direction: 'lower' },
      { evidenceId: 'near', referenceValue: 1, direction: 'higher' },
    ] }],
  } }));
  await page.goto(url);
  await page.getByText(/^质量检查 ·/).click();
  await expect(page.getByRole('link', { name: /模拟收益差.*-0.001 个百分点 低于 0/ })).toBeVisible();
  await expect(page.getByRole('link', { name: /模拟相对量.*1.0002 倍 高于 1 倍/ })).toBeVisible();
});

test('已复核的自主研究可导出可重算的本地记录，省略未引用材料、原始输出和链接', async ({ page }) => {
  await page.setViewportSize({ width: 360, height: 780 });
  const result = completed();
  const [price] = result.evidence;
  const origin = { reportId: 'close', asOf: stamp, topic: 'XNAS:MU', instruments: ['XNAS:MU'],
    reason: 'MU · 价格异动', trigger: 'signal', evidenceIds: [price.id], newEvidenceIds: [price.id],
    recovery: { taskId: 'earlier-gap', tool: 'price_window', arguments: { sessions: 20 }, evidenceIds: ['own'],
      additionalQueries: [{ tool: 'relative_window', evidenceIds: ['spread', 'benchmark'] },
        { tool: 'previous_observations', evidenceIds: ['unrelated'] }] } };
  const derived = { ...price, kind: 'calculation', id: 'change', title: '收盘变化', value: 10,
    calculation: { formula: '本次收盘 − 前次收盘', inputEvidenceIds: ['price:1', 'price:0'], window: null } };
  await page.route(resource, route => route.fulfill({ json: {
    ...result, origin, archiveWarnings: ['原始价格结论未区分观察区间。'],
    archiveCorrections: [{ kind: 'price_window', locations: ['标题', '关键依据第 1 条'],
      text: 'MU 近20期上涨，跑输 SPY。', evidenceIds: ['spread'] }],
    tracking: { verdict: 'initial', watch: 'price', condition: { direction: 'higher', evidenceId: price.id, sessions: 5, targetDate: '2026-12-09' } },
    metricChecks: [{
      sourceTaskId: 'previous-test', sourceEvidenceId: 'old:spread', title: 'MU 相对 SPY 20 期收益差',
      value: 1.27, unit: '个百分点', eventDate: '2026-12-01', test: 'repeat', referenceValue: 0, tool: 'relative_window',
      status: 'changed', observedEvidenceId: 'spread', observedDate: '2026-12-02', observedValue: -4.38,
    }],
    eventWindows: [
      { sourceTaskId: 'announcement', sourceEvidenceId: 'announcement-1', title: '公司经营更新',
        availableAt: '2026-11-30T21:30:00Z', entryDate: '2026-12-01', endDate: '2026-12-02',
        sessions: 1, status: 'observed', returnEvidenceId: 'post-event', relativeEvidenceId: null },
      { sourceTaskId: 'announcement', sourceEvidenceId: 'announcement-1', title: '公司经营更新',
        availableAt: '2026-11-30T21:30:00Z', entryDate: '2026-12-01', endDate: '2026-12-08',
        sessions: 5, status: 'pending', returnEvidenceId: null, relativeEvidenceId: null },
    ],
    crossChecks: [{ kind: 'relative_return', detail: '同一观察窗口内，标的收盘价上涨，但跑输同期基准。',
      evidenceIds: ['own', 'spread'] }],
    reviews: [{ round: 3, outcome: 'verified', detail: '反证复核已完成。', directionChecks: [
      { evidenceId: 'own', referenceValue: 0, direction: 'higher' },
      { evidenceId: 'spread', referenceValue: 0, direction: 'lower' },
    ] }],
    modelCalls: [{ attempt: 1, round: 3, phase: 'challenge', startedAt: stamp, durationMs: 146, outcome: 'final',
      reportedModel: 'model-version', inputTokens: 2024, outputTokens: 301 }],
    reading: { ...result.reading, summary: [{ text: '归档显示价格走高。', evidenceIds: [price.id, derived.id] }],
      risks: [{ text: '单期上涨仍弱于基准。', evidenceIds: ['own', 'spread'] }],
      nextChecks: [{ text: '核对下次收盘。', evidenceIds: [price.id] }] },
    evidence: [{ ...price, url: 'https://example.com/?token=secret-123' },
      { ...price, id: 'price:0', title: '前次收盘', value: 225 }, derived,
      { ...price, id: 'unrelated', title: '不相关的个人备注' },
      { ...derived, id: 'post-event', title: '公告后区间收益', value: 4.44444, unit: '%',
        calculation: { formula: '(期末收盘价 / 期初收盘价 − 1) × 100', inputEvidenceIds: ['price:0', 'price:1'] } },
      { ...price, id: 'own', title: 'MU 20 期收益', value: 1.76, unit: '%' },
      { ...price, id: 'benchmark', title: 'SPY 20 期收益', value: 6.14, unit: '%' },
      { ...derived, id: 'spread', title: 'MU 相对 SPY 20 期收益差', value: -4.38, unit: '个百分点',
        calculation: { formula: '标的区间收益率 − 对照区间收益率', inputEvidenceIds: ['own', 'benchmark'] } }],
    steps: [{ ...result.steps[0], output: { internal: 'private-123' } }],
  } }));
  await page.goto(url);
  await expect(page.getByText(/第 5 个交易日（2026-12-09）/)).toBeVisible();
  await expect(page.getByText('按现行规则复查 · 保留原文')).toBeVisible();
  await expect(page.getByText('原始价格结论未区分观察区间。')).toBeVisible();
  const calculation = page.getByRole('region', { name: '归档复算' });
  await expect(calculation).toContainText('MU 近20期上涨，跑输 SPY。');
  await expect(calculation.getByRole('link', { name: /证据 8/ })).toHaveAttribute('href', /#evidence=spread$/);
  const review = page.getByRole('region', { name: '研究脉络' });
  await expect(review.getByText('补齐对照 4 条')).toBeVisible();
  await expect(review.getByText(/补齐 3 项原查询所需的对照，包括区间收益、同期基准对照、历史观测/)).toBeVisible();
  await expect(review.getByRole('link', { name: '查看上次缺少对照的任务' }))
    .toHaveAttribute('href', '/workspace?agentTask=earlier-gap');
  await expect(review.getByText('指标复测 · 方向改变')).toBeVisible();
  const pair = page.getByRole('group', { name: '同口径复测' });
  await expect(pair).toHaveCount(1);
  await expect(pair).toContainText('MU 相对 SPY 20 期收益差 · 方向是否延续？否');
  await expect(pair.getByRole('link', { name: '登记 2026-12-01 1.27 个百分点' }))
    .toHaveAttribute('href', '/workspace?agentTask=previous-test#evidence=old%3Aspread');
  await expect(pair.getByRole('link', { name: '本次 2026-12-02 -4.38 个百分点' })).toHaveAttribute('href', /#evidence=spread$/);
  await expect(review.getByRole('link', { name: '1.27 个百分点', exact: true }))
    .toHaveAttribute('href', '/workspace?agentTask=previous-test#evidence=old%3Aspread');
  await expect(review.getByRole('link', { name: '-4.38 个百分点', exact: true })).toHaveAttribute('href', /#evidence=spread$/);
  await expect(review.getByText('公告后复盘 · 1 项已完成')).toBeVisible();
  await expect(review.getByText('5 期 · 2026-12-01 至 2026-12-08 · 等待完整日线')).toBeVisible();
  await expect(review.getByText('无同口径基准，仅展示标的表现。')).toBeVisible();
  await expect(review.getByRole('link', { name: '登记研究 · 公司经营更新' }))
    .toHaveAttribute('href', '/workspace?agentTask=announcement');
  await review.getByRole('link', { name: /公告后区间收益/ }).click();
  const drawer = page.getByRole('dialog', { name: '引用证据' });
  await expect(drawer).toContainText('期末收盘价 / 期初收盘价');
  await drawer.getByRole('button', { name: '返回问答' }).click();
  const contrast = page.getByRole('region', { name: '方向分歧' });
  await expect(contrast).toContainText('标的收盘价上涨，但跑输同期基准。');
  await expect(contrast.getByRole('link', { name: /MU 20 期收益/ })).toContainText('1.76');
  await expect(page.getByRole('group', { name: '引用数据' })).not.toContainText('20 期收益');
  await contrast.getByRole('link', { name: /MU 相对 SPY 20 期收益差/ }).click();
  await expect(drawer).toContainText('标的区间收益率 − 对照区间收益率');
  await expect(drawer.getByText('E8', { exact: true })).toBeVisible();
  await expect(drawer.getByRole('link', { name: '证据 7 · SPY 20 期收益' })).toHaveText('E7');
  await drawer.getByRole('button', { name: '返回问答' }).click();
  await page.getByText(/^质量检查 ·/).click();
  const check = page.getByRole('link', { name: /E8 · MU 相对 SPY 20 期收益差.*低于 0/ });
  await expect(check).toBeVisible();
  await check.click();
  await expect(drawer.getByText('E8', { exact: true })).toBeVisible();
  await drawer.getByRole('button', { name: '返回问答' }).click();
  const download = page.waitForEvent('download');
  await page.getByRole('button', { name: '导出研究记录' }).click();
  const file = await download;
  expect(file.suggestedFilename()).toBe('richman-research-' + id + '.txt');
  const text = await readFile(await file.path(), 'utf8');
  for (const fragment of ['本地样例', stamp, '归档显示价格走高。  [E1] [E3]', '[E2]  前次收盘  225 USD',
    '本次收盘 − 前次收盘', '输入  [E1] [E2]', '第 5 个交易日（2026-12-09）同口径观测是否高于 [E1]', '反证复核已完成。',
    '公告后复盘', '登记任务  announcement', '收盘收益  [E5]', '5 期  2026-12-01 至 2026-12-08  等待完整日线',
    '指标复测', '方向改变  相对零值', '登记任务  previous-test', '本次观测  2026-12-02  -4.38 个百分点  [E8]',
    '同口径复测  MU 相对 SPY 20 期收益差  方向是否延续？否', '任务 previous-test  证据 old:spread',
    '按现行规则复查 · 保留原文', '原始价格结论未区分观察区间。',
    '标题、关键依据第 1 条  MU 近20期上涨，跑输 SPY。  [E8]',
    '方向分歧 · 程序复核', '跑输同期基准。  [E6] [E8]', '[E7]  SPY 20 期收益  6.14 %', '输入  [E6] [E7]',
    '方向核对  [E8]  MU 相对 SPY 20 期收益差  低于 0', '上次缺少对照的任务  earlier-gap',
    '补证  区间收益  [E6]', '补证  历史观测  未直接引用', 'model-version', '输出 Token  301']) {
    expect(text).toContain(fragment);
  }
  expect(text).not.toMatch(/secret-123|private-123|不相关的个人备注|https:|undefined|缺失引用/);
  await expect.poll(() => page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(360);
});

test('等待补证与需要人工关注分别计数，缺少历史报价时不冒充已完成研判', async ({ page }) => {
  await page.setViewportSize({ width: 360, height: 780 });
  const origin = { topic: 'BTCUSDT:funding', reportId: 'book-report', asOf: stamp,
    evidenceIds: ['latest'], newEvidenceIds: ['latest'], reason: '永续合约资金费率 · 首次观察' };
  const automation = { policy: { revision: 2, paused: false }, state: 'watching', adminRequired: false,
    model: 'fixture', provider: 'local_model', active: 0, completed: 0, pending: 0, tracked: 0,
    needsAttention: 0, awaitingEvidence: 1 };
  const issue = '等待同一口径的新报价。';
  const row = { ...task('needs_review'), origin, waitingForEvidence: true,
    limitations: [issue], modelCalls: [], reviews: [], toolCalls: 1,
    steps: [{ tool: 'quote_change', requestedBy: 'system', arguments: {}, round: 1,
      status: 'ok', output: { observations: 1 }, durationMs: 4, evidenceIds: [] }] };
  await page.route(path + '?limit=40&compact=true*', route => {
    const filter = new URL(route.request().url()).searchParams.get('topicFilter') || 'all';
    return route.fulfill({ json: { compact: true, automation, tasks: [row],
      metrics: { queued: 0, running: 0, unverified: 0, cancelled: 0, failed: 0, needsReview: 1, concurrency: 2,
        total: 1, completed: 0, activeWorkers: 0, updatedAt: stamp },
      topics: { history: null, reportId: null, filter, total: 1, page: 1, pages: 1, unverifiedOnPage: 0,
        items: [{ ...origin, taskId: id, status: row.status, updates: 1, issue, waitingForEvidence: true }] },
    } });
  });
  await page.route(resource, route => route.fulfill({ json: row }));
  await page.goto('/agents');
  const panel = page.getByRole('region', { name: '持续自主研究' });
  await expect(panel.getByRole('link', { name: /个主题需要关注/ })).toHaveCount(0);
  await panel.getByRole('link', { name: '1 个主题等待补证' }).click();
  await expect(page).toHaveURL('/agents?topicFilter=waiting#agent-topics');
  await page.reload();
  await expect(page.getByRole('link', { name: '等待补证', exact: true })).toHaveAttribute('aria-current', 'page');
  await page.getByRole('link', { name: origin.reason }).click();
  await expect(page).toHaveURL(url);
  await expect(page.getByText('等待补证', { exact: true })).toBeVisible();
  await expect(page.getByText(/已保存本次快照/)).toBeVisible();
  await expect(page.getByText('待人工复核', { exact: true })).toHaveCount(0);
  await expect(page.getByText('导出研究记录')).toHaveCount(0);
});

test('同合约两次报价带证据链接与完整的小额费率，导出保留原始时点', async ({ page }) => {
  await page.setViewportSize({ width: 360, height: 780 });
  const earlier = '2026-12-02T21:43:07Z';
  const latest = { ...completed().evidence[0], id: 'new', observedAt: stamp, title: 'BTCUSDT 最近资金费率',
    unit: '%', kind: 'derivative', value: 0.001, instruments: ['CRYPTO:BTC-USDT'] };
  const first = { ...latest, id: 'old', observedAt: earlier, value: 0.0025 };
  const delta = { ...latest, id: 'diff', title: 'BTCUSDT 最近资金费率 · 快照差额',
    value: -0.0015, unit: '个百分点', kind: 'calculation',
    calculation: { formula: '本次合约指标值 − 上一次可比合约指标值', inputEvidenceIds: ['new', 'old'] } };
  const result = { ...completed(), evidence: [latest, delta, first],
    origin: { topic: 'BTCUSDT:funding', reportId: 'report', asOf: stamp, reason: '资金费率',
      newEvidenceIds: ['new'], evidenceIds: ['new'] }, tracking: { verdict: 'initial', watch: 'derivative' },
    reading: { headline: '资金费率下降', summary: [{ text: '本次报价较前次下降。', evidenceIds: ['new', 'diff'] }],
      risks: [{ text: '两个时点不足以描述中间路径。', evidenceIds: ['diff'] }],
      nextChecks: [{ text: '检查下次报价时点。', evidenceIds: ['new'] }] },
    reviews: [{ round: 2, outcome: 'verified', detail: '已核对' }],
    steps: [{ tool: 'quote_change', requestedBy: 'system', arguments: {}, round: 1,
      status: 'ok', output: { observations: 2 }, durationMs: 3, evidenceIds: ['diff', 'new', 'old'] }],
  };
  await page.route(resource, route => route.fulfill({ json: result }));
  await page.goto(url);
  const pair = page.getByRole('group', { name: '同一合约指标' });
  for (const [value, ref] of [['0.0025 %', 'old'], ['0.001 %', 'new'], ['-0.0015 个百分点', 'diff']]) {
    await expect(pair.getByRole('link', { name: value, exact: true })).toHaveAttribute('href', new RegExp('#evidence=' + ref + '$'));
  }
  await expect.poll(() => page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(360);
  const download = page.waitForEvent('download');
  await page.getByText('导出研究记录', { exact: true }).click();
  const note = await readFile(await (await download).path(), 'utf8');
  expect(note).toContain('前次快照  ' + earlier + '  [E3]');
  expect(note).toContain('本次快照  ' + stamp + '  [E1]');
  expect(note).toContain('差额  [E2]');
  await pair.getByRole('link', { name: '0.0025 %' }).click();
  await expect(page.getByRole('dialog')).toContainText('0.0025 %');
});

test('宏观修订明示两种方向和旧版来源，同一期修订不会虚构下一期', async ({ page }) => {
  await page.setViewportSize({ width: 360, height: 780 });
  const old = { ...completed().evidence[0], id: 'old', eventDate: '2026-09-01', observedAt: '2026-11-23T13:59:00Z',
    title: '美国失业率', unit: '%', kind: 'macro', detail: 'ALFRED 查询版本 2026-11-23。', value: 4.3, instruments: [] };
  const revised = { ...old, id: 'revised', value: 4.0, observedAt: stamp, detail: 'ALFRED 查询版本 2026-12-01。' };
  const current = { ...revised, id: 'current', value: 4.2, eventDate: '2026-10-01' };
  const change = (key: string, title: string, amount: number, a: string, b: string) => ({
    ...revised, id: key, title, kind: 'calculation', value: amount, unit: '个百分点',
    calculation: { formula: title + '的复算公式', inputEvidenceIds: [a, b] },
  });
  const revision = change('revision', '前值修订', -0.3, 'revised', 'old');
  const within = change('within', '同版相邻观测变化', 0.2, 'current', 'revised');
  const across = change('across', '跨报告净变化', -0.1, 'current', 'old');
  let samePeriod = false;
  await page.route(resource, route => {
    const base = samePeriod ? revised : current;
    const evidence = samePeriod ? [base, revision, old] : [base, revision, within, across, old, revised];
    const refs = samePeriod ? ['revision', 'old', 'revised'] : ['revision', 'within', 'across', 'old', 'revised', 'current'];
    const vintageDates = samePeriod ? ['2026-11-23', '2026-12-01'] : ['2026-11-23', '2026-12-01', '2026-12-01'];
    return route.fulfill({ json: { ...completed(), evidence,
      origin: { topic: 'UNRATE', reportId: 'macro', asOf: stamp, reason: '失业率', evidenceIds: [base.id],
        newEvidenceIds: [base.id] }, tracking: { verdict: 'initial', watch: 'macro' },
      reading: { headline: '核对历史读数', summary: [{ text: '同一统计期的读数被下调。', evidenceIds: [base.id, 'revision'] }],
        risks: [{ text: '旧版可能已经过修订。', evidenceIds: ['old'] }],
        nextChecks: [{ text: '跟进下一次披露。', evidenceIds: [base.id] }] },
      reviews: [{ round: 2, outcome: 'verified', detail: '已核对' }],
      steps: [{ tool: 'macro_revision', requestedBy: 'system', arguments: {}, round: 1, status: 'ok',
        output: { previousReportId: 'old/report', samePeriod, vintageDates }, durationMs: 4, evidenceIds: refs }],
    } });
  });
  await page.goto(url);
  const group = page.getByRole('group', { name: '宏观前值修订' });
  await expect(group.getByRole('link', { name: '查看旧版报告' })).toHaveAttribute('href', '/history/old%2Freport');
  await expect(group).toContainText('统计期 2026-09-01 · 查询版本 2026-11-23');
  await expect(group).toContainText('统计期 2026-10-01 · 查询版本 2026-12-01');
  for (const [ref, value] of [['within', '0.2'], ['across', '-0.1'], ['revision', '-0.3'], ['old', '4.3']]) {
    await expect(group.locator('a[href$="#evidence=' + ref + '"]')).toContainText(value);
  }
  await expect.poll(() => page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(360);
  const download = page.waitForEvent('download');
  await page.getByText('导出研究记录', { exact: true }).click();
  const note = await readFile(await (await download).path(), 'utf8');
  expect(note).toContain('旧版报告  old/report');
  expect(note).toContain('修订前值  统计期 2026-09-01  查询版本 2026-12-01  [E6]');
  expect(note).toContain('同版相邻观测变化  [E3]');
  expect(note).toContain('跨报告净变化  [E4]');
  await group.locator('a[href$="#evidence=old"]').click();
  await expect(page.getByRole('dialog')).toContainText('2026-11-23');
  samePeriod = true;
  await page.goto('/agents');
  await page.goto(url);
  await expect(group).toContainText('仅同一统计期的读数更新');
  await expect(group).not.toContainText('本期读数');
  await expect(group).not.toContainText('跨报告净变化');
});

test('外部数据核对分开显示取数时间、读数冲突和缺少第二来源', async ({ page }) => {
  await page.setViewportSize({ width: 360, height: 780 });
  const base = { reportId: 'test', primary: 'feed1', primaryValue: 112, unit: 'USD', alternate: 'feed2',
    alternateValue: 112, tolerance: 0.02, attempted: ['feed2'], checkedAt: stamp, sessionDate: '2026-12-01',
    gap: 'single_source', sessions: 61, comparedSessions: 18, divergentDates: [], reason: null };
  const automation = { policy: { revision: 1, paused: false }, state: 'watching', adminRequired: false,
    model: 'fixture', provider: 'local_model', active: 0, completed: 0, pending: 0, tracked: 3, needsAttention: 0,
    sourceChecks: [
      { ...base, topic: 'XNAS:MU', state: 'matched', gap: 'history', search: {
        query: 'MU historical daily closing price', strategy: 'datasets', searchedAt: stamp, indexes: ['datacite'],
        candidates: [
          { url: 'https://www.nasdaq.com/prices.csv', via: 'link', trust: 'publisher', result: 'matched',
            value: 112, digest: 'b'.repeat(64), format: 'csv' },
          { url: 'javascript:invalid', via: 'datacite', trust: 'unknown', result: 'blocked' },
        ],
      } },
      { ...base, topic: 'XNAS:WDC', state: 'conflict', alternateValue: 106, divergentDates: ['2026-12-01'] },
      { ...base, topic: 'XNAS:QQQ', state: 'unavailable', reason: 'denied', comparedSessions: 0, alternate: null, alternateValue: null },
    ] };
  await page.route(path + '?limit=40&compact=true', route => route.fulfill({ json: {
    compact: true, tasks: [], automation, metrics: { queued: 0, running: 0, completed: 0, concurrency: 1 },
  } }));
  await page.goto('/agents');
  const panel = page.getByRole('region', { name: '持续自主研究' });
  await panel.getByText('外部数据核对 · 1 项在容差内 · 1 项冲突 · 1 项仅单源').click();
  const rows = panel.getByRole('list', { name: '各主题数据核对结果' }).getByRole('listitem');
  await expect(rows.first()).toContainText('XNAS:WDC');
  await expect(rows.first()).toContainText('106 USD');
  await expect(rows.nth(1)).toContainText('上游拒绝访问');
  await expect(panel.getByText('原历史不足 · 补采连续 61 期')).toBeVisible();
  await panel.getByText(/联网检索 · 2 个候选页面/).click();
  const sources = panel.locator('.agent-web-sources');
  await expect(sources.getByRole('link')).toHaveCount(1);
  await expect(sources.getByRole('link')).toHaveAttribute('href', 'https://www.nasdaq.com/prices.csv');
  await expect(sources).toContainText('SHA-256 bbbbbbbbbbbb');
  await expect(panel.getByText('2026-12-01 · feed1')).toHaveCount(3);
  expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(360);
});
