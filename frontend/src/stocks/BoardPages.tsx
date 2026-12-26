import { ChevronLeft, ChevronRight } from 'lucide-react';

export function BoardPages({ page, pages, change }: {
  page: number; pages: number; change: (key: string, option: string) => void;
}) {
  if (pages <= 1) return null;
  return <nav className="md-pages" aria-label="行情分页">
    <button type="button" className="secondary-button" disabled={page <= 1}
      onClick={() => change('page', page <= 2 ? '' : String(page - 1))}><ChevronLeft size={14} aria-hidden />上一页</button>
    <span aria-live="polite">第 {page} / {pages} 页</span>
    <button type="button" className="secondary-button" disabled={page === pages}
      onClick={() => change('page', String(page + 1))}>下一页<ChevronRight size={14} aria-hidden /></button>
  </nav>;
}
