import { expect, test } from '@playwright/test';
import type { IntegrationEdit, Integrations } from '../src/research/contract';

const endpoint = '**/api/v1/research/settings/integrations';

test('lists every editable environment option and persists model edits with the demo backend', async ({ page }) => {
  const response = await page.request.get('/api/v1/research/settings/integrations');
  const { fields }: Integrations = await response.json();
  await page.goto('/settings?section=deployment');
  for (const { env } of Object.values(fields).filter(field => field.env)) {
    await expect(page.getByText(env, { exact: true })).toHaveCount(1);
  }
  await page.getByRole('link', { name: /OpenAI 模型名/ }).click();
  const input = page.getByLabel('OpenAI 模型名', { exact: true });
  const save = page.getByRole('button', { name: '保存配置' });
  await input.fill('model-fixture');
  await save.click();
  await expect(page.getByText('配置已保存。')).toBeVisible();
  await page.reload();
  await expect(input).toHaveValue('model-fixture');
  await page.getByRole('button', { name: '清除OpenAI 模型名' }).click();
  await save.click();
  await expect(input).toHaveValue('gpt-4.1-mini');
});

test('separates feature switches from deployment variables on mobile', async ({ page }) => {
  await page.setViewportSize({ width: 320, height: 750 });
  await page.goto('/settings?section=features');
  const nav = page.getByRole('navigation', { name: '设置分类' });
  for (const name of ['后台自动研究', '主动预警', 'Claude 研究', '公司自动研究', '扩展美股目录', '加密衍生品']) {
    await expect(page.getByRole('combobox', { name, exact: true })).toBeEnabled();
  }
  await nav.getByRole('link', { name: '部署环境' }).click();
  await expect(page.getByText('RICHMAN_API_TARGET', { exact: true })).toBeVisible();
  await expect(page.getByText('RICHMAN_CRYPTO_VENDORS', { exact: true })).toBeVisible();
  await expect(page.getByText(/^RICHMAN_(RESEARCH_AUTO|EQUITY_DIRECTORY|RESEARCH_DERIVATIVES|CRYPTO_SOURCES|STOCKS_API_TARGET)$/)).toHaveCount(0);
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
  await page.getByLabel('AIHOT 实例地址').fill('http://localhost:3000');
  await input.fill('invalid JSON');
  await save.click();
  await expect(input).toHaveAttribute('aria-invalid', 'true');
  await expect(input).toHaveValue('invalid JSON');
  const queries = '{"XNAS:MU":"Micron"}';
  await input.fill(queries);
  await save.click();
  await expect(page.getByText(/其他页面已更新配置/)).toBeVisible();
  await expect(input).toHaveValue(queries);
  await save.click();
  await expect(page.getByText('配置已保存。')).toBeVisible();
  expect(writes[2]).toEqual({ revision: 'updated', changes: { aihotUrl: 'http://localhost:3000', aihotQueries: queries } });
});
