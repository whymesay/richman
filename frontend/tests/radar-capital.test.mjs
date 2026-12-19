import assert from 'node:assert/strict';
import { after, test } from 'node:test';
import { fileURLToPath } from 'node:url';
import { createServer } from 'vite';

const server = await createServer({
  root: fileURLToPath(new URL('../', import.meta.url)),
  server: { middlewareMode: true, hmr: false, watch: null, ws: false },
  optimizeDeps: { noDiscovery: true },
});
after(() => server.close());
const { positionShift, breakdown } = await server.ssrLoadModule('/src/research/signals/capitalBreakdown.ts');

test('net short contraction stays short even when the change is positive', () => {
  assert.equal(positionShift(-8, -6), '净空收窄');
  assert.equal(positionShift(-8, 6), '转为净多');
  assert.equal(positionShift(10, 0), '净仓归零');
  assert.equal(positionShift(10, -8), '转为净空');
  const facts = ['未平仓量', '杠杆资金净持仓', '杠杆资金净持仓变化', '资管机构净持仓', '资管机构净持仓变化']
    .map((label, i) => ({ label: '合约 · ' + label, date: '2026-11-10', value: [100, -6, 4, 8, -2][i],
      start: label.endsWith('变化') ? '2026-11-03' : null, source: 'cftc:13874A', unit: '张' }));
  const check = () => breakdown({ focus: 'positions', facts });
  assert.match(check().note, /净空收窄.*反向变化/);
  assert.deepEqual(check().items[0], { name: '杠杆资金', left: -10, right: -6, refs: [2, 3] });
  facts[4].start = '2026-10-27';
  assert.equal(check(), null);
});

test('balance sheet attribution reconciles with the reserve change and rejects broken periods', () => {
  const facts = ['联储总资产', '银行准备金', '财政部一般账户', '逆回购协议总额', '联储券净额', '其余负债及资本']
    .map((label, i) => ({ label: label + '变化', date: '2026-11-11', start: '2026-11-04', unit: '百万美元',
      value: [200, -500, 700, 250, -100, -150][i] }));
  const check = () => breakdown({ focus: 'reserves', facts });
  assert.equal(check().items[1].right, -7);
  facts[1].value = -450;
  assert.equal(check(), null);
  facts[1].value = -500;
  facts[0].start = '2026-10-14';
  assert.equal(check(), null);
});

test('TIC removes the current month before computing the previous two month mean', () => {
  const facts = ['美国中长期国债', '美国机构债', '美国公司及其他债券', '美国股票', '美国长期证券合计']
    .flatMap(label => [false, true].map(total => ({ source: 'treasury_tic', date: '2026-01-01',
      unit: '百万美元', start: total ? '2025-11-01' : null,
      label: label + ' · ' + (total ? '近三月' : '') + '境外净买入', value: total ? 200 : -100 })));
  const check = () => breakdown({ focus: 'flows', facts });
  assert.equal(check().items[0].left, 1.5);
  assert.equal(check().items[0].right, -1);
  facts[1].start = '2025-12-01';
  assert.equal(check(), null);
});

test('ETF keeps seasonally adjusted annual rates in their own unit and requires adjacent quarters', () => {
  const facts = ['ETF 份额净发行', '债务证券净取得', '公司股票净取得', '货币市场基金净取得', '其他资产净取得']
    .flatMap(label => [true, false].map(curr => ({ label, source: 'fed_z1_etf', basis: '季调年率', unit: '十亿美元',
      start: curr ? '2026-07-01' : '2026-04-01', date: curr ? '2026-09-30' : '2026-06-30',
      value: curr ? 100 : 130, filed: '2026-12-10' })));
  const check = () => breakdown({ focus: 'etf', facts });
  assert.match(check().note, /股票净取得变化 -30/);
  facts[1].date = '2026-03-31';
  assert.equal(check(), null);
});
