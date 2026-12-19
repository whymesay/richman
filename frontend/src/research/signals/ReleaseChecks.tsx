import { Link } from 'react-router';
import { UtcTime } from '../../shared/display';
import { Original } from './Evidence';
import type { ReleaseCheck } from './contract';

export function ReleaseChecks({ rows }: { rows?: ReleaseCheck[] }) {
  if (!rows?.length) return null;
  return <section className="release-checks" aria-label="公告发布后回看">
    <h2>公告发布后回看</h2>
    <p className="signal-caption">
      同源同一时刻的相关公告合并。使用当前缓存，按原文发布时间回看。实时任务另从本机发现后开始，
      可在<Link to="?view=review" className="signal-link">复核进度</Link>中核对。
    </p>
    {rows.map((row, index) => {
      const issuer = row.source === 'nvda';
      const overlap = row.windowStart && rows.some(other => row !== other &&
        row.source === other.source && row.windowStart === other.windowStart);
      return <details key={row.source + row.publishedAt} open={index === 0}>
        <summary>{issuer ? '英伟达' : '美联储'} · <UtcTime value={row.publishedAt} /> · {row.documents.length} 篇
          {overlap && ' · 窗口重复'}</summary>
        {row.documents.map(doc => <div key={doc.url}><Original url={doc.url}>{doc.title}</Original></div>)}
        <p>{row.market ?? '缺少完整的五期数据，暂不计算。'}</p>
        {overlap && <p className="signal-caption">与另一批公告使用同一段市场数据，只能算一次观测。</p>}
        <div className="signal-meta">{row.marketUrls.map((url, i) =>
          <Original url={url} key={url}>{issuer ? (i === 0 ? '费城半导体指数' : '纳斯达克 100') : '财政部利率表'}</Original>)}</div>
        {issuer && <p>{row.filing ?? '尚缺公告后符合条件的单季收入与经营现金流。'}
          {row.filingUrl && <Original url={row.filingUrl}>公司公告</Original>}</p>}
      </details>;
    })}
    <p className="signal-caption">按每个来源最近四批显示。指数从发布后首个收盘算起，利率从发布日之后的首个报价算起。不同批次可能部分重叠。</p>
  </section>;
}
