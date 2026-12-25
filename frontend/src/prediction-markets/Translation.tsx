import { useEffect, useState, useSyncExternalStore } from 'react';
import { Languages } from 'lucide-react';
import { browserFlag } from '../shared/preferences';
import { readChineseRules, readChineseTitles } from './api';
import type { ChineseTitle, MarketSummary } from './contract';

const preference = browserFlag('richman.prediction.chinese', true);
const cache = new Map<string, { title: ChineseTitle; expires: number }>();

type TitleSource = Pick<MarketSummary, 'question' | 'conditionId' | 'source' | 'eventTitle' | 'eventSlug'>;

export function useTitles(markets: TitleSource[], searching = false) {
  const chinese = useSyncExternalStore(preference.subscribe, preference.snapshot);
  const ids = chinese || searching ? markets.filter(item => item.source === 'polymarket' &&
    [item.question, item.eventTitle].some(text => text && /[a-z]/i.test(text) && !/\p{Script=Han}/u.test(text)))
    .map(item => item.conditionId).join(',') : '';
  const [titles, setTitles] = useState(() => new Map<string, ChineseTitle>());
  const [loading, setLoading] = useState(false);
  const [failed, setFailed] = useState(false);
  const [attempt, retry] = useState(0);
  useEffect(() => {
    const controller = new AbortController();
    const { signal } = controller;
    const next = new Map<string, ChineseTitle>();
    const pending = ids.split(',').filter(Boolean).filter(id => {
      const cached = cache.get(id);
      if (!cached || cached.expires < Date.now()) return true;
      next.set(id, cached.title);
      return false;
    });
    setTitles(new Map(next));
    setLoading(pending.length > 0);
    setFailed(false);
    async function load() {
      for (let i = 0; i < pending.length; i += 50) {
        const batch = pending.slice(i, i + 50);
        try {
          const rows = await readChineseTitles(batch, signal);
          if (signal.aborted) return;
          for (const title of rows) {
            if (!batch.includes(title.conditionId)) continue;
            next.set(title.conditionId, title);
            if (title.question && (!title.eventSlug || title.eventTitle)) {
              cache.set(title.conditionId, { title, expires: Date.now() + 3600_000 });
              if (cache.size > 1500) cache.delete(cache.keys().next().value!);
            }
          }
          setTitles(new Map(next));
          if (batch.some(id => !next.get(id)?.question)) setFailed(true);
        } catch {
          if (signal.aborted) return;
          setFailed(true);
        }
      }
      if (!signal.aborted) setLoading(false);
    }
    void load();
    return () => controller.abort();
  }, [ids, attempt]);

  function display(item: TitleSource) {
    const zh = chinese && titles.get(item.conditionId);
    return {
      question: (zh && zh.question) || item.question,
      eventTitle: (zh && zh.eventSlug === item.eventSlug && zh.eventTitle) || item.eventTitle,
    };
  }
  const control = <div className="market-language">
    {failed && !loading && <button type="button" className="text-link" onClick={() => retry(n => n + 1)}>重试翻译</button>}
    <button type="button" className="secondary-button" aria-label="中文标题" aria-pressed={chinese}
      title={chinese ? '显示原文' : '显示中文'} onClick={() => preference.set(!chinese)}>
      <Languages size={16} aria-hidden="true" />{chinese ? loading ? '翻译中' : '中文' : '原文'}
    </button>
  </div>;
  return { titles, display, control, loading };
}

export function RuleTranslation({ id, original }: { id: string; original: string }) {
  const [attempt, setAttempt] = useState(0);
  const [text, setText] = useState('');
  const [failed, setFailed] = useState(false);
  useEffect(() => {
    if (!attempt || text) return;
    const controller = new AbortController();
    void readChineseRules(id, controller.signal).then(data => {
      if (controller.signal.aborted) return;
      if (data.conditionId === id && data.original === original && data.translation) setText(data.translation);
      else setFailed(true);
    }).catch(() => { if (!controller.signal.aborted) setFailed(true); });
    return () => controller.abort();
  }, [attempt, id, original, text]);
  return <div className="market-translation">
    <button type="button" className="text-link" aria-expanded={!!attempt} onClick={() => {
      setAttempt(n => failed ? n + 1 : n ? 0 : 1);
      setFailed(false);
    }}><Languages size={15} aria-hidden="true" />{failed ? '重试翻译' : attempt ? '收起中文译文' : '翻译结算规则'}</button>
    {attempt > 0 && <div aria-live="polite">
      <p className="market-panel-note">{failed ? '译文暂不可用，请查看原文。' :
        text ? '机器翻译仅供参考，结算以官方原文为准。' : '正在本机翻译，首次使用需下载模型…'}</p>
      {text && <p className="source-text" lang="zh">{text}</p>}
    </div>}
  </div>;
}
