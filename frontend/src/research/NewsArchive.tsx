import { useRef, useState } from 'react';
import type { FormEvent } from 'react';
import { Link, useLoaderData, useSearchParams } from 'react-router';
import { ArrowLeft, ArrowUpRight, RotateCw, Search, SlidersHorizontal } from 'lucide-react';
import { PageHeading } from '../shared/page-heading';
import { DateInput } from '../shared/date-field';
import { safeSourceUrl, UtcTime } from '../shared/display';
import { RefreshNotice, usePageRefresh } from '../shared/pageRefresh';
import { Feedback, Panel, useResearchAction } from './ui';
import { readNewsArchive, retryArticle, retryFailedArticles } from './api';
import type { loadNewsArchive } from './api';
import type { ArticleDetail, ArticlePage, ArticleVersion } from './contract';
import { NewsRetry } from './NewsRetry';
import './news-archive.css';

const states = { pending: '待采集', ready: '已归档', retry: '等待补采', fetching: '采集中', failed: '采集失败' };
const issues: Record<string, string> = {
  blocked_host: '域名解析到非公开地址', virtual_dns: 'DNS 返回保留地址，请检查代理的虚拟地址模式',
  invalid_url: '链接不可用', sec_contact: '请先在新闻与披露中设置 SEC 联系信息',
  too_large: '原文超过大小限制', format: '暂不支持此格式', network: '网络异常', no_body: '未找到可读正文',
  redirect_limit: '重定向次数超限',
};
const path = '/intelligence/news';

function issueLabel(issue: string) {
  if (/^http_\d{3}$/.test(issue)) return `来源返回 HTTP ${issue.slice(5)}`;
  return issues[issue] ?? '采集异常';
}

function ArchiveStats({ stats }: { stats: ArticlePage['stats'] }) {
  const [query] = useSearchParams();
  const active = query.get('state');
  const counts = Object.keys(states) as ArticleVersion['state'][];
  const total = counts.reduce((sum, key) => sum + stats.counts[key], 0);
  if (!total) return null;
  return <section className="news-stats" aria-label="全库采集概况">
    <div className="news-meta">
      <strong>全库 {total} 篇</strong>
      <span>当前有正文 {stats.withBody} 篇</span>
      <span>共 {stats.versions} 个版本</span>
    </div>
    <nav aria-label="按采集状态筛选">
      {counts.map(state => {
        const next = new URLSearchParams(query);
        next.delete('offset');
        if (active === state) next.delete('state'); else next.set('state', state);
        return <Link key={state} to={`?${next}`} preventScrollReset
          aria-current={active === state ? 'true' : undefined} data-state={state}>
          {states[state]} <strong>{stats.counts[state]}</strong>
        </Link>;
      })}
    </nav>
    {stats.virtualDns + stats.blockedHosts > 0 && <p className="news-diagnostic">
      {stats.virtualDns + stats.blockedHosts} 篇因地址校验失败未发起请求。
      {stats.virtualDns > 0 ? '本机 DNS 返回了保留网段的地址，请检查代理的虚拟地址模式。' : '请检查来源网站的 DNS 解析。'}
      <span className="news-help">恢复公网解析后可在文章中补采。</span>
    </p>}
  </section>;
}

// Keep the source text as text, including HTML-looking strings and search metacharacters.
function phrase(query: URLSearchParams) {
  const q = query.get('q')?.trim();
  return q ? new RegExp(q.replace(/[.*+?^${}()|[\]\\]/g, '\\$&'), 'iu') : null;
}

function Highlight({ text, match }: { text: string; match: RegExp | null }) {
  const hit = match?.exec(text);
  if (!hit) return text;
  return <>{text.slice(0, hit.index)}<mark>{hit[0]}</mark>{text.slice(hit.index + hit[0].length)}</>;
}

function ArchiveFilters() {
  const [query, setQuery] = useSearchParams();
  const form = useRef<HTMLFormElement>(null);
  const [expanded, setExpanded] = useState(false);
  const [error, setError] = useState('');
  const field = (name: string) => ({ name, defaultValue: query.get(name) ?? '' });
  const applied = ['instrument', 'source', 'topic', 'state', 'start', 'end'].filter(name => query.get(name));

  function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const next = new URLSearchParams();
    for (const [name, value] of new FormData(event.currentTarget)) {
      if (typeof value === 'string' && value.trim()) next.set(name, value.trim());
    }
    const start = next.get('start');
    const end = next.get('end');
    if (start && end && start > end) {
      setExpanded(true);
      setError('发布止日不能早于发布起日。');
      return;
    }
    setExpanded(false);
    setQuery(next);
  }

  return <Panel title="检索档案" action={<div className="research-actions">
    <Link className="text-link" to={path} onClick={() => { form.current?.reset(); setError(''); }}>清除筛选</Link>
    <button type="button" className="text-link news-toggle"
    aria-expanded={expanded} aria-controls="news-advanced" onClick={() => setExpanded(!expanded)}>
    <SlidersHorizontal size={14} />{expanded ? '收起筛选' : '展开筛选'}{applied.length ? `（${applied.length}）` : ''}
    </button>
  </div>}>
    <form ref={form} className="news-filters" method="get" onSubmit={submit} onChange={() => setError('')}>
      <label className="research-field"><span>全文检索</span><input type="search" aria-label="全文检索" maxLength={150} {...field('q')} placeholder="检索标题、摘要或正文" /></label>
      <div id="news-advanced" data-expanded={expanded}>
        <label className="research-field">标的 ID<input {...field('instrument')} placeholder="XNAS:NVDA" maxLength={80} /></label>
        <label className="research-field">来源<input {...field('source')} placeholder="发布机构或数据源" maxLength={120} /></label>
        <label className="research-field">行业与主题<select {...field('topic')}><option value="">全部主题</option>
          {['半导体', '存储', '利率', '通胀与就业', '加密货币', '财报与公告'].map(v => <option key={v}>{v}</option>)}
        </select></label>
        <label className="research-field">采集状态<select {...field('state')}><option value="">全部状态</option>
          {Object.entries(states).map(([key, label]) => <option key={key} value={key}>{label}</option>)}
        </select></label>
        <label className="research-field">发布起日<DateInput {...field('start')} max="9999-12-31" /></label>
        <label className="research-field">发布止日<DateInput {...field('end')} max="9999-12-31" /></label>
      </div>
      {!expanded && applied.length > 0 && <span className="news-applied">{applied.map(name => {
        const value = query.get(name)!;
        if (name === 'state') return states[value as keyof typeof states];
        return name === 'start' ? value + ' 起' : name === 'end' ? value + ' 止' : value;
      }).join(' · ')}</span>}
      {error && <p role="alert" className="news-diagnostic">{error}</p>}
      <button className="research-primary" type="submit"><Search size={15} />检索</button>
    </form>
  </Panel>;
}

function pausedSource(page: ArticlePage, item: ArticleVersion) {
  return !page.aihotEnabled && item.sources.length > 0 && item.sources.every(source => source.startsWith('aihot'));
}

function RetryFailed({ page, task }: { page: ArticlePage; task: ReturnType<typeof useResearchAction> }) {
  const [review, setReview] = useState('');
  const candidates = page.enabled ? page.items.filter(item => item.current && item.state === 'failed' &&
    item.origin === 'metadata' && !item.prioritized && !pausedSource(page, item)) : [];
  const signature = candidates.map(item => [item.id, item.version, item.issue].join(':')).join(',');
  const expanded = !!signature && signature === review;
  function enqueue(items: ArticleVersion[]) {
    void task.execute(async () => {
      const { queued, skipped } = await retryFailedArticles(items);
      setReview('');
      await task.refresh();
      return `${queued} 篇已加入补采队列。` + (skipped ? `状态、版本或来源有变化，已跳过 ${skipped} 篇。` : '');
    });
  }
  return <>
    {!!candidates.length && <div className="news-retry">
      <button className="text-link" type="button" aria-expanded={expanded} disabled={task.busy}
        onClick={() => { task.clearFeedback(); setReview(expanded ? '' : signature); }}>
        <RotateCw size={14} aria-hidden />补采本页失败正文（{candidates.length}）
      </button>
      {expanded && <NewsRetry key={signature} candidates={candidates} busy={task.busy}
        onConfirm={enqueue} onCancel={() => setReview('')} />}
    </div>}
    <Feedback {...task} />
  </>;
}

function Article({ item, page, exhausted, task }: {
  item: ArticleDetail; page: ArticlePage; exhausted: boolean; task: ReturnType<typeof useResearchAction>;
}) {
  const paused = pausedSource(page, item);
  const enabled = page.enabled && !paused;
  const [query, setQuery] = useSearchParams();
  const back = new URLSearchParams(query);
  back.delete('id');
  back.delete('version');
  const awaitingBody = enabled && item.current && (item.state === 'fetching' || (!exhausted && item.state === 'pending'));
  const latest = new URLSearchParams(query);
  latest.delete('version');
  const href = safeSourceUrl(item.url);
  const match = phrase(query);
  return <Panel title="归档原文" action={<Link className="text-link" to={`${path}?${back}`}><ArrowLeft size={15} />返回结果</Link>}>
    <article className="news-reader">
      <div className="news-meta">
        <span>{item.publisher}</span>{item.author && <span>{item.author}</span>}
        <span>发布于 <UtcTime value={item.publishedAt} /></span>
        {href && <a href={href} className="text-link" target="_blank" rel="noreferrer">来源网页<ArrowUpRight size={14} /></a>}
      </div>
      <h2><Highlight text={item.title} match={match} /></h2>
      <div className="news-meta">
        <label className="research-field"><span>历史版本</span><select value={item.version} onChange={event => {
          const next = new URLSearchParams(query);
          next.set('version', event.target.value);
          setQuery(next);
        }}>
          {item.versions.map((version, index) => <option key={version} value={version}>版本 {version}{index === 0 && ' · 最新'}</option>)}
        </select></label>
        <span><UtcTime value={item.capturedAt} seconds /> 归档</span>
        <span>{{ page: '网页正文', feed: '订阅正文', metadata: '仅有元数据' }[item.origin]}</span>
        {enabled && item.current && item.state !== 'fetching' && !item.prioritized &&
          <button className="text-link" disabled={task.busy} onClick={() => void task.execute(async () => {
            await retryArticle(item.id);
            await task.refresh();
          }, '已加入采集队列。')}><RotateCw size={14} />{item.state === 'pending' ? '优先采集' : item.body ? '重新采集' : '补采正文'}</button>}
      </div>
      <Feedback {...task} />
      {page.enabled && paused && item.current && <p className="research-note">该文章只来自 AIHOT，来源已停用。
        <Link className="text-link" to="/settings?section=features">查看采集开关</Link></p>}
      {!item.current && <p className="research-note">当前显示历史版本，原始内容已保留。{' '}
        <Link className="text-link" to={`?${latest}`}>查看最新版本</Link></p>}
      {item.current && item.state !== 'ready' && <p className="research-note">{states[item.state]}
        {item.prioritized && item.state === 'pending' && ' · 已优先排队'}
        {item.issue && ` · ${issueLabel(item.issue)} · 已尝试 ${item.attempts} 次`}
        {item.state === 'retry' && item.nextAttemptAt && <> · 下次补采 <UtcTime value={item.nextAttemptAt} /></>}</p>}
      {item.summary && <p className="news-summary"><Highlight text={item.summary} match={match} /></p>}
      {item.body && match?.test(item.body) && <button type="button" className="text-link" onClick={() =>
        document.querySelector('.news-body mark')?.scrollIntoView({ block: 'center' })}>定位正文关键词</button>}
      <div className="news-body">{item.body ? <Highlight text={item.body} match={match} /> : (awaitingBody ? '正在等候正文，采集进度将自动刷新。' : '此版本未收录正文。')}</div>
    </article>
  </Panel>;
}

function Result({ item }: { item: ArticleVersion }) {
  const [query] = useSearchParams();
  const match = phrase(query);
  const open = new URLSearchParams(query);
  open.set('id', item.id);
  open.set('version', item.version);
  return <li>
    <Link to={`?${open}`}><Highlight text={item.title} match={match} /></Link>
    <div className="news-meta">
      <span>{item.publisher}</span><UtcTime value={item.publishedAt} />
      {item.instruments.length > 0 && <span>{item.instruments.join(' · ')}</span>}
      <span className="research-tag" data-state={item.current ? item.state : undefined}>{item.current ? states[item.state] : `历史版本 ${item.version}`}</span>
      {item.current && item.issue && <span className="news-diagnostic">{issueLabel(item.issue)}</span>}
      {item.origin !== 'metadata' && (!item.current || item.state !== 'ready') && <span>有正文</span>}
    </div>
    {item.summary && <p><Highlight text={item.summary.slice(0, 180)} match={match} /></p>}
  </li>;
}

export function NewsArchive() {
  const [query] = useSearchParams();
  return <ArchiveView key={query.toString()} query={query} />;
}

function ArchiveView({ query }: { query: URLSearchParams }) {
  const initial = useLoaderData<typeof loadNewsArchive>();
  const task = useResearchAction();
  const source = query.get('source')?.trim().toLowerCase();
  const official = source === 'aihot' || source?.startsWith('aihot:');
  const refresh = usePageRefresh(initial, (_, signal) => readNewsArchive(query, signal), ({ page, article }) => {
    if (task.busy) return 0;
    if (!page.enabled) return null;
    const counts = page.stats?.counts;
    const waiting = article ? article.current && ['pending', 'retry', 'fetching'].includes(article.state)
      : counts?.pending || counts?.retry || counts?.fetching;
    // An official feed can supply its own text even when the page queue is empty.
    if (!waiting) return !article && official && page.aihotEnabled ? 60_000 : null;
    if (article?.state === 'fetching' || counts?.fetching) return 30_000;
    return page.requests >= page.dailyLimit ? 300_000 : 30_000;
  });
  const { page, article } = refresh.data;
  const exhausted = page.enabled && page.requests >= page.dailyLimit;
  const offset = Number(query.get('offset') || 0);
  const sources = new URLSearchParams(query);
  sources.delete('offset');
  if (official) sources.delete('source'); else sources.set('source', 'aihot');
  const toPage = (delta: number) => {
    const params = new URLSearchParams(query);
    params.set('offset', String(offset + delta));
    return `?${params}`;
  };
  return <>
    <PageHeading title="新闻档案" description="检索本机存档的标题、摘要和正文。每篇显示最新的匹配版本，时间均为 UTC。">
      <Link className="secondary-button" to="/intelligence">情报中心</Link>
    </PageHeading>
    <div className="news-status">
      {page.enabled ? <>今日正文请求 {page.requests} / {page.dailyLimit}</> : '当前未启用正文采集，已有存档仍可阅读。'}
      <Link className="text-link" to={page.enabled ? '/settings?section=news' : '/settings?section=features'}>采集设置</Link>
      {!article && (official || page.aihotEnabled) &&
        <Link className="text-link" to={sources.size ? '?' + sources : path}>{official ? '全部来源' : '只看 AIHOT'}</Link>}
      <button className="text-link" type="button" disabled={refresh.retrying || refresh.paused} onClick={refresh.retry}>
        {refresh.retrying ? '正在刷新…' : '刷新状态'}
      </button>
    </div>
    <RefreshNotice subject="新闻档案" refresh={refresh} />
    {exhausted && <p className="research-note">今日请求额度已用完。待采集任务保留在队列中，UTC 零点后继续处理。</p>}
    {article ? <Article task={task} item={article} page={page} exhausted={exhausted} /> : <>
      {page.stats && <ArchiveStats stats={page.stats} />}
      <div className="research-grid news-layout">
        <ArchiveFilters />
        <Panel title="检索结果" action={<span className="research-tag">本页 {page.items.length} 篇</span>}>
          <RetryFailed page={page} task={task} />
          {page.items.length ? <ul className="news-results">{page.items.map(item => <Result key={item.id} item={item} />)}</ul>
            : official ? <p className="research-note">当前筛选下暂无 AIHOT 新闻。
              {page.enabled && page.aihotEnabled ? <>官方订阅使用主动预警的采集额度。订阅内的正文直接归档，不消耗网页请求额度。
                <Link className="text-link" to="/workspace/radar?view=feeds#aihot-feeds">查看订阅进度和剩余额度</Link></>
                : <>请在<Link className="text-link" to="/settings?section=features">系统设置 → 功能开关</Link>
                  检查主动预警、AIHOT 官方订阅和新闻正文归档。</>}
            </p>
            : <p className="research-note">暂无匹配的新闻。请检查采集设置或调整筛选条件。</p>}
          <div className="research-actions">
            {offset > 0 && <Link className="text-link" to={toPage(-Math.min(offset, 20))}>上一页</Link>}
            {page.hasMore && <Link className="text-link" to={toPage(20)}>下一页</Link>}
          </div>
        </Panel>
      </div></>}
  </>;
}
