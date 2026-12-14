import { useRef, useState } from 'react';
import { ChevronDown, ChevronUp, Plus, RotateCcw, SlidersHorizontal, X } from 'lucide-react';
import { AssetIcon, instrumentNames } from '../shared/AssetIcon';
import { readPreference, remember } from '../shared/preferences';
import type { Mark, Report } from './contract';
import { priorityKey } from './dashboardViews';
import type { Priority } from './dashboardViews';
import './dashboard-prefs.css';

const storageKey = 'richman.dashboard.favorites';
const defaults = ['XNAS:QQQ', 'ARCX:SPY', 'CRYPTO:BTC-USD', 'CRYPTO:ETH-USD'];
const maxCards = 4;
const companionKey = 'richman.dashboard.companion';
const quotesKey = 'richman.dashboard.quotes';
export const savedQuotes = () => readPreference(quotesKey) !== 'false';
const priorities: Record<Priority, string> = { market: '市场行情', portfolio: '个人持仓', wealth: '净资产' };
const cards = { cashflow: '本月收支', fx: '汇率换算' };
export type Companion = keyof typeof cards;

export function savedCompanion(): Companion | null {
  const value = readPreference(companionKey);
  return value && Object.hasOwn(cards, value) ? value as Companion : null;
}

export function companionFor(priority: Priority, choice: Companion | null) {
  return choice ?? (priority === 'wealth' ? 'cashflow' : 'fx');
}

export function savedFavorites(): string[] {
  try {
    const ids: unknown = JSON.parse(localStorage.getItem(storageKey) || 'null');
    if (Array.isArray(ids) && ids.length && ids.length <= maxCards && ids.every(id => typeof id === 'string')) {
      return [...new Set<string>(ids)];
    }
  } catch { /* Browser storage is optional. */ }
  return [];
}

export function visibleFavorites(marks: Mark[], selection: string[]) {
  const byId = new Map(marks.map(mark => [mark.id, mark]));
  const candidates = (selection.length ? selection : defaults).flatMap(id => {
    const mark = byId.get(id);
    return mark ? [mark] : [];
  });
  if (selection.length && candidates.length) return candidates;
  const also = marks.filter(mark => !mark.id.endsWith(':intraday') && !candidates.includes(mark));
  return [...candidates, ...also, ...marks.filter(mark => mark.id.endsWith(':intraday'))].slice(0, maxCards);
}

function cardName(id: string) {
  return id.replace(/^(?:XNAS|ARCX|XNYS|CRYPTO):/, '').replace(/-(USD|USDT)$/, '/$1');
}

function CardPicker({ marks, picked, change }: {
  marks: Mark[]; picked: string[]; change: (next: string[]) => void;
}) {
  const byId = new Map(marks.map(mark => [mark.id, mark]));
  const ids = [...picked, ...marks.map(mark => mark.id).filter(id => !picked.includes(id))];
  const [announcement, announce] = useState('');
  function move(index: number, direction: number, control: HTMLButtonElement) {
    const next = index + direction;
    if (index < 0 || next < 0 || next >= picked.length) return;
    const order = picked.slice();
    [order[index], order[next]] = [order[next], order[index]];
    change(order);
    announce(`${byId.get(order[next])?.name ?? cardName(order[next])} 已移到第 ${next + 1} 位`);
    // Reordering a focused DOM node may send keyboard focus back to the dialog.
    requestAnimationFrame(() => { if (control.isConnected) control.focus({ preventScroll: true }); });
  }
  return <>
    <h3>行情卡片</h3>
    <p>点选或取消，最多 {maxCards} 项。用右侧箭头调整顺序。</p>
    <div className="preference-list" role="group" aria-label="行情卡片排序">
      {ids.map((id, index) => {
        const mark = byId.get(id);
        const name = mark?.name ?? cardName(id);
        const chosen = index < picked.length;
        const subtitle = mark ? instrumentNames[name] : '本期无报价，已保留';
        return <div className="preference-row" key={id} data-picked={chosen} data-missing={!mark}>
          <button type="button" className="preference-pick" aria-pressed={chosen} aria-label={name}
            aria-description={chosen ? `第 ${index + 1} 位${mark ? '' : '，本期无报价'}` : undefined}
            disabled={!chosen && picked.length >= maxCards} onClick={() =>
              change(chosen ? picked.filter(item => item !== id) : [...picked, id])}>
            <AssetIcon symbol={mark?.category === 'probability' ? 'probability' : name} size={27} />
            <span className="preference-description"><strong>{name}</strong>{subtitle && <small>{subtitle}</small>}</span>
            <span className="preference-number" aria-hidden="true">{chosen ? index + 1 : <Plus size={15} />}</span>
          </button>
          {chosen && <div className="preference-move">
            <button type="button" className="icon-control" aria-label={`上移 ${name}`} aria-disabled={index === 0}
              onClick={event => move(index, -1, event.currentTarget)}><ChevronUp size={16} aria-hidden="true" /></button>
            <button type="button" className="icon-control" aria-label={`下移 ${name}`} aria-disabled={index === picked.length - 1}
              onClick={event => move(index, 1, event.currentTarget)}><ChevronDown size={16} aria-hidden="true" /></button>
          </div>}
        </div>;
      })}
    </div>
    <span className="sr-only" role="status">{announcement}</span>
  </>;
}

export function DashboardPrefs({ report, selection, priority, quotes, companion, onSave }: {
  report: Report | null; selection: string[]; priority: Priority; quotes: boolean | null; companion: Companion | null;
  onSave: (ids: string[], first: Priority, quotes: boolean, companion: Companion | null) => void;
}) {
  const dialog = useRef<HTMLDialogElement>(null);
  const [draft, setDraft] = useState<string[] | null>(null);
  const [first, setFirst] = useState<Priority>(priority);
  const [card, setCard] = useState(companion);
  const [streaming, setStreaming] = useState(quotes ?? false);
  const marks = report?.marks ?? [];
  const picked = draft ?? (selection.length ? selection : visibleFavorites(marks, []).map(mark => mark.id));
  function open() {
    setStreaming(quotes ?? false);
    setCard(companion);
    setFirst(priority);
    setDraft(null);
    dialog.current?.showModal();
    dialog.current?.querySelector('.ui-dialog-body')?.scrollTo(0, 0);
  }
  function save() {
    // Changing the layout alone must not overwrite unavailable favorites or automatic defaults.
    if (draft !== null) {
      try {
        if (draft.length) localStorage.setItem(storageKey, JSON.stringify(draft));
        else localStorage.removeItem(storageKey);
      } catch { /* Keep the choice until the page is closed. */ }
    }
    remember(priorityKey, first);
    remember(companionKey, card ?? '');
    if (quotes !== null) remember(quotesKey, String(streaming));
    onSave(draft ?? selection, first, streaming, card);
    dialog.current?.close();
  }
  return <>
    <button type="button" className="dash-config secondary-button" title="自定义看板" aria-label="自定义看板"
      aria-haspopup="dialog" onClick={open}><SlidersHorizontal size={16} aria-hidden="true" /></button>
    <dialog className="ui-dialog dash-preferences" ref={dialog} aria-labelledby="dash-prefs-title"
      onClick={event => { if (event.target === event.currentTarget) event.currentTarget.close(); }}>
      <header className="ui-dialog-head">
        <h2 id="dash-prefs-title">自定义看板</h2>
        <button type="button" className="icon-control" aria-label="关闭看板设置" onClick={() => dialog.current?.close()}>
          <X size={19} aria-hidden="true" />
        </button>
      </header>
      <div className="ui-dialog-body">
        <div className="preference-priority">
          <h3>首页优先显示</h3>
          <div className="segmented-control" role="group" aria-label="首页优先显示">
            {(Object.keys(priorities) as Priority[]).map(key => <button type="button" key={key} className="segmented-option"
              aria-pressed={first === key} onClick={() => setFirst(key)}>{priorities[key]}</button>)}
          </div>
        </div>
        <div className="preference-companion">
          <h3>财务卡片</h3>
          <div className="segmented-control" role="group" aria-label="财务卡片">
            {(Object.keys(cards) as Companion[]).map(key => <button type="button" key={key} className="segmented-option"
              aria-pressed={companionFor(first, card) === key} onClick={() => setCard(key)}>{cards[key]}</button>)}
          </div>
        </div>
        {quotes !== null && <label className="preference-quotes">
          <span><strong>显示最新报价</strong>
            <small>另外订阅所选标的的成交价。报告、图表与估值仍采用完整日线。</small></span>
          <input type="checkbox" aria-label="显示最新报价" role="switch" checked={streaming}
            onChange={event => setStreaming(event.target.checked)} />
        </label>}
        {marks.length > 0 || picked.length > 0 ? <CardPicker marks={marks} picked={picked} change={setDraft} /> :
          <p>生成研究报告后可选择行情卡片。当前偏好保存在此浏览器。</p>}
      </div>
      <footer className="ui-dialog-actions">
        <button type="button" className="button-quiet" onClick={() => { setDraft([]); setFirst('market'); setCard(null); setStreaming(true); }}>
          <RotateCcw size={15} aria-hidden="true" />恢复默认
        </button>
        <button type="button" className="research-primary" onClick={save}>
          {!marks.length ? '保存看板' : picked.length ? `保存选择（${picked.length}/${maxCards}）` : '保存并使用默认卡片'}
        </button>
      </footer>
    </dialog>
  </>;
}
