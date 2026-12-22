import { useLayoutEffect, useRef, useState } from 'react';
import { ArrowUpRight } from 'lucide-react';
import { useRevalidator } from 'react-router';
import { LoadingSkeleton, RetryButton, StatePanel } from '../shared/states';
import { Notice } from '../shared/surfaces';
import { generateBrief } from './api';
import type { Brief, Evidence, Overview, StockNews } from './contract';
import { metricLabels, newsHref } from './display';

type PriceEvidence = Exclude<Evidence, { kind: 'news' }>;

type BriefState =
  | { kind: 'idle' | 'loading' | 'stale' }
  | { kind: 'error'; message: string }
  | { kind: 'ready'; brief: Brief };

const sections = [['observations', '观察'], ['risks', '风险'], ['nextChecks', '下一步核查']] as const;

function Citation({ evidence, article, onSelect }: {
  evidence: Evidence | undefined;
  article: StockNews | undefined;
  onSelect: (evidence: PriceEvidence, source: HTMLButtonElement) => void;
}) {
  if (evidence?.kind === 'bar' || evidence?.kind === 'indicator') {
    const label = evidence.kind === 'bar' ? '日 K' : metricLabels[evidence.metric];
    return (
      <button type="button" className="stock-citation" onClick={(event) => onSelect(evidence, event.currentTarget)}>
        {label} · {evidence.sessionDate}
      </button>
    );
  }

  const href = article ? newsHref(article) : null;
  return href && article ? (
    <a className="stock-citation" href={href} target="_blank" rel="noreferrer" aria-label={`新闻原文 · ${article.publisher} · ${article.title}`}>
      <span>新闻原文 · {article.publisher}</span> <ArrowUpRight size={14} aria-hidden="true" />
    </a>
  ) : <span className="stock-citation citation-missing">引用暂不可用</span>;
}

export function useStockBrief(overview: Overview, switching: boolean) {
  const [state, setState] = useState<BriefState>({ kind: 'idle' });
  const activeRequest = useRef<AbortController | null>(null);
  const revalidator = useRevalidator();
  const refreshing = revalidator.state === 'loading';

  // Scope generation and evidence to one snapshot while keeping the instrument's chart mounted.
  useLayoutEffect(() => {
    setState(previous => previous.kind === 'idle' ? previous : { kind: 'idle' });
    return () => {
      activeRequest.current?.abort();
      activeRequest.current = null;
    };
  }, [switching, overview.snapshotId]);

  async function generate() {
    if (switching || refreshing || state.kind === 'stale' || activeRequest.current) return;
    const request = new AbortController();
    activeRequest.current = request;
    setState({ kind: 'loading' });
    try {
      const brief = await generateBrief(overview.instrument.id, overview.snapshotId, request.signal);
      if (request.signal.aborted) return;
      if (brief.snapshotId !== overview.snapshotId) return setState({ kind: 'stale' });
      const ids = new Set(overview.evidence.map(item => item.id));
      if (!sections.every(([key]) => brief[key].every(item => item.evidenceIds.every(id => ids.has(id))))) {
        return setState({ kind: 'error', message: '引用与当前快照不匹配，请重新生成解读。' });
      }
      setState({ kind: 'ready', brief });
    } catch (error) {
      if (request.signal.aborted) return;
      if (error instanceof Response && error.status === 409) {
        setState({ kind: 'stale' });
      } else {
        const message = error instanceof Response && error.status === 502
          ? '解读结果或引用校验失败，请重试。'
          : '解读服务暂不可用，请稍后重试。';
        setState({ kind: 'error', message });
      }
    } finally {
      if (activeRequest.current === request) activeRequest.current = null;
    }
  }

  async function refresh() {
    await revalidator.revalidate();
    setState({ kind: 'idle' });
  }

  return { state, generate, refresh, refreshing };
}

export function StockBrief({ overview, state, switching, refreshing, refreshed, onGenerate, onRefresh, onSelectEvidence }: {
  overview: Overview;
  state: BriefState;
  switching: boolean;
  refreshing: boolean;
  refreshed: boolean;
  onGenerate: () => void;
  onRefresh: () => void;
  onSelectEvidence: (evidence: PriceEvidence, source: HTMLButtonElement) => void;
}) {
  const byEvidenceId = new Map(overview.evidence.map((evidence) => [evidence.id, evidence]));
  const byNewsId = new Map(overview.news.map((article) => [article.id, article]));

  return (
    <section className="stock-brief" aria-labelledby="stock-agent-title">
      <h3 id="stock-agent-title" className="sr-only">Agent 解读</h3>
      {state.kind === 'idle' && (
        <StatePanel layout="compact" title={refreshed && !switching ? '数据已刷新' : '尚未生成解读'}
          description={switching ? '所选标的行情加载后可生成解读。' : '基于当前快照生成观察、风险和下一步核查建议。'}

          announce={refreshed || switching ? 'polite' : undefined}
          actions={<button className="secondary-button" type="button" disabled={switching || refreshing} onClick={onGenerate}>
            {refreshed ? '重新生成解读' : '生成解读'}
          </button>} />
      )}
      {state.kind === 'loading' && <LoadingSkeleton variant="panel" label="正在生成当前标的的解读" />}
      {state.kind === 'stale' && (
        <div className="stock-brief-recovery">
          <Notice tone="warning" announce="assertive">数据快照已更新。刷新数据后可重新生成解读。</Notice>
          <RetryButton onRetry={onRefresh} label="刷新数据" pending={refreshing} disabled={switching} />
        </div>
      )}
      {state.kind === 'error' && (
        <StatePanel kind="error" layout="compact" title="解读生成失败" description={state.message} announce="assertive"
          actions={<RetryButton onRetry={onGenerate} disabled={switching || refreshing} />} />
      )}
      {state.kind === 'ready' && (
        <div className="stock-brief-result" aria-live="polite">
          {state.brief.limitations.length === 0 && sections.every(([key]) => state.brief[key].length === 0) && (
            <StatePanel layout="compact" title="暂无可展示的解读内容" />
          )}
          {sections.map(([key, heading]) => state.brief[key].length > 0 && (
            <section className="stock-brief-section" key={key}>
              <h3>{heading}</h3>
              <ul role="list">{state.brief[key].map((item, index) => (
                <li key={index}>
                  <p>{item.text}</p>
                  <div className="stock-citations" aria-label="引用">
                    {Array.from(new Set(item.evidenceIds), (id) => {
                      const evidence = byEvidenceId.get(id);
                      const article = evidence?.kind === 'news' ? byNewsId.get(evidence.newsId) : undefined;
                      return <Citation key={id} evidence={evidence} article={article} onSelect={onSelectEvidence} />;
                    })}
                  </div>
                </li>
              ))}</ul>
            </section>
          ))}
          {state.brief.limitations.length > 0 && (
            <section className="stock-brief-section brief-limitations">
              <h3>局限</h3>
              <ul>{state.brief.limitations.map((text, index) => <li key={index}>{text}</li>)}</ul>
            </section>
          )}
        </div>
      )}
    </section>
  );
}
