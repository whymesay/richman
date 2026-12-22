import { useLayoutEffect, useRef, useState } from 'react';
import type { KeyboardEvent, RefObject } from 'react';

// Both chart layouts expand in place. Keep the controls clear of the sticky bar
// and take readers back to their previous spot when they leave the wider view.
export function useExpandedChart(panel: RefObject<HTMLElement | null>) {
  const [expanded, setExpanded] = useState(false);
  const previousScroll = useRef<number | undefined>(undefined);

  useLayoutEffect(() => {
    if (expanded) {
      panel.current?.scrollIntoView({ block: 'start', behavior: 'instant' });
    } else if (previousScroll.current != null) {
      window.scrollTo({ top: previousScroll.current, behavior: 'instant' });
      previousScroll.current = undefined;
    }
  }, [expanded, panel]);

  function toggle() {
    if (!expanded) previousScroll.current = window.scrollY;
    setExpanded(!expanded);
  }

  function onKeyDown(event: KeyboardEvent<HTMLElement>) {
    if (expanded && event.key === 'Escape' && !event.defaultPrevented) {
      event.preventDefault();
      setExpanded(false);
    }
  }

  return { expanded, toggle, onKeyDown };
}
