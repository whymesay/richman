import { randomUUID } from 'node:crypto';
import { expect, test } from '@playwright/test';
import type { WorkspaceResult } from '../src/research/contract';

test('finds a saved answer, reopens its original citation and removes it from favorites', async ({ page }) => {
  const keyword = `归档回查${randomUUID().slice(0, 8)}`;
  const question = `QQQ 和 BTC/USD 最近 15 天的日收益相关性如何？${keyword}`;
  const submissions: string[] = [];
  page.on('request', (request) => {
    if (request.method() === 'POST' && request.url().endsWith('/api/v1/research/workspace')) {
      submissions.push(request.postDataJSON().question);
    }
  });
  const main = page.getByRole('main');
  await page.goto('/workspace');
  await main.getByRole('textbox', { name: '研究问题' }).fill(question);
  const submitted = page.waitForResponse((response) =>
    response.request().method() === 'POST' && response.url().endsWith('/api/v1/research/workspace'));
  await main.getByRole('button', { name: '开始研究' }).click();
  const answer: WorkspaceResult = await (await submitted).json();
  const answerPath = `/workspace/${answer.id}`;
  await expect(page).toHaveURL((url) => url.pathname === answerPath);
  await expect(main.getByRole('paragraph').filter({ hasText: question })).toHaveText(question);
  const evidence = answer.evidence.find((item) => item.kind === 'calculation')!;
  expect(evidence).toBeDefined();
  const citation = main.getByRole('link', { name: `证据 1 · ${evidence.title}`, exact: true }).first();
  await expect(citation).toHaveAttribute('href', `${answerPath}#evidence=${encodeURIComponent(evidence.id)}`);

  await page.goto('/workspace');
  await expect(main.getByRole('heading', { name: '最近问答' })).toBeVisible();
  const link = main.getByRole('link', { name: question, exact: true });
  await expect(link).toHaveAttribute('href', answerPath);
  const favorite = main.getByRole('button', { name: `收藏 · ${question}`, exact: true });
  const unfavorite = main.getByRole('button', { name: `取消收藏 · ${question}`, exact: true });
  await expect(favorite).toHaveAttribute('aria-pressed', 'false');
  await favorite.click();
  await expect(unfavorite).toHaveAttribute('aria-pressed', 'true');
  await main.getByRole('link', { name: '查看全部问答' }).click();
  await expect(main.getByRole('heading', { name: 'AI 研究历史', exact: true })).toBeVisible();
  const search = main.getByRole('searchbox', { name: '搜索问答' });
  const favorites = main.getByRole('checkbox', { name: '只看收藏' });
  await search.fill(keyword);
  await favorites.check();
  await main.getByRole('button', { name: '搜索', exact: true }).click();
  await expect(page).toHaveURL((url) => url.pathname === '/workspace/history' &&
    url.searchParams.get('q') === keyword && url.searchParams.get('favorites') === 'true');
  const filteredHistory = page.url();
  await page.reload();
  await expect(search).toHaveValue(keyword);
  await expect(favorites).toBeChecked();
  await expect(main.getByRole('heading', { name: '我的收藏' })).toBeVisible();
  await expect(link).toHaveAttribute('href', answerPath);
  await expect(unfavorite).toHaveAttribute('aria-pressed', 'true');

  await link.click();
  await expect(page).toHaveURL((url) => url.pathname === answerPath);
  await citation.click();
  const drawer = page.getByRole('dialog', { name: '引用证据' });
  await expect(drawer).toContainText(evidence.title);
  const reopened = page.waitForResponse((response) => response.url().endsWith(`/api/v1/research${answerPath}`));
  await page.reload();
  expect(await (await reopened).json()).toEqual(answer);
  await expect(drawer).toContainText(evidence.title);
  await expect(drawer).toContainText(evidence.detail!);
  await drawer.getByRole('button', { name: '返回问答' }).click();
  await expect(drawer).toBeHidden();
  await main.getByRole('link', { name: 'AI 研究历史', exact: true }).click();
  await expect(page).toHaveURL(filteredHistory);
  await unfavorite.click();
  await expect(main.getByText('没有匹配的问答', { exact: true })).toBeVisible();
  await expect(link).toHaveCount(0);
  await page.reload();
  await expect(main.getByText('没有匹配的问答', { exact: true })).toBeVisible();
  await favorites.uncheck();
  await main.getByRole('button', { name: '搜索', exact: true }).click();
  await expect(favorite).toHaveAttribute('aria-pressed', 'false');
  await expect(link).toHaveAttribute('href', answerPath);
  expect(submissions).toEqual([question]);
});
