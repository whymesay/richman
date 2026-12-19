import type { Packet, PublicFact } from '../claude/contract';

interface Item {
  name: string;
  left: number;
  right: number;
  refs: number[];
}

export interface Breakdown {
  title: string;
  basis: string;
  columns: [string, string];
  items: Item[];
  note: string;
}

const counts = new Intl.NumberFormat('zh-CN');
const signed = new Intl.NumberFormat('zh-CN', { signDisplay: 'exceptZero', maximumFractionDigits: 2 });
const day = 86_400_000;

export function positionShift(before: number, after: number): string {
  if (after === before) return '净仓未变';
  if (after === 0) return '净仓归零';
  if (before <= 0 && after > 0) return '转为净多';
  if (before >= 0 && after < 0) return '转为净空';
  const side = after > 0 ? '净多' : '净空';
  return side + (Math.abs(after) > Math.abs(before) ? '扩大' : '收窄');
}

type Row = PublicFact & { ref: number };

function unique(rows: Row[], label: string) {
  const matches = rows.filter(row => row.label === label);
  return matches.length === 1 ? matches[0] : undefined;
}

function positions(rows: Row[], turn = false): Breakdown | null {
  const suffix = ' · 杠杆资金净持仓变化';
  const changes = rows.filter(r => r.label.endsWith(suffix));
  const candidates = changes.flatMap(move => {
    if (move.unit !== '张' || !move.source.startsWith('cftc:') || !move.start || move.start >= move.date) return [];
    const group = rows.filter(r => r.source === move.source && r.date === move.date && r.unit === '张');
    const name = move.label.slice(0, -suffix.length);
    const open = unique(group, name + ' · 未平仓量');
    if (!open || open.value <= 0 || !Number.isSafeInteger(open.value)) return [];
    const items: Item[] = [];
    for (const role of ['杠杆资金', '资管机构']) {
      const end = unique(group, name + ' · ' + role + '净持仓');
      const delta = unique(group, name + ' · ' + role + '净持仓变化');
      if (!end || !delta || delta.start !== move.start || !Number.isSafeInteger(end.value)
        || !Number.isSafeInteger(delta.value) || Math.abs(end.value) > open.value) return [];
      const left = end.value - delta.value;
      items.push({ name: role, left, right: end.value, refs: [end.ref, delta.ref] });
    }
    return [{ items, name, start: move.start, date: move.date, rank: Math.abs(move.value) / open.value,
      oi: open.value, ref: open.ref }];
  });
  if (candidates.length !== changes.length) return null;
  const main = candidates.sort((a, b) => b.rank - a.rank)[0];
  if (!main || (!turn && main.rank < .025) || candidates[1]?.rank === main.rank) return null;
  const [lev, mgr] = main.items;
  const sign = (lev.right - lev.left) * (mgr.right - mgr.left);
  const alignment = sign > 0 ? '两类净仓同向变化' : sign < 0 ? '两类净仓反向变化' : '其中一类净仓未变';
  return {
    title: main.name + ' · 净仓方向',
    basis: main.start + ' 至 ' + main.date + ' · 张 · 正多负空',
    columns: ['上期净仓', '本期净仓'], items: main.items,
    note: '杠杆资金' + positionShift(lev.left, lev.right) + '，资管机构' + positionShift(mgr.left, mgr.right)
      + '。' + alignment + '。本期未平仓量 ' + counts.format(main.oi) + ' 张（E' + main.ref
      + '）。上期净仓由本期减变化量还原，仅凭净值无法区分开仓与平仓。',
  };
}

function flows(rows: Row[]): Breakdown | null {
  const end = rows[0]?.date;
  if (!end || !/^\d{4}-\d\d-01$/.test(end)) return null;
  const period = new Date(end);
  period.setUTCMonth(period.getUTCMonth() - 2);
  if (!Number.isFinite(period.valueOf())) return null;
  const start = period.toISOString().slice(0, 10);
  const group = rows.filter(r => r.source === 'treasury_tic' && r.unit === '百万美元' && r.date === end);
  const items: Item[] = [];
  for (const [label, name] of [
    ['美国中长期国债', '国债'], ['美国机构债', '机构债'], ['美国公司及其他债券', '公司及其他债券'],
    ['美国股票', '股票'], ['美国长期证券合计', '合计'],
  ]) {
    const latest = unique(group, label + ' · 境外净买入');
    const total = unique(group, label + ' · 近三月境外净买入');
    if (!latest || latest.start || !total || total.start !== start) return null;
    items.push({ name, left: (total.value - latest.value) / 200, right: latest.value / 100, refs: [latest.ref, total.ref] });
  }
  const peak = items.slice(0, 4).sort((a, b) => Math.abs(b.right - b.left) - Math.abs(a.right - a.left))[0];
  return {
    title: '境外净买入 · 剔除重叠月份', columns: ['前两月均值', '当月'], items,
    basis: start.slice(0, 7) + ' 至 ' + end.slice(0, 7) + ' · 亿美元',
    note: peak.name + '相对前两月均值变化最大，差额 ' + signed.format(peak.right - peak.left)
      + ' 亿美元。前两月均值用近三个月合计减当月再除以二，不含估值变化。',
  };
}

function etf(rows: Row[]): Breakdown | null {
  const group = rows.filter(r => r.source === 'fed_z1_etf' && r.unit === '十亿美元' && r.basis.includes('季调年率'));
  const periods = group.filter(r => r.label === 'ETF 份额净发行').sort((a, b) => b.date.localeCompare(a.date));
  const [end, prev] = periods;
  if (!end?.start || !prev || Date.parse(end.start) - Date.parse(prev.date) !== day) return null;
  const items: Item[] = [];
  for (const [label, name] of [
    ['公司股票净取得', '公司股票'], ['债务证券净取得', '债务证券'],
    ['货币市场基金净取得', '货币基金'], ['其他资产净取得', '其他资产'], ['ETF 份额净发行', '份额净发行'],
  ]) {
    const a = unique(group.filter(r => r.date === prev.date), label);
    const b = unique(group.filter(r => r.date === end.date), label);
    if (!a || !b || a.start !== prev.start || b.start !== end.start || a.filed !== b.filed) return null;
    items.push({ name, left: a.value, right: b.value, refs: [a.ref, b.ref] });
  }
  const change = (row: Item) => signed.format(row.right - row.left);
  return {
    title: 'ETF · 净发行与资产净取得', basis: prev.date + ' 至 ' + end.date + ' · 十亿美元 · 季调年率',
    columns: ['上季年率', '本季年率'], items,
    note: '股票净取得变化 ' + change(items[0]) + '，债务证券变化 ' + change(items[1])
      + '。正数表示净取得或净发行。年率变化不能直接当作单季现金流。',
  };
}

function reserves(rows: Row[]): Breakdown | null {
  const week = rows.filter(r => r.unit === '百万美元' && r.start && Date.parse(r.date) - Date.parse(r.start) === 7 * day);
  const delta = unique(week, '银行准备金变化');
  if (!delta) return null;
  let sum = 0;
  const items: Item[] = [];
  for (const [label, name] of [
    ['联储总资产', '总资产'], ['财政部一般账户', '财政账户'], ['逆回购协议总额', '逆回购'],
    ['联储券净额', '联储券'], ['其余负债及资本', '其余负债及资本'],
  ]) {
    const item = unique(week, label + '变化');
    if (!item || item.start !== delta.start || item.date !== delta.date) return null;
    const effect = name === '总资产' ? item.value : -item.value;
    sum += effect;
    items.push({ name, left: item.value / 100, right: effect / 100, refs: [item.ref] });
  }
  if (sum !== delta.value) return null;
  const driver = items.reduce((a, b) => Math.abs(b.right) > Math.abs(a.right) ? b : a);
  return {
    title: '准备金周变化拆解', basis: delta.start + ' 至 ' + delta.date + ' · 亿美元',
    columns: ['余额变动', '对准备金影响'], items,
    note: '影响合计 ' + signed.format(sum / 100) + ' 亿美元，与准备金变化（E' + delta.ref
      + '）一致。最大分项为' + driver.name + '。负债及资本变动取反，其余项按余额倒算。这是会计分解，无法确定资金用途。',
  };
}

export function breakdown(packet: Packet) {
  const rows = packet.facts.map((f, i) => ({ ...f, ref: i + 1 }));
  if (!rows.every(r => Number.isFinite(r.value))) return null;
  switch (packet.focus) {
    case 'positionTurn': return rows.length === 14 ? positions(rows.slice(0, 7), true) : null;
    case 'positions': return positions(rows);
    case 'reserves': return reserves(rows);
    case 'flows': return flows(rows);
    case 'etf': return etf(rows);
    default: return null;
  }
}
