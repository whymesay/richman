import { useEffect, useId, useRef, useState } from 'react';
import type { FocusEvent, ReactNode, RefObject } from 'react';
import { BrandIcon } from './brand-icon';

type ScrollEdges = 'none' | 'start' | 'middle' | 'end';

function revealTableFocus({ currentTarget: viewport, target }: FocusEvent<HTMLDivElement>) {
  if (!target.matches(':focus-visible') || viewport.scrollWidth <= viewport.clientWidth) return;
  const cell = target.closest('th, td');
  const firstCell = cell?.parentElement?.firstElementChild;
  const table = cell?.closest('table[data-sticky="first"]');
  if (!firstCell || firstCell === cell || table?.parentElement !== viewport) return;

  const visibleStart = firstCell.getBoundingClientRect().right + 4;
  const visibleEnd = viewport.getBoundingClientRect().left + viewport.clientLeft + viewport.clientWidth - 4;
  const { left, right, width } = target.getBoundingClientRect();
  if (left < visibleStart || width > visibleEnd - visibleStart) {
    viewport.scrollLeft += left - visibleStart;
  } else if (right > visibleEnd) {
    viewport.scrollLeft += right - visibleEnd;
  }
}

export function TableFrame({ label, children, className, viewportRef, scrollHint = '可横向滚动查看其余列' }: {
  label: string;
  children: ReactNode;
  className?: string;
  viewportRef?: RefObject<HTMLDivElement | null>;
  scrollHint?: string;
}) {
  const fallbackRef = useRef<HTMLDivElement>(null);
  const viewport = viewportRef ?? fallbackRef;
  const hintId = useId();
  const [edges, setEdges] = useState<ScrollEdges>('none');
  const [scrollsVertically, setScrollsVertically] = useState(false);

  function measure(node: HTMLDivElement) {
    const horizontalRange = node.scrollWidth - node.clientWidth;
    setEdges(horizontalRange <= 1 ? 'none'
      : node.scrollLeft <= 1 ? 'start'
      : node.scrollLeft >= horizontalRange - 1 ? 'end' : 'middle');
    setScrollsVertically(node.scrollHeight - node.clientHeight > 1);
  }

  useEffect(() => {
    const node = viewport.current;
    if (!node) return;
    measure(node);
    const observer = new ResizeObserver(() => measure(node));
    observer.observe(node);
    if (node.firstElementChild) observer.observe(node.firstElementChild);
    return () => observer.disconnect();
  }, [viewport]);

  return <div className={className ? `ui-table-group ${className}` : 'ui-table-group'}>
    {edges !== 'none' && <p className="ui-table-hint" id={hintId}>
      <span className="ui-table-hint-arrow" aria-hidden="true">{edges === 'start' ? '→' : edges === 'end' ? '←' : '↔'}</span>
      {scrollHint}
    </p>}
    <div className="ui-table-frame ui-table-viewport" ref={viewport} role="region" aria-label={label}
      aria-describedby={edges !== 'none' ? hintId : undefined} tabIndex={edges !== 'none' || scrollsVertically ? 0 : undefined}
      data-overflow={edges} onFocus={revealTableFocus} onScroll={(event) => measure(event.currentTarget)}>
      {children}
    </div>
  </div>;
}

type NoticeTone = 'info' | 'success' | 'warning' | 'error';
const noticeIcon = { info: 'info', success: 'check', warning: 'alert', error: 'alert' } as const;

export function Notice({ children, tone = 'info', announce, className }: {
  children: ReactNode;
  tone?: NoticeTone;
  announce?: 'polite' | 'assertive';
  className?: string;
}) {
  return <div className={className ? `ui-notice ${className}` : 'ui-notice'} data-tone={tone}
    role={announce === 'assertive' ? 'alert' : announce === 'polite' ? 'status' : undefined}>
    <BrandIcon className="ui-notice-icon" name={noticeIcon[tone]} />
    <div className="ui-notice-copy">{children}</div>
  </div>;
}
