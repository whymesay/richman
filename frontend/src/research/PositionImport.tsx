import { useEffect, useRef, useState } from 'react';
import { ArrowRight, Download, FileCheck2, FileUp, X } from 'lucide-react';
import { AssetIcon } from '../shared/AssetIcon';
import { previewPositionImport, savePositionImport } from './api';
import type { Position, PositionImportPreview, PositionImportRow, Thesis } from './contract';
import { Feedback, Panel, labelSymbol } from './ui';
import type { useResearchAction } from './ui';
import { readCsvFile } from './readCsvFile';
import { downloadCsv } from './downloadCsv';
import './position-import.css';

const actionLabels = { add: '新增', update: '更新', unchanged: '不变' };
const fields = [
  ['quantity', '数量'], ['entryPrice', '单位成本'], ['sector', '行业'], ['leverage', '杠杆'], ['thesisId', '投资主题'],
] as const;

type Column = typeof fields[number][0];
type Draft = PositionImportPreview & { body: string };

export function ExportPositions({ rows, day }: { rows: Position[]; day: string }) {
  if (!rows.length) return null;
  return <button className="text-link" type="button" title="仅导出当前筛选的持仓，含成本和主题编号，可按模板重新导入"
    onClick={() => downloadCsv(`holdings-${day}`, ['instrumentId', ...fields.map(([key]) => key)],
      rows.map(row => [row.instrumentId, ...fields.map(([key]) => row[key])]), [3])}>
    <Download size={15} aria-hidden="true" />导出 {rows.length} 笔持仓 CSV
  </button>;
}

function Row({ row, themes }: { row: PositionImportRow; themes: Map<string, string> }) {
  const { action, before, after, currency } = row;
  const symbol = labelSymbol(after.instrumentId).replace(/-(USD|USDT)$/, '/$1');
  function describe(position: Position, column: Column) {
    const value = position[column];
    if (value === null) return '未设置';
    if (column === 'thesisId') return themes.get(String(value)) ?? value;
    if (column === 'entryPrice') return `${value} ${currency}`;
    if (column === 'leverage') return `${value}×`;
    return value;
  }
  const visible = fields.filter(([key]) => {
    if (action === 'update') return before?.[key] !== after[key];
    return key === 'quantity' || key === 'entryPrice' || (key === 'sector' && after.sector !== '未分类')
      || (key === 'leverage' && after.leverage !== 1) || (key === 'thesisId' && after.thesisId !== null);
  });
  return <li data-action={action}>
    <header>
      <AssetIcon symbol={symbol} size={30} />
      <strong>{symbol}</strong><small>{actionLabels[action]}</small>
    </header>
    <dl>{visible.map(([key, label]) => <div key={key}>
      <dt>{label}</dt>
      <dd>
        {before && action === 'update' && <>
          <span className="csv-original">{describe(before, key)}</span>
          <ArrowRight size={14} aria-hidden="true" /><span className="sr-only">改为</span>
        </>}
        <span>{describe(after, key)}</span>
      </dd>
    </div>)}</dl>
  </li>;
}

export function PositionImport({ task, disabled, theses, onSaved }: {
  task: ReturnType<typeof useResearchAction>; disabled: boolean; theses: Thesis[]; onSaved: () => void;
}) {
  const input = useRef<HTMLInputElement>(null);
  const dialog = useRef<HTMLDialogElement>(null);
  const request = useRef<AbortController | null>(null);
  const [fileName, setFileName] = useState('');
  const [draft, setDraft] = useState<Draft>();
  const [stale, setStale] = useState(false);
  const rows = draft?.rows ?? [];
  const added = rows.filter(row => row.action === 'add').length;
  const updated = rows.filter(row => row.action === 'update').length;
  const changed = added + updated;
  const themes = new Map(theses.map(thesis => [thesis.id, thesis.title]));

  useEffect(() => () => request.current?.abort(), []);
  useEffect(() => {
    if (draft && !dialog.current?.open) dialog.current?.showModal();
  }, [draft]);

  function preview() {
    const file = input.current?.files?.[0];
    if (!file || disabled) return;
    const controller = new AbortController();
    request.current = controller;
    void task.execute(async () => {
      const body = draft?.body ?? await readCsvFile(file, 'portfolio');
      const result = await previewPositionImport(body, controller.signal);
      if (controller.signal.aborted) return;
      setDraft({ ...result, body });
      setStale(false);
    });
  }

  function confirm() {
    if (!draft || !changed || disabled || stale) return;
    void task.execute(async () => {
      try {
        await savePositionImport(draft.body, draft.revision);
      } catch (error) {
        if (error instanceof Error && error.message === 'portfolio_changed') {
          setStale(true);
          throw new Error('portfolio_csv_stale');
        }
        throw error;
      }
      dialog.current?.close();
      setDraft(undefined);
      if (input.current) input.current.value = '';
      setFileName('');
      onSaved();
      await task.refresh();
    }, `已导入 ${changed} 笔持仓，可在操作记录中核对。`);
  }

  function cancel() {
    if (!task.busy) {
      dialog.current?.close();
      setDraft(undefined);
      task.clearFeedback();
    }
  }

  return <div className="personal-anchor" id="position-import" tabIndex={-1} role="region" aria-label="导入 CSV">
    <Panel title="导入 CSV" action={<a className="text-link csv-template"
      href="data:text/csv;charset=utf-8,instrumentId%2Cquantity%2CentryPrice%2Csector%2Cleverage%2CthesisId%0D%0A"
      download="richman-holdings.csv"><Download size={14} aria-hidden="true" />下载模板</a>}>
      <div className="research-form">
        <label className="csv-drop" data-file={!!fileName}>
          {fileName ? <FileCheck2 aria-hidden="true" size={24} /> : <FileUp aria-hidden="true" size={24} />}
          <strong>{fileName || '选择或拖入持仓表格'}</strong>
          <small>{fileName ? '点击更换文件' : 'UTF-8 CSV · 最多 100 笔'}</small>
          <input ref={input} type="file" aria-label="选择持仓 CSV" accept=".csv,text/csv"
            aria-describedby="position-import-format" disabled={disabled}
            onChange={event => { task.clearFeedback(); setFileName(event.target.files?.[0]?.name || ''); }} />
        </label>
        <p className="research-muted" id="position-import-format">
          必填列为 instrumentId 和 quantity。省略的列保留原值，留空的单元格重置为默认值。确认前可逐项核对。
        </p>
        <div><button className="secondary-button" type="button" aria-haspopup="dialog"
          onClick={preview} aria-busy={task.busy && !draft} disabled={disabled || !fileName}>
          {task.busy && !draft ? '正在核对…' : '预览更改'}</button></div>
        {!draft && <Feedback {...task} />}
      </div>
    </Panel>
    <dialog ref={dialog} className="ui-dialog csv-preview" aria-labelledby="csv-preview-title"
      onCancel={event => { event.preventDefault(); cancel(); }}>
      <header className="ui-dialog-head">
        <h2 id="csv-preview-title">核对持仓更改</h2>
        <button className="icon-control" type="button" aria-label="关闭预览" onClick={cancel} disabled={task.busy}>
          <X size={18} aria-hidden="true" />
        </button>
      </header>
      <div className="ui-dialog-body">
        <div className="csv-counts">
          <span>新增 <b>{added}</b></span><span>更新 <b>{updated}</b></span><span>不变 <b>{rows.length - changed}</b></span>
        </div>
        <p className="research-note">{changed ? '仅校正下列持仓，不会删除表格外的标的，也不会结算收益。' : '表格与现有持仓相同，无需导入。'}</p>
        <ul className="csv-changes">{rows.map(row => <Row key={row.after.instrumentId} row={row} themes={themes} />)}</ul>
      </div>
      <footer className="ui-dialog-actions">
        {draft && <Feedback {...task} />}
        <button type="button" className="secondary-button" onClick={cancel} disabled={task.busy}>{changed ? '取消' : '返回'}</button>
        {stale ? <button className="research-primary" type="button" onClick={preview} disabled={disabled}>
          {task.busy ? '正在核对…' : '重新核对'}</button> :
          changed > 0 && <button type="button" className="research-primary" disabled={disabled} onClick={confirm}>
            {task.busy ? '正在导入…' : `确认导入 ${changed} 笔`}</button>}
      </footer>
    </dialog>
  </div>;
}
