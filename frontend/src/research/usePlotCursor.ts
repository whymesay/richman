import { useRef, useState } from 'react';
import type { KeyboardEvent, PointerEvent } from 'react';

// The observation is identified by its timestamp. Refreshing a series may add
// earlier observations or move the whole window past a pinned point.
export function usePlotCursor(dates: string[], nearest: (percent: number) => number) {
  const plot = useRef<HTMLDivElement>(null);
  const [date, setDate] = useState<string>();
  const [pinned, setPinned] = useState(false);
  const last = dates.length - 1;
  const cursor = date == null ? -1 : dates.indexOf(date);
  const inspecting = cursor >= 0;
  const selected = inspecting ? cursor : last;
  if (date != null && !inspecting) clear();

  function clear() {
    setPinned(false);
    setDate(undefined);
  }

  function reset() {
    clear();
    plot.current?.focus({ preventScroll: true });
  }

  function locate(index: number) {
    setDate(dates[index]);
    setPinned(true);
    // Focusing a partly visible graph alone can leave its readings above the header.
    plot.current?.focus({ preventScroll: true });
    plot.current?.scrollIntoView({ block: 'center', inline: 'nearest', behavior: 'instant' });
  }

  function indexAt(event: PointerEvent<HTMLDivElement>) {
    const { left, width } = event.currentTarget.getBoundingClientRect();
    return nearest((event.clientX - left) * 100 / width);
  }

  function view(index: number) {
    // Reaching the latest observation resumes following unless explicitly pinned.
    setDate(index === last && !pinned ? undefined : dates[index]);
  }

  function step(event: KeyboardEvent<HTMLDivElement>) {
    switch (event.key) {
      case 'ArrowLeft': case 'ArrowDown': view(Math.max(0, selected - 1)); break;
      case 'ArrowRight': case 'ArrowUp': view(Math.min(last, selected + 1)); break;
      case 'Home': view(0); break;
      case 'End': view(last); break;
      case 'Enter': case ' ':
        if (!event.repeat) {
          if (pinned) clear();
          else { setPinned(true); setDate(dates[selected]); }
        }
        break;
      case 'Escape':
        if (!inspecting) return;
        clear();
        break;
      default: return;
    }
    event.preventDefault();
  }

  const controls = {
    ref: plot,
    onKeyDown: step,
    onPointerDown(event: PointerEvent<HTMLDivElement>) {
      if (event.button !== 0) return;
      const next = indexAt(event);
      if (pinned && cursor === next) return clear();
      setDate(dates[next]);
      setPinned(true);
    },
    onPointerMove(event: PointerEvent<HTMLDivElement>) {
      if (!pinned || event.pointerType === 'touch') view(indexAt(event));
    },
    onPointerLeave(event: PointerEvent<HTMLDivElement>) {
      if (!pinned && event.pointerType === 'mouse') setDate(undefined);
    },
    onPointerCancel: clear,
    onBlur() { if (!pinned) clear(); },
  };
  return { selected, inspecting, pinned, reset, locate, controls };
}
