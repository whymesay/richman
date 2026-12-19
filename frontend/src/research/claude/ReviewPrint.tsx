import { useEffect, useState } from 'react';
import { createPortal, flushSync } from 'react-dom';
import { safeSourceUrl } from '../../shared/display';
import { amount, period } from './factFormat';
import type { PublicFact, ResearchReview } from './contract';
import { labels } from './exportReading';
import { topics } from './topics';
import { isCompany } from './api';
import './review-print.css';

export const reviewStatus = { changed: '证据有变化', unchanged: '证据未变', unavailable: '暂不能比对' } as const;
export const checkStatus = { new_period: '新一期', revision: '同期间数值变化', metadata: '来源更新', unchanged: '未变化', unmatched: '暂无可比值' };
const number = new Intl.NumberFormat('zh-CN', { signDisplay: 'exceptZero', maximumFractionDigits: 3 });
const utc = (stamp: string) => stamp.slice(0, 16).replace('T', ' ') + ' UTC';

function FollowUp({ report }: { report: ResearchReview }) {
  const { nextCurve, nextInflation, cashBaseline, nextQuarter } = report;
  if (nextCurve) {
    const { anchor, observations, status, originalPairs, followingPairs, points } = nextCurve;
    if (status === 'missing' || status === 'revised') return <>起点缺失或数值已有修订，暂停固定窗口对照。</>;
    const start = points[0];
    return <>{anchor} 为起点。{start && <>两年期收益率 {start.twoYearPct}%，十年期收益率 {start.tenYearPct}%。</>}
      {observations ? '随后五个报价间隔已收录 ' + observations + ' 个。' : '等待后续五个报价间隔。'}
      {([['原窗口', originalPairs], ['后续窗口', followingPairs]] as const).map(([title, pairs]) => {
        if (!pairs || pairs.length !== 6) return null;
        const change = (k: 'nominalPct' | 'realPct' | 'compensationPct') =>
          number.format(Math.round((pairs[5][k] - pairs[0][k]) * 1e8) / 1e6);
        return <span key={title}>{title}十年期名义收益率变化 {change('nominalPct')} bp，
          其中实际收益率 {change('realPct')} bp，通胀补偿代理 {change('compensationPct')} bp。</span>;
      })}
      {(originalPairs || followingPairs) && '实际利率为事后配对，补偿代理含风险及流动性溢价。'}</>;
  }
  if (nextInflation) {
    const { baseline, observations, status } = nextInflation;
    const current = observations[0];
    const revised = current && (current.cpi !== baseline.cpi || current.unemployment !== baseline.unemployment);
    return <>原观测月 {baseline.month.slice(0, 7)}，季调 CPI 指数 {baseline.cpi}，失业率 {baseline.unemployment}%。
      {revised && '基月数值已修订。'}{status === 'missing' ? '缺少可比月份，暂停固定窗口对照。' :
        observations.length === 1 ? '等待此后三个月的成对观测。' :
        '此后三个月已收录 ' + Math.max(0, observations.length - 1) + ' 个月。'}
      {observations.slice(1).map(p => <span key={p.month}>{p.month.slice(0, 7)} 的 CPI 为 {p.cpi}，失业率为 {p.unemployment}%。</span>)}</>;
  }
  if (cashBaseline) {
    return <>{[cashBaseline, nextQuarter].map(q => {
      if (!q || q.profit <= 0 || q.priorProfit <= 0) return null;
      const current = q.cash / q.profit * 100;
      const prior = q.priorCash / q.priorProfit * 100;
      return <span key={q.quarter}>{q.quarter} 单季自由现金流占净利润 {current.toFixed(2)}%，
        上年同期为 {prior.toFixed(2)}%，同比变化 {number.format(current - prior)} 个百分点。</span>;
    })}{!nextQuarter && '尚无下一季可比数据。'}</>;
  }
  return <>按原核查项跟踪可唯一匹配的观测。数值变动不代表原假设得到验证。</>;
}

function Figure({ fact }: { fact: PublicFact }) {
  const url = safeSourceUrl(fact.url);
  return <>{url ? <a href={url}>{amount(fact)}</a> : amount(fact)}<small>{period(fact)}</small></>;
}

function Sheet({ report, page, count, stamp }: { report: ResearchReview; page: number; count: number; stamp: string }) {
  const { subject, focus, model, createdAt, checks, evidence } = report;
  return <article>
    <header><b>Richman</b><span>公开投研　/　研判复核</span><span>{page}　/　{count}</span></header>
    <h1>{isCompany(focus) && subject + '　'}{topics[focus]}<small>{reviewStatus[evidence]}</small></h1>
    <div className="paper-meta">研判于 {utc(new Date(createdAt).toISOString())}　·　Claude Code 回执模型　{model}</div>
    {(Object.keys(labels) as (keyof typeof labels)[]).map(k => <section key={k}>
      <h2>{labels[k]}<small>{report[k].refs.join('　')}</small></h2>
      <p>{report[k].text}</p>
    </section>)}
    <section className="paper-update"><h2>本机复核</h2><p><FollowUp report={report} /></p></section>
    {checks.length > 0 && evidence !== 'unavailable' && <table>
      <caption>核查项观测对照</caption>
      <thead><tr><th>指标与口径</th><th>留档时最新</th><th>本机最新</th><th>进度</th></tr></thead>
      <tbody>{checks.map(c => <tr key={c.previousRef}>
        <td>{c.previousRef}　{c.previous.label}<small>{c.previous.basis}</small></td>
        <td><Figure fact={c.previous} /></td><td>{c.current ? <Figure fact={c.current} /> : '—'}</td>
        <td>{checkStatus[c.change]}</td>
      </tr>)}</tbody>
    </table>}
    <footer>
      <p>编号对应原留档。对照表只列后续核查所引指标，采用各版本最新一期。带下划线的数值可打开来源。
        本机复核使用已存数据，打印时不更新外部来源。新观测不代表判断成立。</p>
      <div>留档 {report.id}　·　打印于 {utc(stamp)}</div>
    </footer>
  </article>;
}

export function ReviewPrint({ reports }: { reports: ResearchReview[] }) {
  const [stamp, setStamp] = useState('');
  useEffect(() => {
    const prepare = () => flushSync(() => setStamp(new Date().toISOString()));
    const finish = () => setStamp('');
    window.addEventListener('beforeprint', prepare);
    window.addEventListener('afterprint', finish);
    return () => {
      window.removeEventListener('beforeprint', prepare);
      window.removeEventListener('afterprint', finish);
    };
  }, []);
  if (!reports.length) return null;
  return <>
    <button type="button" className="button-quiet" onClick={() => window.print()}>打印复核简报 · {reports.length} 份</button>
    {stamp && createPortal(<div className="review-print" lang="zh-CN">
      {reports.map((r, i) => <Sheet key={r.id} report={r} page={i + 1} count={reports.length} stamp={stamp} />)}
    </div>, document.body)}
  </>;
}
