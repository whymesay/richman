import type { ComponentProps, MouseEvent } from 'react';
import { BrandIcon } from './brand-icon';
import './date-field.css';

const newYorkDate = new Intl.DateTimeFormat('en-CA', { timeZone: 'America/New_York' });

export function lastCompleteEasternDate() {
  const today = newYorkDate.format(new Date());
  return new Date(Date.parse(`${today}T00:00:00Z`) - 86_400_000).toISOString().slice(0, 10);
}

function openFallbackPicker(event: MouseEvent<HTMLInputElement>) {
  const input = event.currentTarget;
  if (event.defaultPrevented || input.readOnly || !input.showPicker || CSS.supports('selector(input::-webkit-calendar-picker-indicator)')) return;
  const touchLayout = window.matchMedia('(max-width: 720px), (pointer: coarse)').matches;
  if (!touchLayout && event.clientX - input.getBoundingClientRect().left > 34) return;
  try {
    input.showPicker();
  } catch {
    // The browser can deny the picker in embedded previews. Keep native input handling.
  }
}

export function DateInput({ className, onClick, ...props }: Omit<ComponentProps<'input'>, 'type' | 'children'>) {
  return <span className="ui-date-field">
    <BrandIcon name="calendar" className="ui-date-icon" />
    <input {...props} type="date" className={className ? `field-control ${className}` : 'field-control'} onClick={(event) => {
      onClick?.(event);
      openFallbackPicker(event);
    }} />
  </span>;
}
