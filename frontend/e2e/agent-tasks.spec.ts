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
  await page.route(path + '?limit=40', route => {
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
