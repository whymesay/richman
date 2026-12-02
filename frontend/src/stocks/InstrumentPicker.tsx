import { useId, useLayoutEffect, useRef, useState } from 'react';
import type { KeyboardEvent } from 'react';
import type { Instrument } from './contract';

function compactPair(value: string) {
  return value.replace(/[\s/_-]/g, '');
}

export function InstrumentPicker({ instruments, selected, onSelect }: {
  instruments: Instrument[];
  selected: Instrument | undefined;
  onSelect: (id: string) => void;
}) {
  const id = useId();
  const trigger = useRef<HTMLButtonElement>(null);
  const dialog = useRef<HTMLDialogElement>(null);
  const input = useRef<HTMLInputElement>(null);
  const results = useRef<HTMLDivElement>(null);
  const [query, setQuery] = useState('');
  const [activeId, setActiveId] = useState<string>();
  const term = query.trim().toLowerCase();
  const pairTerm = compactPair(term);
  const matches = instruments.filter(({ symbol, name, assetClass }) => {
    const code = symbol.toLowerCase();
    return code.includes(term) || name.toLowerCase().includes(term)
      || (assetClass === 'crypto' && pairTerm.length > 0 && compactPair(code).includes(pairTerm));
  });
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
    if (instrument.id !== selected?.id) onSelect(instrument.id);
  }

  function handleSearchKey(event: KeyboardEvent<HTMLInputElement>) {
    if (event.nativeEvent.isComposing) return;
    if (event.key === 'ArrowDown' || event.key === 'ArrowUp') {
      if (!options.length) return;
      event.preventDefault();
      const next = event.key === 'ArrowDown'
        ? Math.min(activeIndex + 1, options.length - 1)
        : activeIndex < 0 ? options.length - 1 : Math.max(activeIndex - 1, 0);
      setActiveId(options[next].id);
    } else if (event.key === 'Enter') {
      const exact = options.length === 1 ? options : options.filter(({ symbol, assetClass }) => {
        const code = symbol.toLowerCase();
        return code === term || (assetClass === 'crypto' && compactPair(code) === pairTerm);
      });
      const option = active ?? (exact.length === 1 ? exact[0] : undefined);
      if (option) {
        event.preventDefault();
        select(option);
      }
    }
  }

  return (
    <>
      <button ref={trigger} className="stock-picker-trigger" type="button" aria-haspopup="dialog" aria-controls={id} onClick={openPicker}>
        <span>选择标的</span>
        {selected && <strong>{selected.symbol}</strong>}
        <span className="stock-picker-chevron" aria-hidden="true" />
      </button>
      <dialog ref={dialog} id={id} className="stock-picker-dialog" aria-labelledby={`${id}-title`}
        onCancel={(event) => { event.preventDefault(); closePicker(); }}>
        <div className="stock-picker-heading">
          <h2 id={`${id}-title`}>选择标的</h2>
          <button className="secondary-button" type="button" onClick={closePicker}>关闭</button>
        </div>
        <div className="stock-picker-search">
          <label className="sr-only" htmlFor={`${id}-search`}>搜索标的</label>
          <input ref={input} id={`${id}-search`} type="text" role="combobox" placeholder="搜索代码、名称或交易对"
            aria-autocomplete="list" aria-expanded={options.length > 0} aria-controls={`${id}-results`}
            aria-activedescendant={activeOptionId} aria-describedby={`${id}-keys`}
            autoComplete="off" autoCapitalize="off" spellCheck={false} value={query}
            onChange={(event) => updateQuery(event.currentTarget.value)} onKeyDown={handleSearchKey} />
          {query && <button className="secondary-button" type="button" onClick={() => { updateQuery(''); input.current?.focus(); }}>清空搜索</button>}
        </div>
        <p role="status" className={options.length > 0 ? 'sr-only' : 'stock-picker-empty'}>
          {options.length > 0 ? `${options.length} 个匹配标的` : '没有匹配的标的。'}
        </p>
        <div ref={results} id={`${id}-results`} className="stock-picker-results" role="listbox" aria-label="标的搜索结果"
          tabIndex={-1} hidden={!options.length}>
          {groups.filter(({ items }) => items.length > 0).map(({ label, items }, index) => (
            <div key={label} role="group" aria-labelledby={`${id}-group-${index}`}>
              <div id={`${id}-group-${index}`} className="stock-picker-group">{label}</div>
              {items.map((instrument) => (
                <div key={instrument.id} id={`${id}-option-${instrument.id}`} className="stock-picker-option" role="option"
                  aria-selected={instrument.id === active?.id} onClick={() => select(instrument)}>
                  <strong>{instrument.symbol}</strong>
                  {instrument.name !== instrument.symbol && <span className="stock-picker-name">{instrument.name}</span>}
                  {instrument.id === selected?.id && <span className="stock-picker-current">当前标的</span>}
                </div>
              ))}
            </div>
          ))}
        </div>
        <p className="stock-picker-keys" id={`${id}-keys`}>↑ ↓ 选择 · Enter 确认 · Esc 关闭</p>
      </dialog>
    </>
  );
}
