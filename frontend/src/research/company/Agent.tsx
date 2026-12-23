import { useEffect, useRef, useState } from 'react';
import { Link } from 'react-router';
import { UtcTime } from '../../shared/display';
import { Panel } from '../ui';
import { automate, follow, priorStudy } from './api';
import { Source, useBook } from './common';
import { companyPath } from './contract';
import type { Study, Topic } from './contract';
import { References, Scenarios } from './RecordBody';

const topics = { event: '事件影响', business: '业务与壁垒', thesis: '研究假设', risk: '反面证据', promise: '管理层指引',
  competition: '竞争格局', supply: '上下游影响', review: '经营变化', next: '下次核验', valuation: '估值变量' };
const views = { support: '支持原假设', challenge: '原假设受到挑战', unknown: '证据待积累' };
const issues: Record<string, string> = {
  daily_limit: '今日自动研判额度已用完', attempted: '今天已尝试分析这批材料', quota: '公开数据预算不足或采集暂停',
  claude_limit: '网关已暂停或余额不足', claude_unavailable: '网关未连接', claude_busy: '网关忙',
  model_cooldown: '模型服务暂缓调用，本次使用本地规则',
  busy: '研究模型忙', http_error: '模型服务请求失败', connection_failed: '模型服务未连接', timeout: '模型响应超时',
  claude_timeout: '网关响应超时', claude_invalid_response: '网关响应无效', claude_call_limit: '达到单次预算',
  paused: '采集中途暂停或日期已变化', invalid_output: '模型输出未通过引用或格式检查', no_evidence: '未取得可用资料',
  source_error: '研究任务中断', profile: '简介或报价暂缺', news: '新闻读取失败', sec: 'SEC 未更新',
  issuer: '公司披露未更新', financials: '未取得最新财报',
};

export function method(s: Study) {
  return s.method === 'demo' ? '离线样例 · 模拟研判' : s.method === 'rules' ? '规则整理' : 'AI 研判 · ' + s.model;
}

export function AutomationStatus({ expanded }: { expanded: boolean }) {
  const { page, run, busy } = useBook();
  const a = page.agent;
  const { paused, dailyCalls } = a.settings;
  const [limit, setLimit] = useState(dailyCalls === null ? '' : String(dailyCalls));
  const status = page.demo ? '离线演示' : !a.enabled ? '后台未启动' : a.globalPause ? '全局暂停' :
    paused ? '自动研究已暂停' : !a.tracked ? '未跟踪' : a.state === 'running' ? '正在研究' :
      a.state === 'delayed' ? '等待重试' : a.checkedAt ? '自动跟踪中' : '等待首次采集';
  function save(stop: boolean) {
    run(async signal => {
      await automate({ ...a.settings, paused: stop, dailyCalls: stop ? dailyCalls : limit === '' ? null : Number(limit) }, signal);
      return stop ? '已暂停所有公司的新任务' : '自动研究设置已保存';
    });
  }
  return <section aria-label="自动研究状态" className="co-auto" id="company-automation">
    <div className="co-flex">
      <strong>{status}</strong>
      {page.demo ? <small>数据与结论均为虚构，未调用模型</small> :
        <small>{a.provider === 'claude' ? '本机网关 · ' + a.model : a.provider === 'local_model' ? '兼容模型 · ' + a.model : '仅规则整理'} · 今日研判 {a.used} 次 · {dailyCalls === null ? '每日不限' : '每日上限 ' + dailyCalls + ' 次'}</small>}
      {a.checkedAt && <small>上次检查 <UtcTime value={a.checkedAt} /></small>}
      {a.enabled && a.tracked && !paused && !a.globalPause && a.nextAt && a.state !== 'running' &&
        <small>下次检查 <UtcTime value={a.nextAt} /></small>}
      {a.issue && <small className="co-warn">{a.issue.split(',').map(k => issues[k] ?? '自动研判暂不可用').join(' · ')}，已保留历史资料</small>}
    </div>
    {expanded && <div className="co-setup">
      <p>跟踪范围包含持仓、自选、基础关注列表中的指定公司和固定跟踪的公司。每 12 小时检查公开资料，有变化或到复盘日时生成新研判。关闭页面后，运行中的后端仍会继续。</p>
      {!a.enabled ? <p>要启用自动研究，请打开<Link className="text-link" to="/settings?section=features">系统设置 → 功能开关</Link>。如使用 Claude 网关，可能产生费用。</p> :
        <>
          <p>当前范围 · {page.choices.filter(c => c.tracked).map(c => c.instrument.symbol).join('、') || '暂无公司，可固定跟踪当前公司'}</p>
          <p>模型仅接收股票代码、公开资料与历史自动研判。仓位、成本和个人笔记保留在本地。{a.provider ?
            '调用可能计费。所有公司共用可选的每日上限，按 UTC 重置。' : '未配置可用模型，将仅按规则计算指标。'}
            {a.provider === 'claude' && <> 网关遵守已配置的单次、每日和每月额度。 {a.model?.toLowerCase().includes('claude') ? '当前为 Claude 路由。' : '当前路由由系统设置决定。'}</>}</p>
          {a.globalPause && <p className="co-warn">全局暂停中，恢复全局任务后才会继续。</p>}
          <div className="co-flex">
            <label>每日研判次数 <input className="field-control" type="number" min={0} max={24} placeholder="不限" value={limit}
              onChange={e => setLimit(e.target.value)} />（留空不限，0 仅采集）</label>
            <button className="research-primary" disabled={busy || (limit !== '' && !/^([0-9]|1[0-9]|2[0-4])$/.test(limit))}
              onClick={() => save(false)}>{paused ? '启用自动研究' : '保存额度'}</button>
            {!paused && <button className="secondary-button" disabled={busy} onClick={() => save(true)}>暂停自动研究</button>}
            <button className="secondary-button" disabled={busy} onClick={() => run(async signal => {
              await follow(page, signal);
              return a.pinned ? '已取消固定，持仓和自选仍会自动跟踪' : '已固定跟踪 ' + page.instrument.symbol;
            })}>{a.pinned ? '取消固定' : '固定跟踪'} {page.instrument.symbol}</button>
          </div>
        </>}
    </div>}
  </section>;
}

export function Findings({ only, study, empty }: { only?: Topic[]; study?: Study; empty?: string }) {
  const { page } = useBook();
  const report = study ?? page.agent.studies[0];
  const points = report?.assessment.points.filter(p => !only || only.includes(p.topic));
  if (!report || !points?.length) return empty ? <p className="co-blank">{empty}</p> : null;
  return <div className="co-findings">{points.map((p, i) => {
    const peer = p.topic === 'competition' && page.choices.find(c => c.instrument.symbol === p.ticker && c.instrument.id !== page.instrument.id);
    return <div className="co-finding" key={i}>
      <small>{topics[p.topic]}</small>
      <div>{p.text} {peer && <Link className="text-link" to={companyPath(page.instrument.id, 'peers') +
        '&peer=' + encodeURIComponent(peer.instrument.id)}>对比 {p.ticker} ↗</Link>}
        <details><summary>依据 · {p.refs.join(' / ')}</summary>
          {report.evidence.filter(c => p.refs.includes(c.id)).map(c => <div key={c.id} className="co-cite">
            <b>{c.id} · {c.title}</b><p>{c.detail}</p><small>{c.date} · {c.source} <Source url={c.url} /></small>
          </div>)}
        </details>
      </div>
    </div>;
  })}</div>;
}

export function CurrentStudy() {
  const { page } = useBook();
  const [s] = page.agent.studies;
  return <Panel title={s ? method(s) : '自动研究'} action={<Link className="text-link" to={companyPath(page.instrument.id, 'memory')}>复盘记录 ↗</Link>}>
    {s ? <>
      <div className="co-flex"><span className="research-tag" data-tone={s.assessment.view === 'challenge' ? 'warn' : 'quiet'}>
        {views[s.assessment.view]}</span><small>{s.createdAt.slice(0, 10)} · 计划复盘 {s.reviewOn}</small></div>
      <Findings only={['thesis', 'review', 'event', 'risk', 'next']} empty="已归档部分资料，尚无足够证据评价经营趋势。" />
      {s.method === 'rules' && <small>本次仅整理公开数据。历史 AI 判断保留在复盘记录中。</small>}
      {s.method !== 'demo' && <small>自动判断需核实。基于截至 {s.createdAt.slice(0, 10)} 取得的材料，不代表个人意图。</small>}
    </> : <p>首次取得资料后，这里会显示经营变化、可验证的长期假设和反面证据。可在上方「自动研究」查看任务设置。</p>}
  </Panel>;
}

export function StudyArchive() {
  const { page } = useBook();
  const [older, setOlder] = useState<Study[]>([]);
  const [status, setStatus] = useState('');
  const loading = useRef<AbortController | null>(null);
  useEffect(() => () => loading.current?.abort(), []);
  const studies = [...page.agent.studies, ...older];
  const before = studies.at(-1)?.previousId;
  async function loadPrevious(id: string) {
    const controller = new AbortController();
    loading.current = controller;
    setStatus('读取中…');
    try {
      const study = await priorStudy(page, id, controller.signal);
      if (!controller.signal.aborted) { setOlder(items => [...items, study]); setStatus(''); }
    } catch {
      if (!controller.signal.aborted) setStatus('读取失败，请重试');
    }
  }
  return <Panel title="自动复盘记录">
    {studies.map((s, index) => <details className="co-study" key={s.id} open={index === 0}>
      <summary>{s.createdAt.slice(0, 10)} · {method(s)} · {views[s.assessment.view]}</summary>
      <p>计划复盘 {s.reviewOn} · 假设仅代表当时研判，个人记录独立保存。</p>
      <Findings study={s} />
      {s.scenario && <Scenarios value={s.scenario} rolling />}
      <References items={s.evidence} />
    </details>)}
    {!studies.length && <p>后台会保留每次复盘、当时使用的材料及下次核验日。</p>}
    {before && <button className="secondary-button" disabled={status === '读取中…'} onClick={() => loadPrevious(before)}>再看上一次</button>}
    {status && <span role="status">{status}</span>}
  </Panel>;
}

export function HypothesisHistory() {
  const { page } = useBook();
  const history = page.agent.studies.filter(s => s.method !== 'rules');
  const [latest, ...older] = history;
  if (!latest) return <Findings only={['risk', 'next']} empty="暂无可核验的自动假设。模型可用后会从公开资料建立基期。" />;
  return <>
    <div className="co-flex"><span className="research-tag" data-tone={latest.assessment.view === 'challenge' ? 'warn' : 'quiet'}>
      {views[latest.assessment.view]}</span><small>{method(latest)} · {latest.createdAt.slice(0, 10)}</small></div>
    <Findings study={latest} only={['thesis', 'risk', 'next']} />
    {older.length > 0 && <details className="co-refs">
      <summary>历次假设与核验 · {older.length} 次</summary>
      {older.map(s => <section className="co-entry" key={s.id}>
        <b>{s.createdAt.slice(0, 10)} · {views[s.assessment.view]}</b>
        <Findings study={s} only={['thesis', 'review']} />
      </section>)}
    </details>}
  </>;
}
