import { CornerDownLeft, Newspaper } from 'lucide-react';
import { useEffect, useState } from 'react';
import { UtcTime } from '../shared/display';
import { newsArchivePath } from '../shared/newsArchive';
import { readNewsPage } from './api';
import type { ArticlePage } from './contract';

export function NewsJump({ keyword, jump }: { keyword: string; jump: (path: string) => void }) {
  const [page, setPage] = useState<ArticlePage | null>();
  const [attempt, setAttempt] = useState(0);
  useEffect(() => {
    const request = new AbortController();
    const timer = window.setTimeout(() => {
      readNewsPage(keyword ? new URLSearchParams({ q: keyword }) : new URLSearchParams(), {
        signal: AbortSignal.any([request.signal, AbortSignal.timeout(8_000)]),
      }).then(result => {
        if (!request.signal.aborted) setPage(result);
      }).catch(() => {
        if (!request.signal.aborted) setPage(null);
      });
    }, 220);
    return () => {
      window.clearTimeout(timer);
      request.abort();
    };
  }, [keyword, attempt]);
  return <section className="terminal-jump-group">
    <h2>本机新闻档案 · 标题、摘要和正文</h2>
    <button type="button" onClick={() => jump(newsArchivePath(undefined, { q: keyword }))}>
      <Newspaper className="terminal-nav-icon" aria-hidden="true" />
      <span>{keyword ? `查看「${keyword}」全部结果` : '打开新闻档案'}</span>
      <CornerDownLeft className="terminal-jump-arrow" size={14} aria-hidden="true" />
    </button>
    {page === undefined ? <p className="terminal-jump-warning" role="status">正在检索…</p> :
      page === null ? <button type="button" onClick={() => { setPage(undefined); setAttempt(n => n + 1); }}>
        暂时无法读取，重新检索
      </button> :
      !page.items.length ? <p className="terminal-jump-warning" role="status">
        {keyword ? '没有匹配的本地新闻。' : '本机暂无新闻档案。'}</p> :
        page.items.slice(0, 6).map(item => <button className="news-jump-result" key={item.id} type="button"
          onClick={() => jump(newsArchivePath(item, { q: keyword }))}>
          <span>{item.title}</span>
          <small>{item.publisher} · <UtcTime value={item.publishedAt} /> · {item.current
            ? item.origin === 'metadata' ? '暂无正文' : '有正文' : `历史版本 ${item.version}`}</small>
        </button>)}
  </section>;
}
