import type { KeyboardEvent } from 'react';

type Tab<Value extends string> = {
  name: Value;
  label: string;
  id: string;
  target: string;
};

export function TabList<Value extends string>({ label, tabs, selected, onSelect }: {
  label: string;
  tabs: readonly Tab<Value>[];
  selected: Value;
  onSelect: (value: Value) => void;
}) {
  function handleKey(event: KeyboardEvent<HTMLButtonElement>, index: number) {
    const count = tabs.length;
    let next: number;
    switch (event.key) {
      case 'ArrowLeft': next = (index + count - 1) % count; break;
      case 'ArrowRight': next = (index + 1) % count; break;
      case 'Home': next = 0; break;
      case 'End': next = count - 1; break;
      default: return;
    }

    event.preventDefault();
    const tab = tabs[next];
    onSelect(tab.name);
    const button = event.currentTarget.ownerDocument.getElementById(tab.id);
    button?.focus({ preventScroll: true });
    button?.scrollIntoView({ block: 'nearest', inline: 'nearest' });
  }

  return <div className="ui-tabs" role="tablist" aria-label={label}>
    {tabs.map((tab, index) => (
      <button key={tab.id} id={tab.id} type="button" className="ui-tab" role="tab" aria-controls={tab.target}
        aria-selected={selected === tab.name} tabIndex={selected === tab.name ? 0 : -1}
        onKeyDown={(event) => handleKey(event, index)} onClick={() => onSelect(tab.name)}>
        {tab.label}
      </button>
    ))}
  </div>;
}
