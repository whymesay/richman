import type { ComponentPropsWithRef } from 'react';
import { BrandIcon } from './brand-icon';
import './search-field.css';

type SearchFieldProps = Omit<ComponentPropsWithRef<'input'>, 'defaultValue' | 'onChange' | 'value' | 'type'> & {
  type?: 'search' | 'text';
  value: string;
  onValueChange: (value: string) => void;
  clearLabel?: string;
};

export function SearchIcon() {
  return <BrandIcon name="search" className="ui-search-icon" />;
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
      <BrandIcon name="close" />
    </button>}
  </div>;
}
