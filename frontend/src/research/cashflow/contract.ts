import type { Currency } from '../wealth/contract';

export const expenseLabels = {
  food: '餐饮', transport: '交通', housing: '居住', shopping: '购物', health: '医疗',
  education: '学习', leisure: '休闲', bills: '缴费', other_expense: '其他支出',
};
export const incomeLabels = { salary: '工资', bonus: '奖金', interest: '利息分红', other_income: '其他收入' };
export const labels = { ...expenseLabels, ...incomeLabels };

export type Category = keyof typeof labels;
export type Kind = 'income' | 'expense';

export interface EntryFields {
  day: string; currency: Currency; amount: number; kind: Kind; category: Category; note: string;
}
export interface CashflowEntry extends EntryFields {
  id: string; updatedAt: string;
}
export interface MonthSummary {
  month: string; count: number; expenses: number; income: number; budget: number | null;
}
export interface CashflowSummary extends MonthSummary {
  currency: Currency; demo: boolean; revision: number;
}
export function netCashflow({ income, expenses }: MonthSummary) {
  return (Math.round(income * 100) - Math.round(expenses * 100)) / 100;
}
export interface CashflowOverview {
  month: string; currency: Currency; demo: boolean; revision: number; entries: CashflowEntry[]; months: MonthSummary[];
}
export interface BudgetEdit {
  month: string; currency: Currency; amount: number | null; revision: number;
}

export const issueLabels = {
  fields: '列数与表头不一致', day: '日期请用 YYYY-MM-DD', future: '发生日期晚于今天',
  kind: '收支请填收入或支出', category: '分类不在对应的收支类别中', currency: '币种请填支持的三字母代码',
  amount: '金额应为正数，不超过 10 亿，最多两位小数', note: '备注限 80 个可见字符', format: '请检查引号和分隔符',
};
export interface CashflowPreview {
  revision: number;
  rows: Array<EntryFields & { line: number; duplicate: boolean }>;
  issues: Array<{ line: number; reason: keyof typeof issueLabels }>;
}
