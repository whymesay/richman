import { ArrowUpRight } from 'lucide-react';
import type { ReactNode } from 'react';
import { Link } from 'react-router';
import { readNewsPage } from '../research/api';
import type { ArticleVersion } from '../research/contract';
import { UtcTime, safeSourceUrl } from '../shared/display';
import { newsArchivePath } from '../shared/newsArchive';
import { usePageRefresh } from '../shared/pageRefresh';
import { RetryButton, StatePanel } from '../shared/states';
import type { Overview, StockNews } from './contract';
import { SourceNote, newsHref } from './display';

const sentiments = { positive: '正面', negative: '负面', neutral: '中性' };
const week = 7 * 86_400_000;
type NewsRow = { article: StockNews; archive?: Overview['archivedNews'][string]; local: boolean };

// The archived feed can be newer than the vendor snapshot. Keep its entries
// separate from the evidence available to the brief for that snapshot.
function newsRows({ news, archivedNews }: Overview, local: ArticleVersion[] = []) {
  const rows: NewsRow[] = news.map(article => ({ article, archive: archivedNews?.[article.id], local: false }));
  const ids = new Set(rows.map(row => row.archive?.id));
  const urls = new Set(news.map(item => item.url));
  const headline = (item: StockNews) => item.title.trim() + '\n' + Date.parse(item.publishedAt);
  const titles = new Set(news.map(headline));
  for (const item of local) {
    if (ids.has(item.id) || urls.has(item.url) || titles.has(headline(item))) continue;
    ids.add(item.id);
    urls.add(item.url);
    titles.add(headline(item));
    rows.push({ article: item, local: true, archive: {
      id: item.id, version: item.version, hasBody: item.origin !== 'metadata',
    } });
    if (rows.length === news.length + 6) break;
  }
  return rows.sort((a, b) => Date.parse(b.article.publishedAt) - Date.parse(a.article.publishedAt));
}

async function readLocalNews(instrument: string, signal: AbortSignal) {
  const now = Date.now();
  const date = (time: number) => new Date(time).toISOString().slice(0, 10);
  const params = new URLSearchParams({ instrument, start: date(now - week), end: date(now) });
  const { items } = await readNewsPage(params, { signal, cache: 'no-store' });
  return items.filter(item => {
    const time = Date.parse(item.publishedAt);
    return item.current && item.instruments.includes(instrument) && time >= now - week && time <= now;
  });
}

export function StockNewsPanel({ overview, retryAction, active }: {
  overview: Overview; retryAction: ReactNode; active: boolean;
}) {
  const { instrument, news, newsMeta } = overview;
  const isCrypto = instrument.assetClass === 'crypto';
  const hasNoNewsFeed = isCrypto && news.length === 0 && newsMeta.status === 'empty' && !newsMeta.fetchedAt;
  const unavailable = newsMeta.status === 'unavailable';
  const live = newsMeta.source !== 'demo';
  const local = usePageRefresh<ArticleVersion[] | undefined>(undefined,
    (_, signal) => readLocalNews(instrument.id, signal), active && live ? 60_000 : 0, instrument.id);
  const rows = newsRows(overview, live ? local.data : undefined);
  const loading = live && !local.data && !local.failed;

  return (
    <section className="stock-news" aria-labelledby="stock-news-title">
      <div className="stock-panel-heading">
        <h2 id="stock-news-title">{isCrypto ? '相关新闻' : '个股新闻'}</h2>
        <div className="stock-chart-unit">
          {(!hasNoNewsFeed || live) && '近 7 天'}
          {live && <Link className="text-link" to={newsArchivePath(undefined, { instrument: instrument.id })}>
            本标的档案
          </Link>}
        </div>
      </div>
      {!hasNoNewsFeed && (news.length > 0 || !live) && <SourceNote meta={newsMeta} />}
      {live && local.failed && <div className="stock-archive-status" role="status">
        {local.data?.length ? '本地档案刷新失败，已保留上次结果。' : '暂时无法读取本地档案。'}
        <RetryButton onRetry={local.retry} disabled={local.paused} pending={local.retrying} label="重读档案" />
      </div>}
      {unavailable && rows.length > 0 && <div className="stock-archive-status">新闻源暂不可用{retryAction}</div>}
      {rows.length > 0 ? (
        <ul className="stock-news-list" role="list">
          {rows.map(({ article, archive, local }) => {
            const href = local ? safeSourceUrl(article.url) : newsHref(article);
            return (
              <li key={`${local ? 'local' : 'feed'}:${article.id}`}>
                <h3>
                  {href ? <a className="text-link" href={href} target="_blank" rel="noreferrer">{article.title} <ArrowUpRight size={14} aria-hidden="true" /></a> : article.title}
                </h3>
                <p className="stock-news-byline">
                  <span>{local && '本地档案 · '}{article.publisher} · <UtcTime value={article.publishedAt} /></span>
                  {archive && <Link to={newsArchivePath(archive, { instrument: instrument.id })}
                    aria-label={`${archive.hasBody ? '阅读正文' : '查看采集状态'} · ${article.title}`}>
                    {archive.hasBody ? '阅读正文' : '采集状态'}
                  </Link>}
                </p>
                {article.providerSentiment && <p className="stock-news-sentiment" data-sentiment={article.providerSentiment}>来源情绪 {sentiments[article.providerSentiment]}</p>}
              </li>
            );
          })}
        </ul>
      ) : loading ? <p className="stock-archive-status" role="status">正在读取本地档案…</p>
        : (!local.failed || unavailable) && <StatePanel layout="compact" kind={unavailable ? 'error' : 'empty'}
          title={hasNoNewsFeed && !live ? '该交易对暂未接入新闻' : unavailable ? '新闻暂不可用' : '近 7 天暂无新闻'}
          actions={unavailable ? retryAction : undefined} />}
    </section>
  );
}
