import { createContext, useContext } from 'react';
import { ArrowUpRight, Plus } from 'lucide-react';
import { project } from './valuation';
import { safeSourceUrl } from '../../shared/display';
import type { Company, Data, Draft, Entry, Filing, Valuation } from './contract';

export const names = {
  profile: '公司档案', rationale: '投资逻辑', commitment: '管理层承诺', event: '重大事件', statement: '财报',
  link: '公司关系', valuation: '估值情景', review: '持仓复盘', memo: '研究记忆',
};
export const statuses = { watch: '待验证', supported: '得到支持', challenged: '受到挑战', invalidated: '已失效' };
export const outcomes = { pending: '待核验', met: '已兑现', partial: '部分兑现', missed: '未兑现', withdrawn: '已撤回' };
export const categories = { product: '产品', strategy: '战略', regulation: '监管', management: '管理层', earnings: '财报', other: '其他' };
export const relations = { peer: '竞争对手', supplier: '上游供应商', customer: '下游客户' };
export const directions = { positive: '有利', negative: '不利', uncertain: '影响待定' };
export const periods = { quarter: '单季', annual: '全年' };
export const sources = { demo: '样例', manual: '个人录入', yahoo: 'Yahoo Finance', issuer: '发行方', sec: 'SEC' };
export const amounts = { revenue: '营业收入', gross: '毛利润', operating: '营业利润', net: '净利润', cash: '经营现金流',
  capex: '购置固定资产支出', eps: '稀释 EPS（美元）', assets: '总资产', liabilities: '总负债' };
export const cases = ['保守', '基准', '乐观'];
export const offset = (day: string, days: number) => new Date(Date.parse(day) + days * 86400000).toISOString().slice(0, 10);
export const days = (later: string, earlier: string) => (Date.parse(later) - Date.parse(earlier)) / 86400000;
// Reuse formatters for each statement column. Decide the sign after rounding
// so two equivalent ratios cannot produce a spurious "+0" or "-0" gap.
const formats = new Map<number, Intl.NumberFormat>();
function figure(n: number | undefined | null, suffix: string, digits: number, signed: boolean) {
  if (n == null || !Number.isFinite(n)) return '—';
  const precision = digits === 2 && Math.abs(n) < .005 ? 4 : digits;
  let formatter = formats.get(precision);
  if (!formatter) {
    formatter = new Intl.NumberFormat('zh-CN', { maximumFractionDigits: precision, signDisplay: 'exceptZero' });
    formats.set(precision, formatter);
  }
  const value = formatter.format(n);
  return (signed ? value : value.replace(/^\+/, '')) + suffix;
}
export const fmt = (n?: number | null, suffix = '', digits = 2) => figure(n, suffix, digits, false);
export const delta = (n: number | null, suffix = '%') => figure(n, suffix, 2, true);
export function series(rows: Filing[], period: Filing['period']) {
  const seen = new Set<string>();
  return rows.filter(r => r.period === period && !seen.has(r.end) && seen.add(r.end));
}
export function previous(rows: Filing[], current?: Filing) {
  if (!current) return;
  const matched = rows.filter(r => r.period === current.period && current.source === r.source && current.revenueBasis === r.revenueBasis &&
    days(current.end, r.end) >= 350 && days(current.end, r.end) <= 380 &&
    (!current.start || !r.start || Math.abs(days(current.end, current.start) - days(r.end, r.start)) <= 7));
  return new Set(matched.map(r => r.end)).size === 1 ? matched[0] : undefined;
}
export const margin = (row: Filing, field: 'gross' | 'net' | 'operating') =>
  row[field] == null ? null : 100 * row[field] / row.revenue;
export function growth(rows: Filing[], row: Filing) {
  const prior = previous(rows, row);
  return prior ? 100 * (row.revenue / prior.revenue - 1) : null;
}
export function scenarios(v: Valuation) {
  return v.cases.map((item, index) => ({ label: cases[index], ...project(v, item) }));
}
export function entries<K extends Data['kind']>(page: Company, kind: K) {
  return page.records.filter((r): r is Entry<Extract<Data, { kind: K }>> => !r.archived && r.data.kind === kind);
}

interface Book {
  page: Company;
  edit: (kind: Draft['kind'], entry?: Entry, prefill?: Record<string, string>) => void;
  showHistory: (entry: Entry) => void;
  toggle: (entry: Entry) => void;
  run: (action: (signal: AbortSignal) => Promise<string>) => void;
  busy: boolean;
}
export const BookContext = createContext<Book | null>(null);
export function useBook() {
  const book = useContext(BookContext);
  if (!book) throw new Error('Missing company page');
  return book;
}
export function Add({ kind, label }: { kind: Draft['kind']; label?: string }) {
  const { edit, busy } = useBook();
  return <button className="secondary-button" disabled={busy} onClick={() => edit(kind)}>
    <Plus size={15} aria-hidden="true" />{label ?? '新增' + names[kind]}</button>;
}
export function Source({ url, label = '原文' }: { url?: string | null; label?: string }) {
  const href = safeSourceUrl(url);
  return href ? <a className="text-link" href={href} target="_blank" rel="noreferrer">{label}
    <ArrowUpRight size={13} aria-hidden="true" /></a> : null;
}
export function Due({ date, today }: { date: string; today: string }) {
  const gap = days(date, today);
  return <span className="research-tag" data-tone={gap <= 0 ? 'warn' : 'quiet'}>
    {gap < 0 ? '已逾期 ' + -gap + ' 天' : gap === 0 ? '今天到期' : date + ' 到期'}</span>;
}
