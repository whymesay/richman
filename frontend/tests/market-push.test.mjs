import assert from 'node:assert/strict';
import { readFile } from 'node:fs/promises';
import { test } from 'node:test';
import { runInNewContext } from 'node:vm';

const source = await readFile(new URL('../public/autopilot-sw.js', import.meta.url), 'utf8');
const origin = 'https://richman.example';

async function simulate(payload) {
  const events = {};
  let shown, opened, pending;
  const self = {
    location: { origin },
    addEventListener: (name, handler) => { events[name] = handler; },
    registration: { showNotification: async (title, options) => { shown = { title, ...options }; } },
    clients: { matchAll: async () => [], openWindow: async target => { opened = target; } },
  };
  runInNewContext(source, { self, URL, Request: class {} });
  const waitUntil = work => { pending = work; };
  events.push({ data: { json: () => payload }, waitUntil });
  await pending;
  events.notificationclick({ notification: { ...shown, close() {} }, waitUntil });
  await pending;
  return { shown, opened };
}

test('市场通知使用独立标签，点开回到对应合约或测试入口', async () => {
  const url = '/prediction-markets/0x' + 'b'.repeat(64);
  const hit = await simulate({ kind: 'probability_move', url, notificationId: 'one', title: '异动', body: '上涨' });
  assert.equal(hit.shown.tag, 'richman-market-one');
  assert.equal(hit.shown.body, '上涨');
  assert.equal(hit.opened, origin + url);
  assert.equal((await simulate({ kind: 'market_test', url: '/alerts' })).opened, origin + '/alerts');
});

test('自动驾驶仍回到原页面，通知不能打开外部网址', async () => {
  for (const url of ['/autopilot', '//elsewhere.example', 'https://elsewhere.example', '/prediction-markets/bad']) {
    const hit = await simulate({ url, notificationId: 'one' });
    assert.equal(hit.shown.tag, 'richman-autopilot-one');
    assert.equal(hit.opened, origin + '/autopilot');
  }
});

test('大额成交按命中记录分别通知并回到合约', async () => {
  const url = '/prediction-markets/0x' + 'c'.repeat(64);
  const result = await simulate({ kind: 'large_trade', notificationId: 'fill', url, title: '大额交易', body: '主动买入' });
  assert.equal(result.shown.tag, 'richman-market-fill');
  assert.equal(result.opened, origin + url);
});

test('共识提醒保留市场标签与合约链接', async () => {
  const url = '/prediction-markets/0x' + 'd'.repeat(64);
  const result = await simulate({ kind: 'wallet_consensus', notificationId: 'group', url, title: '聪明钱共识', body: '2 个钱包' });
  assert.equal(result.shown.tag, 'richman-market-group');
  assert.equal(result.opened, origin + url);
});
