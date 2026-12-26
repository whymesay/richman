import { useEffect, useLayoutEffect, useRef, useState } from 'react';
import { ArrowUpRight, CheckCircle2, Clock3, Bot, FilePenLine, Plus } from 'lucide-react';
import { Link, useLoaderData, useNavigate, useNavigation, useRevalidator, useSearchParams } from 'react-router';
import { AssetIcon, instrumentNames } from '../../shared/AssetIcon';
import { FixtureBadge } from '../../shared/display';
import { stockPath } from '../../stocks/contract';
import { RefreshNotice, usePageRefresh } from '../../shared/pageRefresh';
import { DashboardQuotes } from '../DashboardQuote';
import { Panel } from '../ui';
import { CompanyPrice, CompanyPriceProvider } from './CompanyPrice';
import { readCompany } from './api';
import { companyPath } from './contract';
import type { Company } from './contract';
import { Add, BookContext, Due, entries, periods, series, statuses, useBook } from './common';
import { AutomationStatus, CurrentStudy, Findings } from './Agent';
import { Financials, Highlights, Trend } from './Financials';
import { OperatingBridge } from './OperatingBridge';
import { RecordBody } from './RecordBody';
import { RecordDialog } from './RecordDialog';
import type { DialogState } from './RecordDialog';
import { Connections, Memory, Timeline, Tracking, Valuations } from './ResearchViews';
import './company.css';

const tabs = { overview: '研究概览', financials: '财报与预期', tracking: '逻辑与承诺', timeline: '事件时间线',
  peers: '竞争与产业链', valuation: '估值情景', memory: '复盘与记忆' };

const errors: Record<string, string> = {
  research_local_only: '请从本机启动地址操作，检查 RICHMAN_PORT 与浏览器端口是否一致。',
  company_changed: '资料已在其他页面更新。请复制未保存的文字，关闭编辑框并刷新后再试。',
  company_duplicate: '该公司档案、同一期财报或同类关系已存在，请编辑已有记录。',
  company_self_link: '请选择另一家公司。', company_model_changed: '研究模型已变化，请刷新后重新核对。',
  company_model_busy: '模型正在处理其他任务，请稍后再试。', company_sec_config: '请检查 SEC 联系信息与 CIK。',
  company_model_invalid_citations: '研判的引用未通过核对，本次未保存。',
  company_sec_quota: '公开资料请求额度不足或来源暂停，请稍后再试。',
  company_sec_unavailable: '暂时无法读取 SEC，已保留原有报表。', company_sync_wait: '距离上次同步不足一分钟，请稍后重试。',
  company_sec_empty: '未找到可用的美元 GAAP 单季或年报数据，原有报表已保留。',
  company_future_record: '已发生的事项不能使用未来日期。', company_review_due: '下次复盘须晚于今天。',
  invalid_research_input: '请检查必填项、日期范围和来源链接。链接仅支持不含凭据的 HTTP 或 HTTPS 地址。',
};

function Overview() {
  const { page, edit } = useBook();
  const profile = entries(page, 'profile')[0];
  const reasons = entries(page, 'rationale');
  const open = entries(page, 'commitment').filter(r => r.data.status === 'pending');
  const review = entries(page, 'review')[0];
  const upcoming = [
    ...reasons.filter(r => r.data.status !== 'invalidated').map(r => ({ ...r.data, entry: r, label: '核验逻辑' })),
    ...open.map(r => ({ ...r.data, entry: r, label: '核验承诺' })),
    ...(review ? [{ title: review.data.nextCheck, due: review.data.due, label: '复盘', entry: null }] : []),
  ].sort((a, b) => a.due.localeCompare(b.due));
  const period = page.filings[0]?.period ?? 'quarter';
  const rows = series(page.filings, period);
  const go = (tab: string) => companyPath(page.instrument.id, tab);
  return <div className="co-layout">
    <div className="research-stack">
      <CurrentStudy />
      {page.quality && <Panel title="营业利润与现金流拆解"><OperatingBridge quality={page.quality} /></Panel>}
      <Panel title={rows.length ? '经营趋势 · ' + periods[period] + ' ' + rows[0].end : '经营趋势'}
        action={<Link className="text-link" to={go('financials') + '&period=' + period}>查看财报 ↗</Link>}>
        <Highlights rows={rows} /><Trend rows={rows} />
        {!rows.length && <p>暂未取得可比的公开财报。自动研究会在下轮采集时重试。</p>}
      </Panel>
      {reasons.length > 0 && <Panel title="我的投资逻辑" action={<Add kind="rationale" />}>
        {reasons.map(r => <div key={r.id} className="co-entry">
          <div className="co-flex"><h3>{r.data.title}</h3><span className="research-tag" data-status={r.data.status}>{statuses[r.data.status]}</span></div>
          <p>{r.data.note}</p><small>失效条件 · {r.data.invalidation}</small>
          <div className="co-actions"><button onClick={() => edit('rationale', r)}>核验判断</button>
            <Link className="text-link" to={go('tracking')}>查看依据和版本 ↗</Link></div>
        </div>)}
      </Panel>}
      <Timeline compact />
    </div>
    <div className="research-stack">
      <Panel title="公司档案" action={!profile && <Add kind="profile" label="补充档案" />}>
        <Findings only={['business']} empty={profile ? undefined : '暂缺公开业务资料。'} />
        {profile && <RecordBody entry={profile} />}
      </Panel>
      <Panel title="待核验" action={<Link className="text-link" to={go('memory')}>历次复盘 ↗</Link>}>
        {page.agent.studies[0] && <Link className="co-task" to={go('tracking')}>
          <span className="co-flex"><Clock3 size={14} />自动复盘<Due date={page.agent.studies[0].reviewOn} today={page.today} /></span>
          <b>{page.agent.studies[0].assessment.points.find(p => p.topic === 'next')?.text ?? '查看本期假设与反面证据'}</b>
        </Link>}
        <Findings only={['promise']} />
        {upcoming.map(r => <button className="co-task" key={r.entry?.id ?? 'review'}
          onClick={() => r.entry ? edit(r.entry.data.kind, r.entry) : edit('review')}>
          <span className="co-flex"><Clock3 size={14} />{r.label}<Due date={r.due} today={page.today} /></span>
          <b>{r.title}</b></button>)}
        <button className="button-quiet" onClick={() => edit('commitment')}><Plus size={15} />记录管理层承诺</button>
      </Panel>
      <Panel title="其他公司动态">
        {page.choices.filter(c => (c.tracked || c.due) && c.instrument.id !== page.instrument.id).map(c =>
          <Link key={c.instrument.id} className="co-task" to={companyPath(c.instrument.id)}>
            <span className="co-flex">{c.instrument.symbol}{c.due && <Due date={c.due} today={page.today} />}</span>
            {c.update ? <p>{c.update.view === 'challenge' && <span className="co-warn">原假设受到挑战 · </span>}{c.update.text}</p> :
              c.tracked && !page.demo && <small>尚无自动研判</small>}</Link>)}
        {!page.choices.some(c => (c.tracked || c.due) && c.instrument.id !== page.instrument.id) &&
          <p>暂无其他安排。可在<Link className="text-link" to="/daily">每日摘要</Link>集中查看。</p>}
      </Panel>
    </div>
  </div>;
}

function Notebook({ initial }: { initial: Company }) {
  const [params] = useSearchParams();
  const navigate = useNavigate();
  const navigation = useNavigation();
  const revalidator = useRevalidator();
  const [expanded, setExpanded] = useState(false);
  const [modal, setModal] = useState<DialogState>();
  const [pending, setPending] = useState(false);
  const [notice, setNotice] = useState('');
  const [error, setError] = useState('');
  const current = useRef<AbortController | null>(null);
  const { instrument: item } = initial;
  const sections = useRef<HTMLElement>(null);
  const key = params.get('tab') || 'overview';
  const tab = Object.hasOwn(tabs, key) ? key : 'overview';
  useLayoutEffect(() => {
    const nav = sections.current;
    const active = nav?.querySelector<HTMLElement>('[aria-current]');
    if (!nav || !active) return;
    // Reveal a deep-linked section without scrolling the surrounding page.
    const reveal = () => {
      const frame = nav.getBoundingClientRect();
      const link = active.getBoundingClientRect();
      if (link.left < frame.left || link.right > frame.right) {
        nav.scrollLeft += link.left - frame.left - (frame.width - link.width) / 2;
      }
    };
    reveal();
    const observer = new ResizeObserver(reveal);
    observer.observe(nav);
    observer.observe(active);
    return () => observer.disconnect();
  }, [tab]);
  const busy = pending || revalidator.state !== 'idle' || navigation.state !== 'idle';
  useEffect(() => () => current.current?.abort(), []);
  useEffect(() => { setNotice(''); setError(''); }, [tab]);
  useEffect(() => {
    if (!params.get('instrument')) {
      const query = new URLSearchParams(params);
      query.set('instrument', item.id);
      navigate({ search: '?' + query }, { replace: true });
    }
  }, [params, item.id, navigate]);
  const refresh = usePageRefresh(initial, async (current, signal) => {
    const next = await readCompany(params, signal);
    if (next.instrument.id !== current.instrument.id || next.revision < current.revision) throw new Error('stale_company');
    return next;
  }, ({ agent }) => {
    if (busy || modal || !agent.enabled || !agent.tracked || agent.globalPause || agent.settings.paused || tab === 'memory') return 0;
    return agent.state === 'running' || !agent.checkedAt ? 10_000 : 60_000;
  });
  const page = refresh.data;
  const { agent } = page;
  function open(state: DialogState) {
    if (busy) return;
    setNotice('');
    setError('');
    setModal(state);
  }
  async function run(action: (signal: AbortSignal) => Promise<string>) {
    if (busy || current.current) return;
    const controller = new AbortController();
    current.current = controller;
    setPending(true);
    setNotice('');
    setError('');
    try {
      const result = await action(controller.signal);
      if (!controller.signal.aborted) {
        await revalidator.revalidate();
        if (!controller.signal.aborted) {
          setModal(undefined);
          setNotice(result);
        }
      }
    } catch (e) {
      if (controller.signal.aborted) return;
      const code = e instanceof Error ? e.message : '';
      setError(errors[code] ?? (code.startsWith('company_model_') ? '模型未返回可核验的结果，未保存。请检查模型连接与输出。' :
        '暂时无法确认操作结果，请刷新查看最新记录再试。'));
    } finally {
      if (!controller.signal.aborted) {
        setPending(false);
        current.current = null;
      }
    }
  }
  return <BookContext.Provider value={{ page, run, busy, edit: (kind, entry, prefill) => open({ mode: 'edit', kind, entry, prefill }),
    showHistory: entry => open({ mode: 'history', entry }), toggle: entry => open({ mode: 'archive', entry }) }}>
    <div className="company">
      <header className="co-head">
        <div className="co-flex">
          <AssetIcon symbol={item.symbol} size={46} />
          <div><h1 tabIndex={-1}>{instrumentNames[item.symbol] ?? item.name} <span>{item.symbol}</span></h1>
            <small>公司研究 · {item.mic} · USD {page.choices.find(c => c.instrument.id === item.id)?.held && ' · 持仓中'}</small>
          </div>
          {page.demo && <FixtureBadge />}
        </div>
        <CompanyPrice symbol={item.symbol} />
        <div className="co-flex">
          <select className="field-control" aria-label="切换公司" value={item.id} disabled={busy}
            onChange={e => navigate(companyPath(e.target.value, tab))}>
            {page.choices.map(({ instrument: i, held, tracked, due }) => <option key={i.id} value={i.id}>
              {i.symbol} · {instrumentNames[i.symbol] ?? i.name}{held ? ' · 持仓' : tracked ? ' · 跟踪' : ''}{due && due <= page.today ? ' · 到期' : ''}</option>)}
          </select>
          <Link className="secondary-button" to={stockPath(item.id)}>行情<ArrowUpRight size={15} /></Link>
          <button className="secondary-button" disabled={busy} onClick={() => open({ mode: 'edit', kind: 'review' })}>
            <FilePenLine size={16} />写复盘</button>
          <button className="research-primary" aria-expanded={expanded} aria-controls="company-automation" onClick={() => setExpanded(v => !v)}>
            <Bot size={17} />自动研究</button>
        </div>
      </header>
      <nav ref={sections} aria-label="公司研究栏目" className="co-tabs">{Object.entries(tabs).map(([id, label]) =>
        <Link key={id} aria-current={tab === id ? 'page' : undefined} to={companyPath(item.id, id)}>{label}</Link>)}</nav>
      <RefreshNotice subject="公司资料" refresh={refresh} />
      <AutomationStatus key={agent.settings.revision} expanded={expanded} />
      {!modal && (notice || pending || error) && <div className="co-feedback" role={error ? 'alert' : 'status'}>
        {notice && <CheckCircle2 size={16} />}{error || notice || '正在处理，请稍候…'}
      </div>}
      {tab === 'overview' && <Overview />}
      {tab === 'financials' && <Financials />}
      {tab === 'tracking' && <Tracking />}
      {tab === 'timeline' && <Timeline />}
      {tab === 'peers' && <Connections />}
      {tab === 'valuation' && <Valuations />}
      {tab === 'memory' && <Memory key={page.context} />}
      {modal && <RecordDialog state={modal} close={() => { setModal(undefined); setError(''); }} error={error} />}
    </div>
  </BookContext.Provider>;
}

export function CompanyPage() {
  const page = useLoaderData<Company>();
  return <DashboardQuotes enabled={!page.demo}>
    <CompanyPriceProvider id={page.instrument.id} key={page.instrument.id}>
      <Notebook initial={page} />
    </CompanyPriceProvider>
  </DashboardQuotes>;
}
