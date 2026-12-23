import { safeSourceUrl, UtcTime } from '../shared/display';
import type { AgentSourceCheck, AgentTaskStep, AgentWebSearch } from './contract';

const via = { sitemap: '机构网站目录', datacite: 'DataCite', openalex: 'OpenAlex', brave: 'Brave', link: '页内下载链接', revisit: '重访已核对来源' };
const levels = { publisher: '机构发布', curated: '数据整理机构', unknown: '身份待核', same_origin: '原渠道' };
const outcomes = {
  matched: '在容差内', rounded: '仅按公布精度相符', conflict: '读数冲突', unverified: '仅作线索',
  no_data: '无可比数据', unavailable: '未能读取', blocked: '访问受限或已排除',
};

export function WebSources({ search, unit = '' }: { search: AgentWebSearch; unit?: string }) {
  const best = search.candidates.find(c => c.result === 'conflict') ??
    search.candidates.find(c => c.result === 'matched' || c.result === 'rounded');
  return <details className="research-details agent-web-sources">
    <summary>联网检索 · {search.candidates.length} 个候选页面
      {best && <> · {outcomes[best.result]} {best.value} {unit}</>}
    </summary>
    <p className="research-note">{search.query} · {search.indexes.map(index => via[index]).join(' / ')} · <UtcTime value={search.searchedAt} seconds /></p>
    <p className="research-note">按发布机构、指标范围和数据口径判断。相同上游的转发不能视为独立证据。身份待核的页面仅作线索。</p>
    {search.candidates.map(item => {
      const url = safeSourceUrl(item.url);
      if (!url?.startsWith('https://')) return null;
      return <p key={url} className="research-meta">
        <a className="text-link" href={url} target="_blank" rel="noopener noreferrer" title={url}>{new URL(url).hostname} ↗</a>
        <span>{via[item.via]} · {levels[item.trust]}</span>
        <span>{outcomes[item.result]} {item.trust !== 'unknown' && item.value != null && <>{item.value} {unit}</>}</span>
        {item.digest && <span title={item.digest}>{item.format?.toUpperCase()} · SHA-256 {item.digest.slice(0, 12)}…</span>}
      </p>;
    })}
  </details>;
}

export function StepWebSources({ step }: { step: AgentTaskStep }) {
  if (step.status !== 'ok' || !['verify_source', 'search_sources'].includes(step.tool)) return null;
  const output = step.output as { search?: AgentWebSearch; packet?: { check?: AgentSourceCheck } } | null;
  const check = output?.packet?.check;
  const search = check?.search ?? output?.search;
  return search && Array.isArray(search.candidates) && Array.isArray(search.indexes)
    ? <WebSources search={search} unit={check?.unit} /> : null;
}
