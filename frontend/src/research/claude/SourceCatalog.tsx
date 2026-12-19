import { useEffect, useState } from 'react';
import { Link } from 'react-router';
import { UtcTime } from '../../shared/display';
import { DataTable } from '../ui';
import { isCompany, loadSources, path } from './api';
import type { SourceCard, ResearchPreview } from './contract';

export const sourceNames: Record<SourceCard['provider'], string> = {
  etf: '美联储 ETF 交易', h41: 'FRED 联储周报', tips: 'TIPS 实际利率', treasury: '美债曲线', fred: 'FRED 月度', fomc: '美联储日历', cftc: 'CFTC 持仓', tic: 'TIC 资金', local: '本地计算',
  microsoft_ir: '微软公告', apple_ir: '苹果公告', micron_ir: '美光公告', nvidia_ir: '英伟达公告', sec: 'SEC 财报',
};
export const availability = { ready: '可手动同步', cooldown: '冷却中', quota: '额度不足', disabled: '未启用' };
const states = { ok: '已核验', empty: '未同步', refreshing: '同步中', unavailable: '上次同步失败' };

export function requestCount({ minRequests, maxRequests }: Pick<SourceCard, 'minRequests' | 'maxRequests'>) {
  return minRequests === maxRequests ? String(minRequests) : minRequests + '–' + maxRequests;
}

export function SourceCatalog({ view }: { view: ResearchPreview }) {
  const [open, setOpen] = useState(false);
  const [sources, setSources] = useState<SourceCard[] | null>(null);
  const [error, setError] = useState(false);
  useEffect(() => {
    if (!open) return;
    const controller = new AbortController();
    setSources(null);
    setError(false);
    loadSources(controller.signal).then(rows => {
      if (!controller.signal.aborted) setSources(rows);
    }).catch(() => {
      if (!controller.signal.aborted) setError(true);
    });
    return () => controller.abort();
  }, [open, view]);
  if (!view.publicUsage.ledgerValid) return <p className="research-muted">用量记录异常，暂不显示数据源用量。</p>;
  return <details className="research-details claude-sources" onToggle={event => setOpen(event.currentTarget.open)}>
    <summary>数据源与同步用量 · 今日剩余 {view.publicUsage.remaining} 次请求</summary>
    {error ? <p role="alert">无法读取来源，收起后重新展开可重试。</p> : !sources ? <p>正在读取本机归档…</p> : <>
      <DataTable caption="公开数据源与同步用量" stickyFirst numericColumns={[4, 5]}
        labels={['来源', '最新观测', '核验 / 采集时间', '同步条件', '预计请求', '今日请求 / 正文']}>
        {sources.map(row => <tr key={row.provider + row.subject}>
          <th scope="row"><Link className="text-link" to={path + '?' + new URLSearchParams(isCompany(row.focus)
            ? { focus: row.focus, instrument: row.subject } : { focus: row.focus })}>{sourceNames[row.provider]}{row.provider === 'sec' ? ' · ' + row.subject : ''}</Link></th>
          <td>{row.latestDates.join('、') || '—'}</td>
          <td>{states[row.state]} {row.checkedAt && <UtcTime value={row.checkedAt} />}
            {row.fetchedAt && row.fetchedAt !== row.checkedAt && <div className="research-muted">采集 <UtcTime value={row.fetchedAt} /></div>}</td>
          <td>{availability[row.availability]}
            {row.availability === 'cooldown' && row.nextAttempt && <div><UtcTime value={row.nextAttempt} /></div>}</td>
          <td className="table-number">{requestCount(row)} 次</td>
          <td className="table-number">{row.requestsToday} 次 / {(row.bodyBytesToday / 1024).toFixed(1)} KiB</td>
        </tr>)}
      </DataTable>
      <p className="research-muted">点击来源查看证据，不会自动同步。预计请求按成功获取计算，失败的尝试也会计入额度。
        这里仅统计公开同步缓存。美债与议息、净仓对照共用收益率，同一发行人公告的分析共用一次下载。时间及额度按 UTC 计算。</p>
    </>}
  </details>;
}
