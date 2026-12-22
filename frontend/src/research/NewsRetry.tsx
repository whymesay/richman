import { useEffect, useRef, useState } from 'react';
import { UtcTime } from '../shared/display';
import { checkNewsAddresses } from './api';
import type { AddressCheck, AddressReview, ArticleVersion } from './contract';

const labels: Record<AddressCheck['result'], string> = {
  public: '已解析到公网', virtual_dns: '仍是代理虚拟地址', blocked_host: '非公网地址',
  unavailable: '暂时无法解析', skipped: '状态已变，跳过',
};

const blocked = (article: ArticleVersion) => article.issue === 'blocked_host' || article.issue === 'virtual_dns';

function addressResults(articles: ArticleVersion[], review: AddressReview) {
  const groups = new Map<string, number>();
  const ready = new Set<string>();
  for (const article of articles) {
    const check = review.items.find(item => item.id === article.id && item.version === article.version);
    const result = check?.result ?? 'skipped';
    let host = article.publisher;
    try { host = new URL(article.url).hostname; } catch { /* Fall back to the displayed publisher. */ }
    const label = host + ' · ' + labels[result];
    groups.set(label, (groups.get(label) ?? 0) + 1);
    if (result === 'public') ready.add(article.id);
  }
  return { groups, ready };
}

export function NewsRetry({ candidates, busy, onConfirm, onCancel }: {
  candidates: ArticleVersion[]; busy: boolean; onConfirm: (items: ArticleVersion[]) => void; onCancel: () => void;
}) {
  const request = useRef<AbortController | null>(null);
  const [review, setReview] = useState<AddressReview | null>(null);
  const [checking, setChecking] = useState(false);
  const [failed, setFailed] = useState(false);
  useEffect(() => () => request.current?.abort(), []);
  const affected = candidates.filter(blocked);
  const result = review && addressResults(affected, review);
  const selected = result ? candidates.filter(item => !blocked(item) || result.ready.has(item.id)) : candidates;

  async function check() {
    if (request.current) return;
    const controller = request.current = new AbortController();
    setChecking(true);
    setFailed(false);
    setReview(null);
    try {
      const response = await checkNewsAddresses(affected, AbortSignal.any([controller.signal, AbortSignal.timeout(9000)]));
      if (!controller.signal.aborted) setReview(response);
    } catch {
      if (!controller.signal.aborted) setFailed(true);
    } finally {
      request.current = null;
      if (!controller.signal.aborted) setChecking(false);
    }
  }

  return <div role="group" aria-label="确认批量补采">
    <p>仅处理本页 {candidates.length} 篇仍缺正文的当前版本。按显示顺序排队，使用每日正文请求额度。</p>
    {!!affected.length && <>
      {!review && <p className="news-diagnostic">{affected.length} 篇来源地址未通过校验。请先确认本机已恢复公网解析。</p>}
      <div className="news-check">
        <button type="button" className="text-link" disabled={checking || busy} onClick={check}>
          {checking ? '正在复查…' : '复查本机解析'}
        </button>
        <span>仅查询源站域名，不下载文章，不消耗正文请求额度。</span>
      </div>
      {failed && <p role="alert" className="news-diagnostic">未能完成复查，请稍后重试或刷新采集状态。</p>}
      {review && result && <div role="status">
        <div>复查时间 <UtcTime value={review.checkedAt} /> · {affected.length} 篇中 {result.ready.size} 篇解析正常</div>
        <ul>{[...result.groups].map(([label, count]) => <li key={label}>{label} · {count} 篇</li>)}</ul>
        <p>{selected.length ? '已排除未通过复查的文章。下载时会重新校验每次跳转的地址。' : '本页暂无可补采的文章。'}</p>
      </div>}
    </>}
    <div className="research-actions">
      <button type="button" className="secondary-button" disabled={checking || failed || busy || !selected.length}
        onClick={() => onConfirm(selected)}>
        {busy ? '正在加入…' : result ? '确认加入队列（' + selected.length + '）' : '确认加入队列'}
      </button>
      <button type="button" className="text-link" disabled={busy} onClick={onCancel}>取消</button>
    </div>
  </div>;
}
