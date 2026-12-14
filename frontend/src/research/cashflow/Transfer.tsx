import { useEffect, useRef, useState } from 'react';
import { Download, FileUp, RefreshCw } from 'lucide-react';
import { downloadCsv } from '../downloadCsv';
import { readCsvFile } from '../readCsvFile';
import { Feedback, formatNumber, useResearchAction } from '../ui';
import { WealthDialog } from '../wealth/BalanceEditor';
import { currencyNames } from '../wealth/contract';
import type { Currency } from '../wealth/contract';
import { importSheet, previewSheet } from './api';
import { expenseLabels, incomeLabels, issueLabels, labels } from './contract';
import type { CashflowOverview, CashflowPreview, EntryFields } from './contract';
import './transfer.css';

function download(name: string, entries: EntryFields[] = []) {
  downloadCsv(name, ['日期', '收支', '分类', '金额', '币种', '备注'], entries.map(row => [
    row.day, row.kind === 'income' ? '收入' : '支出', labels[row.category], row.amount.toFixed(2), row.currency, row.note,
  ]), [5]);
}

type Draft = CashflowPreview & { csv: string; fileName: string };

export function CashflowTransfer({ data, close, onSaved }: {
  data: CashflowOverview; close: () => void;
  onSaved: (month: string, currency: Currency, message: string) => Promise<void>;
}) {
  const { month, currency, entries } = data;
  const fileInput = useRef<HTMLInputElement>(null);
  const active = useRef<AbortController | null>(null);
  const [draft, setDraft] = useState<Draft>();
  const [includeDuplicates, setInclude] = useState(false);
  const [stale, setStale] = useState(false);
  const task = useResearchAction();
  const rows = draft?.rows ?? [];
  const duplicates = rows.filter(row => row.duplicate).length;
  const selected = includeDuplicates ? rows : rows.filter(row => !row.duplicate);
  const issues = draft?.issues ?? [];

  useEffect(() => () => active.current?.abort(), []);

  function preview(sheet: File | Draft) {
    const controller = new AbortController();
    active.current = controller;
    void task.execute(async () => {
      setDraft(undefined);
      setInclude(false);
      setStale(false);
      const csv = 'csv' in sheet ? sheet.csv : await readCsvFile(sheet, 'cashflow');
      if (controller.signal.aborted) return;
      const result = await previewSheet(csv, controller.signal);
      if (!controller.signal.aborted) setDraft({ ...result, csv, fileName: 'fileName' in sheet ? sheet.fileName : sheet.name });
    });
  }

  function commit() {
    if (!draft || stale || issues.length || !selected.length) return;
    const controller = new AbortController();
    active.current = controller;
    void task.execute(async () => {
      try {
        await importSheet(draft.csv, draft.revision, includeDuplicates, controller.signal);
      } catch (error) {
        if (error instanceof Error && error.message === 'cashflow_changed') {
          setStale(true);
          throw new Error('cashflow_csv_stale');
        }
        throw error;
      }
      if (controller.signal.aborted) return;
      const latest = selected.reduce((chosen, row) => row.day > chosen.day ? row : chosen);
      const skipped = rows.length - selected.length;
      await onSaved(latest.day.slice(0, 7), latest.currency, `已导入 ${selected.length} 笔收支${skipped ? `，跳过 ${skipped} 笔重复记录` : ''}。`);
      close();
    });
  }

  return <WealthDialog title="导入或导出收支" onClose={() => { if (!task.busy) close(); }}>
    <div className="flow-transfer">
      {!draft && <>
        <div className="flow-transfer-export">
          <div><h3>导出月度明细</h3><p>{month} · {currency} · 全部 {entries.length} 笔</p></div>
          <button type="button" className="secondary-button" disabled={!entries.length}
            onClick={() => download(`cashflow-${month}-${currency}`, entries)}><Download size={16} aria-hidden="true" />导出 CSV</button>
        </div>
        <div><h3>从表格导入</h3>
          <p>{data.demo ? '仅用于演示，请勿导入真实账单。' : '文件仅在本机处理。'}支持跨月、多币种的 UTF-8 CSV，每次最多 500 笔。</p>
        </div>
        <details>
          <summary>查看填写示例和可用分类</summary>
          <p>例如 2025-01-02,支出,餐饮,28.50,CNY,午餐</p>
          <p>收入可选 {Object.values(incomeLabels).join('、')}。<br />
            支出可选 {Object.values(expenseLabels).join('、')}。<br />
            币种可选 {Object.keys(currencyNames).join('、')}。<br />金额请填正数，备注可留空。</p>
        </details>
      </>}
      <input type="file" ref={fileInput} accept=".csv,text/csv" aria-label="收支 CSV 文件" hidden
        onChange={event => {
          const file = event.target.files?.[0];
          event.target.value = '';
          if (file) preview(file);
        }} />
      {draft && <div className="flow-transfer-preview">
        <h3>{draft.fileName}</h3>
        {issues.length ? <>
          <p role="alert">有 {issues.length} 处错误，未写入账本。请修正后重新选择文件。</p>
          <ul>{issues.map(issue => <li key={issue.line}>第 {issue.line} 行 · {issueLabels[issue.reason]}</li>)}</ul>
        </> : <>
          <p role="status">共 {rows.length} 笔 · 待导入 {selected.length} 笔 · 重复 {duplicates} 笔</p>
          <ul aria-label="收支导入预览">{rows.map(row =>
            <li key={row.line} data-skip={row.duplicate && !includeDuplicates}>
              <div><span>{labels[row.category]}{row.note && ` · ${row.note}`}</span>
                <small>{row.day} · 第 {row.line} 行{row.duplicate && (includeDuplicates ? ' · 保留重复' : ' · 跳过重复')}</small></div>
              <strong data-kind={row.kind}>{row.kind === 'income' ? '+' : '−'}{formatNumber(row.amount)} {row.currency}</strong>
            </li>)}</ul>
          {duplicates > 0 && <label>
            <input type="checkbox" checked={includeDuplicates} disabled={task.busy || stale}
              onChange={event => setInclude(event.target.checked)} />
            也导入与账本或文件中其他行完全相同的 {duplicates} 笔
          </label>}
        </>}
      </div>}
      <Feedback problem={task.problem} />
      <div className="research-actions">
        {!draft && <button type="button" className="text-link" onClick={() => download('cashflow-template')}>下载空白模板</button>}
        <button type="button" className={draft && !issues.length ? 'secondary-button' : 'research-primary'}
          disabled={task.busy} onClick={() => fileInput.current?.click()}>
          <FileUp size={16} aria-hidden="true" />{draft ? '换个文件' : task.busy ? '正在预览…' : '选择 CSV 文件'}
        </button>
        {draft && !issues.length && (stale ? <button type="button" className="research-primary" disabled={task.busy}
          onClick={() => preview(draft)}><RefreshCw size={16} aria-hidden="true" />重新预览</button> :
          <button type="button" className="research-primary" disabled={task.busy || !selected.length} onClick={commit}>
            {task.busy ? '导入中…' : `确认导入 ${selected.length} 笔`}
          </button>)}
      </div>
    </div>
  </WealthDialog>;
}
