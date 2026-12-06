import type { ComponentPropsWithRef } from 'react';
import './search-field.css';

type SearchFieldProps = Omit<ComponentPropsWithRef<'input'>, 'defaultValue' | 'onChange' | 'value' | 'type'> & {
  type?: 'search' | 'text';
  value: string;
  onValueChange: (value: string) => void;
  clearLabel?: string;
};

export function SearchIcon() {
  return <svg className="ui-search-icon" width="18" height="18" viewBox="0 0 24 24" fill="none"
    stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" aria-hidden="true">
    <circle cx="10.5" cy="10.5" r="5.5" /><path d="m15 15 4 4" />
  </svg>;
}

export function SearchField({ className, clearLabel = '清除搜索', type = 'search', value, onValueChange, ...input }: SearchFieldProps) {
  return <div className="ui-search-field">
    <SearchIcon />
    <input autoComplete="off" enterKeyHint="search" type={type} {...input} value={value}
      className={className ? `field-control ${className}` : 'field-control'} onChange={(event) => onValueChange(event.currentTarget.value)} />
    {value && !input.disabled && !input.readOnly && <button type="button" className="ui-search-clear" aria-label={clearLabel}
      onClick={(event) => {
        event.currentTarget.parentElement?.querySelector('input')?.focus({ preventScroll: true });
        onValueChange('');
      }}>
      <svg width="15" height="15" viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeWidth="1.5" strokeLinecap="round" aria-hidden="true">
        <path d="m5 5 6 6m0-6-6 6" />
      </svg>
    </button>}
  </div>;
}
