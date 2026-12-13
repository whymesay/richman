import { useState } from 'react';
import { Plus, Star } from 'lucide-react';
import { Form, Link, useLoaderData, useLocation } from 'react-router';
import { UtcTime } from '../shared/display';
import { PageHeading } from '../shared/page-heading';
import { SearchField } from '../shared/search-field';
import { StatePanel } from '../shared/states';
import type { loadAnswers } from './api';
import { saveFavorite } from './api';
import type { AnswerSummary } from './contract';
import { Feedback, MethodLabel, Panel, useResearchAction } from './ui';
import './workspace.css';

export function AnswerList({ items, filtered = false }: { items: AnswerSummary[]; filtered?: boolean }) {
  const task = useResearchAction();
  const location = useLocation();
  if (!items.length) return <StatePanel layout="compact" title={filtered ? '没有匹配的问答' : '还没有保存的问答'}
    description={filtered ? '更换关键词，或查看全部记录。' : '在工作台提交问题后，可在这里重新打开原始回答和证据。'}
    actions={filtered && <Link className="secondary-button" to="/workspace/history">清除筛选</Link>} />;
  return <>
    <ol className="research-list">{items.map(item => <li className="research-list-item" key={item.id}>
      <div className="research-row-title">
        <h3><Link className="text-link" to={`/workspace/${encodeURIComponent(item.id)}`}
          state={{ answerSearch: location.pathname === '/workspace/history' ? location.search : '' }}>{item.question}</Link></h3>
        <button type="button" className="button-quiet workspace-favorite" disabled={task.busy} aria-pressed={item.favorite}
          aria-label={`${item.favorite ? '取消收藏' : '收藏'} · ${item.question}`} onClick={() => void task.execute(async () => {
            await saveFavorite(item.id, !item.favorite);
            await task.refresh();
          }, item.favorite ? '已取消收藏。' : '已加入收藏。')}>
          <Star size={15} fill={item.favorite ? 'currentColor' : 'none'} aria-hidden="true" />{item.favorite ? '已收藏' : '收藏'}
        </button>
      </div>
      <p>{item.headline}</p>
      <div className="research-meta"><UtcTime value={item.createdAt} /><MethodLabel method={item.method} />
        <span>{item.evidenceCount} 条原始证据</span></div>
    </li>)}</ol>
    <Feedback {...task} />
  </>;
}

function AnswerFilters({ q, favorites }: { q: string; favorites: boolean }) {
  const [search, setSearch] = useState(q);
  return <Form className="research-actions workspace-filter" role="search" method="get">
    <SearchField name="q" value={search} onValueChange={setSearch} maxLength={240}
      placeholder="搜索问题、回答或标的" aria-label="搜索问答" />
    <label className="research-actions"><input name="favorites" type="checkbox" value="true" defaultChecked={favorites} />只看收藏</label>
    <button className="research-primary" type="submit">搜索</button>
    {(q || favorites) && <Link className="text-link" to="/workspace/history">重置</Link>}
  </Form>;
}

export function AnswerHistoryPage() {
  const { items, hasMore, offset, limit, q, favorites } = useLoaderData<typeof loadAnswers>();
  const page = (start: number) => `?${new URLSearchParams({ q, favorites: String(favorites), offset: String(start) })}`;
  return <>
    <PageHeading title="AI 研究历史" description="按保存时间倒序排列，原始回答和证据会保留当时的版本。">
      <Link className="research-primary" to="/workspace"><Plus size={16} aria-hidden="true" />新的研究问题</Link>
    </PageHeading>
    <div className="research-stack">
      <AnswerFilters key={JSON.stringify([q, favorites])} q={q} favorites={favorites} />
      <Panel title={favorites ? '我的收藏' : '已保存的问答'}>
        <AnswerList items={items} filtered={Boolean(q || favorites || offset)} />
        {(offset > 0 || hasMore) && <nav className="research-actions research-subsection" aria-label="问答分页">
          {offset > 0 && <Link className="secondary-button" to={page(Math.max(0, offset - limit))}>上一页</Link>}
          <span>第 {Math.floor(offset / limit) + 1} 页</span>
          {hasMore && <Link className="secondary-button" to={page(offset + limit)}>下一页</Link>}
        </nav>}
      </Panel>
    </div>
  </>;
}
