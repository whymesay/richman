import { AssetIcon, instrumentNames } from '../shared/AssetIcon';
import { useId, useLayoutEffect, useRef, useState } from 'react';
import type { KeyboardEvent } from 'react';
import { Check, ChevronDown, CornerDownLeft, X } from 'lucide-react';
import { SearchField, SearchIcon } from '../shared/search-field';
import { Notice } from '../shared/surfaces';
import type { Instrument } from './contract';
import { instrumentMatch } from './instrumentSearch';
import { DirectoryLookup } from './DirectoryLookup';
import './instrument-picker.css';

export function InstrumentPicker({ instruments, selected, onSelect, discovery, forPosition }: {
  instruments: Instrument[];
  selected?: Instrument;
  onSelect: (item: Instrument) => void;
  discovery: boolean;
  forPosition?: boolean;
}) {
  const id = useId();
  const trigger = useRef<HTMLButtonElement>(null);
  const dialog = useRef<HTMLDialogElement>(null);
  const input = useRef<HTMLInputElement>(null);
  const results = useRef<HTMLDivElement>(null);
  const [query, setQuery] = useState('');
  const [activeId, setActiveId] = useState<string>();
  const matches = instruments.filter((instrument) => instrumentMatch(instrument, query));
  const groups = [
    { label: '美股', items: matches.filter(({ assetClass }) => assetClass !== 'crypto') },
    { label: '加密货币', items: matches.filter(({ assetClass }) => assetClass === 'crypto') },
  ];
  const options = groups.flatMap(({ items }) => items);
  const activeIndex = options.findIndex((option) => option.id === activeId);
  const active = options[activeIndex];
  const activeOptionId = active && `${id}-option-${active.id}`;

  useLayoutEffect(() => {
    if (activeOptionId) document.getElementById(activeOptionId)?.scrollIntoView({ block: 'nearest' });
  }, [activeOptionId]);

  function updateQuery(value: string) {
    setQuery(value);
    setActiveId(undefined);
    results.current?.scrollTo(0, 0);
  }

  function openPicker() {
    dialog.current?.showModal();
    input.current?.focus();
  }

  function closePicker() {
    dialog.current?.close();
    updateQuery('');
    trigger.current?.focus({ preventScroll: true });
  }

  function select(instrument: Instrument) {
    closePicker();
    if (instrument.id !== selected?.id) onSelect(instrument);
  }

  function handleSearchKey(event: KeyboardEvent<HTMLInputElement>) {
    if (event.nativeEvent.isComposing) return;
    if (event.key === 'ArrowDown' || event.key === 'ArrowUp') {
      if (!options.length) {
        const first = results.current?.querySelector<HTMLButtonElement>('button:enabled');
        if (first) {
          event.preventDefault();
          first.focus();
        }
        return;
      }
      event.preventDefault();
      const next = event.key === 'ArrowDown'
        ? Math.min(activeIndex + 1, options.length - 1)
        : activeIndex < 0 ? options.length - 1 : Math.max(activeIndex - 1, 0);
      setActiveId(options[next].id);
    } else if (event.key === 'Enter') {
      const exact = options.length === 1 ? options : options.filter((item) => instrumentMatch(item, query) === 'exact');
      const option = active ?? (exact.length === 1 ? exact[0] : undefined);
      if (option) {
        event.preventDefault();
        select(option);
      }
    }
  }

  return (
    <>
      <button ref={trigger} className="secondary-button stock-picker-trigger" type="button" aria-haspopup="dialog" aria-controls={id} onClick={openPicker}>
        <SearchIcon />
        <span className="stock-picker-label">{forPosition ? '查找标的' : '选择标的'}</span>
        {selected && <strong>{selected.symbol}</strong>}
        <ChevronDown size={15} aria-hidden="true" />
      </button>
      <dialog ref={dialog} id={id} className="ui-dialog stock-picker-dialog" data-placement="top" aria-labelledby={`${id}-title`}
        onCancel={(event) => { event.preventDefault(); closePicker(); }}
        onClick={(event) => {
          if (event.target !== event.currentTarget) return;
          const { left, right, top, bottom } = event.currentTarget.getBoundingClientRect();
          const { clientX, clientY } = event;
          if (clientX < left || clientX > right || clientY < top || clientY > bottom) closePicker();
        }}>
        <div className="ui-dialog-head">
          <h2 id={`${id}-title`}>选择标的</h2>
          <button className="secondary-button stock-picker-close" type="button" aria-label="关闭" onClick={closePicker}>
            <X size={18} aria-hidden="true" />
          </button>
        </div>
        <div className="ui-dialog-body stock-picker-body">
          <div className="stock-picker-search">
            <label className="sr-only" htmlFor={`${id}-search`}>搜索标的</label>
            <SearchField ref={input} id={`${id}-search`} type="text" role="combobox" placeholder="搜索代码、名称或交易对"
              aria-autocomplete="list" aria-expanded={options.length > 0} aria-controls={`${id}-results`}
              aria-activedescendant={activeOptionId} aria-describedby={`${id}-keys`}
              autoCapitalize="off" spellCheck={false} value={query} clearLabel="清空搜索"
              onValueChange={updateQuery} onKeyDown={handleSearchKey} />
          </div>
          <div ref={results} className="stock-picker-results">
            <div id={`${id}-results`} role="listbox" aria-label="标的搜索结果" tabIndex={-1} hidden={!options.length}>
              {groups.filter(({ items }) => items.length > 0).map(({ label, items }, index) => (
                <div key={label} role="group" aria-labelledby={`${id}-group-${index}`}>
                  <div id={`${id}-group-${index}`} className="stock-picker-group">{label}</div>
                  {items.map((instrument) => (
                    <div key={instrument.id} id={`${id}-option-${instrument.id}`} className="stock-picker-option" role="option"
                      aria-selected={instrument.id === active?.id} onClick={() => select(instrument)}>
                      <AssetIcon symbol={instrument.symbol} size={26} />
                      <span className="stock-picker-identity">
                        <strong>{instrument.symbol}</strong>
                        <span className="stock-picker-name">{[instrument.name !== instrument.symbol && instrument.name,
                          instrumentNames[instrument.symbol] !== instrument.name && instrumentNames[instrument.symbol]].filter(Boolean).join(' · ')}</span>
                      </span>
                      {instrument.id === selected?.id && <span className="stock-picker-current"><Check size={15} aria-hidden="true" />当前标的</span>}
                      <CornerDownLeft className="stock-picker-enter" size={15} aria-hidden="true" />
                    </div>
                  ))}
                </div>
              ))}
            </div>
            {discovery ? <DirectoryLookup value={query} items={instruments} onAdded={select} action={forPosition ? '添加并选用' : undefined}
              empty={!options.length && <Notice>没有匹配的标的。试试行情代码或公司名称。</Notice>} /> :
              !options.length && <Notice>没有匹配的标的。试试行情代码或公司名称。</Notice>}
          </div>
        </div>
        <div className="ui-dialog-actions stock-picker-footer">
          <span role="status">{options.length} 个匹配标的{discovery ? ' · 本地' : ''}</span>
          <span className="stock-picker-keys" id={`${id}-keys`}>
            <span><kbd>↑</kbd> <kbd>↓</kbd> 选择</span>{' '}
            <span><kbd>Enter</kbd> 确认</span>{' '}
            <span><kbd>Esc</kbd> 关闭</span>
          </span>
        </div>
      </dialog>
    </>
  );
}
