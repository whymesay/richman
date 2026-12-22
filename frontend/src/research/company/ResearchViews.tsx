import { useState } from 'react';
import { Link, useSearchParams } from 'react-router';
import { newsArchivePath } from '../../shared/newsArchive';
import { ArchiveLink, Panel } from '../ui';
import { eventDraftPath, thesisPath } from '../researchActions';
import { remember } from './api';
import { Add, categories, days, delta, directions, entries, fmt, free, growth, margin, periods, series,
  Source, sources, statuses, useBook } from './common';
import { companyPath } from './contract';
import type { Company, Filing } from './contract';
import { ForecastTable } from './Financials';
import { Findings, HypothesisHistory, method, StudyArchive } from './Agent';
import { RecordBody, References, Scenarios } from './RecordBody';

export function Tracking() {
  const { page } = useBook();
  const reasons = entries(page, 'rationale');
  const promises = entries(page, 'commitment');
  const settled = promises.filter(r => r.data.status !== 'pending');
  return <div className="research-stack">
    <div className="research-grid">
      <Panel title="投资逻辑" action={<Add kind="rationale" />}>
        <HypothesisHistory />
        {reasons.map(r => <RecordBody key={r.id} entry={r} />)}
        {!reasons.length && <p className="co-blank">个人判断可单独补充，自动假设会随新证据复核。</p>}
      </Panel>
      <Panel title="管理层承诺" action={<Add kind="commitment" />}>
        <ForecastTable management />
        <Findings only={['promise']} empty={page.forecasts.some(r => r.source !== 'yahoo') ? undefined :
          '尚未提取到可核对的公开管理层指引。市场预期不计入承诺。'} />
        {promises.length ? <>
          <p>已核验 {settled.length} 项 · 兑现 {settled.filter(r => r.data.status === 'met').length} 项 · 待核验 {promises.length - settled.length} 项</p>
          {promises.sort((a, b) => Number(b.data.status === 'pending') - Number(a.data.status === 'pending') ||
            a.data.due.localeCompare(b.data.due)).map(r => <RecordBody key={r.id} entry={r} />)}
        </> : <p className="co-blank">暂无个人补充。</p>}
      </Panel>
    </div>
    <Panel title="已关联的投资主题" action={<Link className="text-link" to="/thesis">管理投资主题 ↗</Link>}>
      {page.themes.map(t => <div className="co-entry" key={t.id}>
        <Link className="text-link" to={thesisPath(t.id)}>{t.title}</Link> · {statuses[t.status]} · 版本 {t.revision}
        {t.hypotheses.map((h, i) => <p key={i}>{h.text} · {statuses[h.status]}</p>)}
      </div>)}
      {!page.themes.length && <p>在投资主题中加入 {page.instrument.symbol} 后，可在此核对跨公司的判断。</p>}
    </Panel>
  </div>;
}

const kinds = { personal: '个人记录', official: '公告', report: '报道', rumor: '传闻', financial: '财报', commitment: '承诺', review: '复盘' };
export function timeline(page: Company) {
  return [
    ...page.forecasts.filter(r => r.source !== 'yahoo').map(r => ({
      kind: 'commitment' as const, date: r.dated, key: 'range-' + r.period, title: r.period + ' 财季收入指引',
      tag: r.source === 'demo' ? '演示' : '公告',
      detail: <p>{fmt(r.low)} 至 {fmt(r.high)} 百万美元 <Source url={r.url} />
        <Link className="text-link" to={companyPath(page.instrument.id, 'tracking')}>查看核对结果 ↗</Link></p>,
    })),
    ...page.agent.materials.filter(c => c.id.startsWith('news-')).map(c => ({
      kind: 'report' as const, date: c.date, key: c.id, title: c.title, tag: c.detail,
      detail: <p>{c.source} <Source url={c.url} /></p>,
    })),
    ...page.agent.studies.map(s => ({
      kind: 'review' as const, date: s.createdAt.slice(0, 10), key: s.id, title: method(s), tag: '自动',
      detail: <Findings study={s} only={['review', 'event', 'risk', 'next']} />,
    })),
    ...entries(page, 'event').map(entry => ({
      kind: 'personal' as const, date: entry.data.day, key: entry.id, title: entry.data.title,
      detail: <RecordBody entry={entry} />, tag: categories[entry.data.category] + ' · ' + directions[entry.data.direction],
    })),
    ...entries(page, 'review').map(entry => ({
      kind: 'review' as const, date: entry.at.slice(0, 10), key: entry.id, title: entry.data.conclusion.slice(0, 100),
      detail: <RecordBody entry={entry} />, tag: '',
    })),
    ...entries(page, 'commitment').map(entry => ({
      kind: 'commitment' as const, date: entry.data.issued, key: entry.id, title: entry.data.title,
      detail: <RecordBody entry={entry} />, tag: '提出',
    })),
    ...page.events.map(event => ({
      kind: event.nature, date: event.publishedAt.slice(0, 10), key: 'event-' + event.id, title: event.title,
      tag: event.nature === 'rumor' ? '待核实' : event.evidence[0]?.source,
      detail: <><p>{event.reasoning}</p><p>另一种解释 · {event.counterpoint}</p><p>接下来 · {event.nextCheck}</p>
        {event.evidence.map(item => <p key={item.id}>{item.title} <Source url={item.url} /></p>)}
        <div className="co-flex"><ArchiveLink evidence={event.evidence} instrument={page.instrument.id} />
          <Link className="text-link" to={eventDraftPath(event.id)}>关联投资主题 ↗</Link>
        </div></>,
    })),
    ...(['annual', 'quarter'] as const).flatMap(period => series(page.filings, period).map(row => ({
      kind: 'financial' as const, date: row.filed, key: period + row.end, title: row.end + ' ' + periods[period] + (row.filedKnown ? '业绩披露' : '业绩归档'),
      tag: sources[row.source], detail: <><p>{row.reference} · 收入 {fmt(row.revenue)} 百万美元 <Source url={row.url} /></p>
        <Link className="text-link" to={companyPath(page.instrument.id, 'financials') + '&period=' + period}>查看各期指标 ↗</Link></>,
    }))),
  ].sort((a, b) => b.date.localeCompare(a.date));
}

export function Timeline({ compact = false }: { compact?: boolean }) {
  const { page, edit } = useBook();
  const [params, setParams] = useSearchParams();
  const filter = compact ? '' : params.get('filter') ?? '';
  const since = compact ? '' : params.get('since') ?? '';
  const to = compact ? '' : params.get('to') ?? '';
  const change = (key: string, value: string) => {
    const query = new URLSearchParams(params);
    if (value) query.set(key, value); else query.delete(key);
    setParams(query, { preventScrollReset: true, replace: true });
  };
  const rows = timeline(page).filter(r => (!filter || r.kind === filter) && (!since || r.date >= since) && (!to || r.date <= to));
  return <Panel title={compact ? '近期变化' : '重大事件时间线'} action={compact ?
    <Link className="text-link" to={companyPath(page.instrument.id, 'timeline')}>查看时间线 ↗</Link> : <Add kind="event" />}>
    {!compact && <div className="co-flex co-toolbar">
      <select className="field-control" aria-label="事件来源" value={filter} onChange={e => change('filter', e.target.value)}>
        <option value="">全部来源</option>{Object.entries(kinds).map(([k, label]) => <option key={k} value={k}>{label}</option>)}
      </select>
      <label className="research-field">开始日期<input type="date" value={since} max={to || page.today} onChange={e => change('since', e.target.value)} /></label>
      <label className="research-field">结束日期<input type="date" value={to} min={since} max={page.today} onChange={e => change('to', e.target.value)} /></label>
      <Link className="text-link" to={companyPath(page.instrument.id, 'timeline')}>重置</Link>
      {!page.demo && <Link className="text-link" to={newsArchivePath(undefined, { instrument: page.instrument.id })}>本公司新闻档案</Link>}
    </div>}
    <div className="co-timeline">{rows.slice(0, compact ? 4 : undefined).map(row => <details key={row.key}>
      <summary><small>{row.date} · {kinds[row.kind]} {row.tag}</small><b>{row.title}</b></summary>
      {row.detail}
      {!compact && ['report', 'official', 'rumor'].includes(row.kind) &&
        <button className="button-quiet" onClick={() => edit('event', undefined, { title: row.title.slice(0, 160), day: row.date,
          url: page.events.find(e => 'event-' + e.id === row.key)?.evidence[0]?.url ?? page.agent.materials.find(c => c.id === row.key)?.url ?? '' })}>记录个人判断</button>}
    </details>)}</div>
    {!rows.length && <p className="co-blank">当前范围暂无事件。新获取的财报、报道和自动复盘会按日期归档。</p>}
    {!compact && <p>{page.moreEvents && '新闻仅展示最近 100 条。'}<Link className="text-link" to={'/intelligence?' +
      new URLSearchParams({ instrument: page.instrument.id, start: since, end: to })}>查询完整情报归档 ↗</Link></p>}
  </Panel>;
}

function Comparison({ company, peer }: { company: Filing[]; peer: Filing[] }) {
  const { page } = useBook();
  const first = company[0];
  const matches = first ? peer.filter(f => Math.abs(days(f.end, first.end)) <= 31) : [];
  const other = matches.length === 1 ? matches[0] : null;
  if (!first || !other) return <p className="co-blank">暂缺两家公司期末相差不超过 31 天的同期报表。自动研究会为候选同行采集报表。</p>;
  const metrics: [string, (row: Filing, rows: Filing[]) => number | null, string][] = [
    ['收入（百万美元）', r => r.revenue, ''], ['收入同比', (r, rows) => growth(rows, r), '%'],
    ['毛利率', r => margin(r, 'gross'), '%'], ['营业利润率', r => margin(r, 'operating'), '%'],
    ['净利率', r => margin(r, 'net'), '%'], ['自由现金流（百万美元）', free, ''],
  ];
  return <div className="co-scroll"><table><thead><tr><th>经营指标</th><th>{page.instrument.symbol}</th><th>{page.peer?.symbol}</th><th>本公司 − 对方</th></tr></thead>
    <tbody><tr><th>报告期末</th>{[first, other].map((r, i) => <td key={i}>{r.end} · {sources[r.source]} <Source url={r.url} /></td>)}<td>—</td></tr>
      {metrics.map(([label, read, unit]) => {
        const a = read(first, company);
        const b = read(other, peer);
        return <tr key={label}><th>{label}</th><td>{fmt(a, unit)}</td><td>{fmt(b, unit)}</td>
          <td>{delta(a == null || b == null ? null : a - b, unit ? ' 个百分点' : '')}</td></tr>;
      })}</tbody></table></div>;
}

export function Connections() {
  const { page } = useBook();
  const [params, setParams] = useSearchParams();
  const links = entries(page, 'link');
  const period = params.get('period') === 'annual' ? 'annual' : 'quarter';
  const peers = page.choices.filter(c => c.instrument.id !== page.instrument.id);
  function update(key: string, value: string) {
    const next = new URLSearchParams(params);
    next.set(key, value);
    setParams(next, { preventScrollReset: true });
  }
  return <div className="research-stack">
    <Panel title="竞争对手分析" action={<div className="co-flex">
      <select className="field-control" value={period} aria-label="对比口径" onChange={e => update('period', e.target.value)}>
        <option value="quarter">单季</option><option value="annual">全年</option></select>
      <select className="field-control" value={page.peer?.id ?? ''} aria-label="对比公司" onChange={e => update('peer', e.target.value)}>
        <option value="">选择对比公司</option>
        {peers.map(({ instrument: i }) => <option value={i.id} key={i.id}>{i.symbol} · {i.name}</option>)}</select>
    </div>}>
      <Findings only={['competition']} />
      {page.peer ? <>
        <Comparison company={series(page.filings, period)} peer={series(page.peerFilings, period)} />
        <div className="co-flex"><Link className="text-link" to={companyPath(page.peer.id, 'financials')}>查看 {page.peer.symbol} 报表 ↗</Link>
          <button className="button-quiet" onClick={() => update('peer', '')}>取消对比</button></div>
        <p>比较前请核对财年、业务结构及会计口径。差值只反映所列数据。</p>
      </> : <p className="co-blank">选择业务有重叠的公司，对比收入增速、盈利能力和现金流。添加公司关系后可保存判断依据。</p>}
      {links.filter(r => r.data.relation === 'peer').map(r => <div key={r.id}>
        <RecordBody entry={r} /><button className="secondary-button" onClick={() => update('peer', r.data.target)}>对比 {r.data.target.split(':')[1]}</button>
      </div>)}
    </Panel>
    <Panel title="产业链与公司关系" action={<Add kind="link" label="添加公司关系" />}>
      <Findings only={['supply']} />
      {links.some(r => r.data.relation !== 'peer') && <div className="co-chain">{(['supplier', 'self', 'customer'] as const).map(role => <div key={role}>
        <small>{role === 'supplier' ? '上游供应' : role === 'customer' ? '下游需求' : '研究对象'}</small>
        {role === 'self' ? <strong>{page.instrument.symbol}</strong> :
          links.filter(r => r.data.relation === role).length ? links.filter(r => r.data.relation === role).map(r =>
            <Link className="text-link" key={r.id} to={companyPath(r.data.target)}>{r.data.target.split(':')[1]} · {r.data.segment}</Link>) : <span>待补充</span>}
      </div>)}</div>}
      {links.filter(r => r.data.relation !== 'peer').map(r => <RecordBody entry={r} key={r.id} />)}
      <p>自动推断的影响路径有待核实，不代表已签约。未收录的美股可先前往<Link className="text-link" to="/stocks">美股行情</Link>添加。</p>
    </Panel>
  </div>;
}

export function Valuations() {
  const { page, edit } = useBook();
  const annual = series(page.filings, 'annual')[0];
  const latest = page.agent.studies[0];
  const values = entries(page, 'valuation');
  return <Panel title="每股收益与估值情景" action={<Add kind="valuation" />}>
    <Findings only={['valuation']} />
    {latest?.scenario && <><Scenarios value={latest.scenario} rolling /><p>{latest.scenario.note}</p></>}
    <p>期末每股收益 = 基期 EPS × (1 + 年增速)ⁿ，期末价格 = 期末每股收益 × 期末市盈率，折现值 = 期末价格 ÷ (1 + 年折现率)ⁿ。</p>
    <p>仅适用于正盈利假设，n 为预测年数。输入与结果均以美元计，不计股息、税费或汇率变化。相对参考价为折现值与输入股价的差幅，结果仅供情景比较。</p>
    {annual?.eps != null && annual.eps > 0 && <button className="secondary-button" onClick={() => edit('valuation', undefined, {
      eps: String(annual.eps), title: annual.end + ' 年度情景', url: annual.url ?? '',
      note: '基期 ' + annual.end + ' · ' + annual.reference + '。增速和倍数依据：',
    })}>使用 {annual.end} 年度 EPS {fmt(annual.eps)} 新建</button>}
    {values.map(r => <RecordBody key={r.id} entry={r} />)}
    {!values.length && !latest?.scenario && <p className="co-blank">缺少可用的近期美元报价或正滚动 EPS，暂不生成自动估值。</p>}
  </Panel>;
}

export function Memory() {
  const { page, run, busy } = useBook();
  const [question, setQuestion] = useState('从最初的判断到现在，有哪些经营变化和反面证据？');
  const [consent, setConsent] = useState(false);
  const reviews = entries(page, 'review');
  const memos = entries(page, 'memo');
  const archived = page.records.filter(r => r.archived);
  return <div className="research-stack">
    <StudyArchive key={page.agent.studies[0]?.id} />
    <Panel title="个人复盘" action={<Add kind="review" label="补充个人复盘" />}>
      {reviews[0] ? <>
        <p>下次复盘 · {reviews[0].data.due} · {reviews[0].data.nextCheck}</p>
        {reviews.map(entry => <RecordBody key={entry.id} entry={entry} />)}
      </> : <p>个人复盘可选。自动研究计划独立运行。</p>}
    </Panel>
    <Panel title="长期研究记忆">
      <p>从最初判断、最新记录、历史复盘与研判、财报和事件中选取最多 36 条材料。历史研判只作参考。规则摘录按固定顺序整理，AI 研判才会回答问题。</p>
      <References items={page.evidence} preview />
      <div className="co-flex"><button className="secondary-button" disabled={busy || !page.evidence.length} onClick={() => run(async signal => {
        await remember(page, '本期研究材料摘录', false, signal);
        return '已保存本地摘录';
      })}>保存本地摘录</button></div>
      {!page.evidence.length && <p>先记录一条投资逻辑或补充财报。</p>}
      {page.model ? <div className="research-form">
        <label className="research-field">研究问题<input maxLength={160} value={question} onChange={e => setQuestion(e.target.value)} /></label>
        <label><input type="checkbox" checked={consent} onChange={e => setConsent(e.target.checked)} /> 同意将上述材料中的个人记录、历史研判及问题发送给已配置的 {page.model}。可能计费，请核对敏感信息。</label>
        <button className="research-primary" disabled={busy || !question.trim() || !consent || !page.evidence.length}
          onClick={() => run(async signal => {
            setConsent(false);
            await remember(page, question, true, signal);
            return '研判及引用材料已保存';
          })}>生成并保存 AI 研判</button>
      </div> : <p>{page.demo ? '离线样例不发送模型请求。' : <>如需 AI 研判，请先<Link className="text-link" to="/settings?section=models">配置研究模型</Link>。</>}</p>}
      {memos.map(r => <RecordBody key={r.id} entry={r} />)}
    </Panel>
    <Panel title={'已归档记录 · ' + archived.length}>
      {archived.map(entry => <RecordBody key={entry.id} entry={entry} />)}
      {!archived.length && <p>暂无归档。</p>}
    </Panel>
  </div>;
}
