import type { ComponentProps, MouseEvent } from 'react';
import './date-field.css';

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
    <svg className="ui-date-icon" viewBox="0 0 24 24" width="16" height="16" fill="none" stroke="currentColor"
      strokeWidth="1.7" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
      <rect x="3.5" y="5" width="17" height="15.5" rx="2.5" />
      <path d="M7.5 3v4m9-4v4m-13 3h17" />
    </svg>
    <input {...props} type="date" className={className ? `field-control ${className}` : 'field-control'} onClick={(event) => {
      onClick?.(event);
      openFallbackPicker(event);
    }} />
  </span>;
}
