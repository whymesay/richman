import { expect, test } from '@playwright/test';
import type { IntegrationEdit, Integrations } from '../src/research/contract';

const endpoint = '**/api/v1/research/settings/integrations';

test('模型设置只读列出报告回退原因，显式测试才发送样例，刷新失败保留草稿', async ({ page }) => {
  await page.setViewportSize({ width: 320, height: 735 });
  const settings = await (await page.request.get('/api/v1/research/settings')).json();
  await page.route('**/api/v1/research/settings', route => route.fulfill({ json: { ...settings, localModel: 'fixture' } }));
  let failed = false;
  const model = 'sample-gateway/' + 'm'.repeat(92);
  await page.route('**/api/v1/research/history?limit=5', route => failed ? route.fulfill({ status: 503 }) :
    route.fulfill({ json: ['timeout', 'invalid_citations', 'ok', 'not_configured', 'busy'].map((status, i) => ({
      id: 'task:' + i, createdAt: '2026-12-21T15:02:10Z', period: 'intraday', method: status === 'ok' ? 'local_model' : 'rules',
      modelDiagnostic: { status, model: status === 'not_configured' ? null : model, httpStatus: null,
        cooldown: status === 'busy' ? { reason: 'rate_limit', until: '2026-12-22T09:00:15Z' } : undefined },
    })) }));
  let probes = 0;
  await page.route('**/api/v1/research/settings/model-test', route => {
    probes++;
    return route.fulfill({ json: { status: 'ok', model: 'fixture', httpStatus: null } });
  });
  await page.goto('/settings?section=models');
  await page.getByText('最近 5 份报告 · 1 份采用模型 · 1 次超时').click();
  const history = page.locator('.model-history');
  await expect(history).toContainText('研究模型请求超时');
  await expect(history).toContainText('研究模型引用无效');
  await expect(history).toContainText('模型服务限流');
  await expect(history).toContainText('2026-12-22 09:00:15 UTC');
  await expect(history).not.toContainText('正在处理另一项请求');
  await expect(history.locator('a').first()).toHaveAttribute('href', '/history/task%3A0');
  await expect(page.getByText(/对应 max_tokens/)).toBeVisible();
  expect(await page.evaluate(() => document.documentElement.scrollWidth - innerWidth)).toBeLessThanOrEqual(0);
  expect(probes).toBe(0);
  await page.getByRole('button', { name: '测试连接与输出' }).click();
  await expect(page.getByText(/样例测试往返耗时 .* 秒/)).toBeVisible();
  const input = page.getByLabel('请求超时（秒）');
  await input.fill('37');
  failed = true;
  await page.evaluate(() => window.dispatchEvent(new Event('online')));
  await expect(page.getByText(/报告生成记录.*失败/)).toBeVisible();
  await expect(history).toContainText('研究模型请求超时');
  await expect(input).toHaveValue('37');
  expect(probes).toBe(1);
});

test('lists every editable environment option and persists model edits with the demo backend', async ({ page }) => {
  const response = await page.request.get('/api/v1/research/settings/integrations');
  const { fields }: Integrations = await response.json();
  await page.goto('/settings?section=deployment');
  for (const { env } of Object.values(fields).filter(field => field.env)) {
    await expect(page.getByText(env, { exact: true })).toHaveCount(1);
  }
  await page.getByRole('link', { name: /OpenAI 模型名/ }).click();
  const input = page.getByLabel('OpenAI 模型名', { exact: true });
  const tokens = page.getByLabel('生成上限（Token）', { exact: true });
  const review = page.getByLabel('自主研究复核模型', { exact: true });
  await expect(review).toHaveAttribute('placeholder', '留空时沿用研究模型');
  await review.fill('fixture/reviewer');
  const save = page.getByRole('button', { name: '保存配置' });
  await expect(tokens).toHaveValue('');
  await expect(tokens).toHaveAttribute('placeholder', '默认不限');
  await tokens.fill('4096');
  await input.fill('model-fixture');
  await save.click();
  await expect(page.getByText('配置已保存。')).toBeVisible();
  await page.reload();
  await expect(input).toHaveValue('model-fixture');
  await expect(tokens).toHaveValue('4096');
  await expect(review).toHaveValue('fixture/reviewer');
  await review.fill('');
  await tokens.fill('');
  await page.getByRole('button', { name: '清除OpenAI 模型名' }).click();
  await save.click();
  await expect(input).toHaveValue('gpt-4.1-mini');
  await page.reload();
  await expect(tokens).toHaveValue('');
  const restored: Integrations = await (await page.request.get('/api/v1/research/settings/integrations')).json();
  await expect(review).toHaveValue('');
  expect(restored.fields.localModelReviewer).toMatchObject({ source: 'default', value: null });
  expect(restored.fields.localModelMaxTokens).toMatchObject({ source: 'default', value: null });
});

test('separates feature switches from deployment variables on mobile', async ({ page }) => {
  await page.setViewportSize({ width: 320, height: 750 });
  await page.goto('/settings?section=features');
  const nav = page.getByRole('navigation', { name: '设置分类' });
  for (const name of ['后台自动研究', '最新价提醒', '主动预警', 'AIHOT 官方订阅', 'Claude 研究', '公司自动研究', '扩展美股目录', '加密衍生品']) {
    await expect(page.getByRole('combobox', { name, exact: true })).toBeEnabled();
  }
  await expect(page.getByText('重启后端后生效')).toHaveCount(0);
  const control = page.getByRole('combobox', { name: '主动预警', exact: true });
  const before = await control.inputValue();
  await control.selectOption(before === '1' ? '0' : '1');
  await expect(page.getByText('1 项修改未保存')).toBeInViewport();
  const save = page.getByRole('button', { name: '保存配置' });
  await expect(save).toBeInViewport({ ratio: 1 });
  const rect = (await save.boundingBox())!;
  const shortcuts = (await page.getByRole('navigation', { name: '快捷导航' }).boundingBox())!;
  expect(rect.y + rect.height).toBeLessThan(shortcuts.y);
  await page.getByRole('button', { name: '撤销修改' }).click();
  await expect(control).toHaveValue(before);
  await expect(save).toBeDisabled();
  await nav.getByRole('link', { name: '部署环境' }).click();
  await expect(page.getByText('RICHMAN_API_TARGET', { exact: true })).toBeVisible();
  await expect(page.getByText('RICHMAN_CRYPTO_VENDORS', { exact: true })).toBeVisible();
  await expect(page.getByText(/^RICHMAN_(AIHOT_URL|AIHOT_QUERIES|AIHOT_ENABLED|RESEARCH_AUTO|EQUITY_DIRECTORY|RESEARCH_DERIVATIVES|CRYPTO_SOURCES|STOCKS_API_TARGET)$/)).toHaveCount(0);
  const search = page.getByRole('searchbox', { name: '查找环境变量' });
  await search.fill('mcp_local');
  await expect(page.getByText('RICHMAN_MCP_LOCAL_DATA')).toBeVisible();
  await search.fill('OPENAI_MODEL');
  await page.getByRole('link', { name: /OpenAI 模型名/ }).click();
  await expect(page.getByLabel('OpenAI 模型名')).toHaveValue('gpt-4.1-mini');
  await expect(page.getByRole('button', { name: '保存配置' })).toBeDisabled();
  await nav.getByRole('link', { name: '数据源优先级' }).click();
  await expect(page.getByRole('region', { name: '数据源优先级' })).toContainText('公司披露');
  await expect(page.getByRole('region', { name: '数据源优先级' })).toContainText('预测市场顺序重启后端后生效');
  await expect(page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).resolves.toBe(true);
});

test('only submits changed fields and requires explicit removal of masked notification addresses', async ({ page }) => {
  const writes: IntegrationEdit[] = [];
  let config: Integrations;
  await page.route(endpoint, async route => {
    if (route.request().method() === 'GET') {
      if (!config) config = await (await route.fetch()).json();
      return route.fulfill({ json: config });
    }
    const edit: IntegrationEdit = route.request().postDataJSON();
    expect(edit.revision).toBe(config.revision);
    writes.push(edit);
    config.revision = 'revision-' + writes.length;
    for (const [key, value] of Object.entries(edit.changes)) {
      const field = config.fields[key];
      field.source = value ? 'settings' : 'default';
      field.value = field.secret ? null : value;
    }
    await route.fulfill({ status: 204 });
  });
  await page.goto('/settings?section=notifications');
  const input = page.getByLabel('研究任务通知地址', { exact: true });
  const save = page.getByRole('button', { name: '保存配置' });
  const fixture = 'feishu://fixture-only';
  await expect(input).toHaveAttribute('type', 'password');
  await input.fill(fixture);
  await save.click();
  await expect(input).toHaveValue('');
  await expect(page.getByText('配置已保存。')).toBeVisible();
  await expect(page.locator('body')).not.toContainText(fixture);
  expect(page.url()).not.toContain(fixture);
  await page.getByLabel('报告访问地址').fill('http://localhost:5181');
  await save.click();
  await expect(save).toBeDisabled();
  await page.getByRole('button', { name: '清除研究任务通知地址', exact: true }).click();
  await save.click();
  await expect(input).toHaveAttribute('placeholder', '尚未配置');
  expect(writes.map(edit => edit.changes)).toEqual([
    { researchNotificationUrls: fixture }, { researchAppUrl: 'http://localhost:5181' }, { researchNotificationUrls: null },
  ]);
});

test('preserves drafts after a field error and a stale revision', async ({ page }) => {
  const writes: IntegrationEdit[] = [];
  await page.route(endpoint, async route => {
    if (route.request().method() === 'GET') {
      const response = await route.fetch();
      const config = await response.json();
      config.revision = writes.length >= 2 ? 'updated' : 'initial';
      return route.fulfill({ response, json: config });
    }
    writes.push(route.request().postDataJSON());
    if (writes.length === 1) return route.fulfill({ status: 422, json: { detail: 'invalid_aihotQueries' } });
    if (writes.length === 2) return route.fulfill({ status: 409, json: { detail: 'integrations_changed' } });
    await route.fulfill({ status: 204 });
  });
  await page.goto('/settings?section=news');
  const input = page.getByLabel('AIHOT 查询词', { exact: true });
  const save = page.getByRole('button', { name: '保存配置' });
  await expect(page.getByLabel('AIHOT 实例地址')).toHaveCount(0);
  await input.fill('invalid JSON');
  await save.click();
  await expect(input).toHaveAttribute('aria-invalid', 'true');
  await expect(input).toBeFocused();
  await expect(page.getByRole('alert').filter({ hasText: '请检查「AIHOT 查询词」。' })).toBeInViewport();
  await expect(input).toHaveValue('invalid JSON');
  const queries = '{"XNAS:MU":"Micron"}';
  await input.fill(queries);
  await save.click();
  await expect(page.getByText(/其他页面已更新配置/)).toBeVisible();
  await expect(input).toHaveValue(queries);
  await save.click();
  await expect(page.getByText('配置已保存。')).toBeVisible();
  expect(writes[2]).toEqual({ revision: 'updated', changes: { aihotQueries: queries } });
});

test('saves the built-in AIHOT switch without enabling live requests in demo', async ({ page }) => {
  await page.setViewportSize({ width: 320, height: 690 });
  await page.goto('/settings?section=features');
  const control = page.getByRole('combobox', { name: 'AIHOT 官方订阅', exact: true });
  const save = page.getByRole('button', { name: '保存配置' });
  await expect(control).toHaveValue('0');
  await control.selectOption('1');
  await expect(page.getByText(/AIHOT 官方订阅暂不采集/)).toBeVisible();
  const radarSwitch = page.getByRole('combobox', { name: '主动预警', exact: true });
  await radarSwitch.selectOption('1');
  await expect(page.getByText(/AIHOT 官方订阅暂不采集/)).toHaveCount(0);
  await radarSwitch.selectOption('0');
  await save.click();
  await expect(page.getByText('配置已保存。')).toBeInViewport({ ratio: 1 });
  const result = (await page.locator('.integration-result').boundingBox())!;
  const footer = (await page.getByRole('navigation', { name: '快捷导航' }).boundingBox())!;
  expect(result.y + result.height).toBeLessThan(footer.y);
  await page.getByRole('button', { name: '关闭配置提示' }).click();
  await expect(page.getByText('配置已保存。')).toHaveCount(0);
  await page.reload();
  await expect(control).toHaveValue('1');
  const radar = await page.request.get('/api/v1/research/radar');
  expect(await radar.json()).toMatchObject({ demo: true, aihotEnabled: false });
  await page.getByRole('button', { name: '清除AIHOT 官方订阅' }).click();
  await save.click();
  await expect(control).toHaveValue('0');
});
