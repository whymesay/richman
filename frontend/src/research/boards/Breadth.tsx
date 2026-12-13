import type { ScreenerRow } from '../contract';
import './breadth.css';

export function Breadth({ rows, total }: { rows: ScreenerRow[]; total: number }) {
  const moves = rows.flatMap(({ return1Pct }) => return1Pct === null ? [] : [return1Pct]);
  const up = moves.filter(value => value > 0).length;
  const down = moves.filter(value => value < 0).length;
  const flat = moves.length - up - down;
  return <div className="research-meta board-breadth" aria-live="polite" aria-atomic="true">
    <strong>{rows.length} / {total} 个标的</strong>
    {moves.length > 0 && <>
      <span className="board-breadth-line" aria-hidden="true">
        {up > 0 && <span style={{ flex: up, background: 'var(--up)' }} />}
        {flat > 0 && <span style={{ flex: flat, background: 'var(--muted)' }} />}
        {down > 0 && <span style={{ flex: down, background: 'var(--down)' }} />}
      </span>
      <span className="board-breadth-counts">1 期涨跌
        <span className="research-delta" data-direction="up">涨 {up}</span>
        <span>平 {flat}</span>
        <span className="research-delta" data-direction="down">跌 {down}</span>
      </span>
    </>}
    {moves.length < rows.length && <span>缺失 {rows.length - moves.length}</span>}
  </div>;
}
