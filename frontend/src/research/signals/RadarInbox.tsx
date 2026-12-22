import { useCallback, useEffect, useLayoutEffect, useRef, useState } from 'react';
import { createPortal } from 'react-dom';
import { usd } from '../claude/usd';
import { UtcTime } from '../../shared/display';
import { caveats, confirmation } from '../claude/opportunityGap';
import { OpportunityNote } from '../claude/OpportunityNote';
import { assessmentLabels } from './AssessmentSummary';
import { Link, useNavigate } from 'react-router';
import { Bell, BellRing, X } from 'lucide-react';
import { historyPath } from '../claude/api';
import { studyTopic } from '../claude/topics';
import { amount, period, triggers } from '../claude/factFormat';
import { radarLink, radarPath, readInbox, studyLink } from './api';
import type { Inbox, Notice } from './contract';
import './inbox.css';

const enabled = 'richman:alerts:desktop';
const sent = 'richman:alerts:sent';
const shown = 'richman:alerts:shown';
function shownThisTab() {
  try { return (sessionStorage.getItem(shown) ?? '').split('|').filter(Boolean); } catch { return []; }
}
export const inboxChanged = 'richman:alerts:changed';

function setting(name: string) {
  try { return localStorage.getItem(name); } catch { return null; }
}

function permissions() {
  return typeof Notification !== 'undefined' && Notification.permission === 'granted' && setting(enabled) === 'yes';
}

export function DesktopPermission() {
  const [active, setActive] = useState(permissions);
  const [issue, setIssue] = useState('');
  async function request() {
    try {
      if (!active && (typeof Notification === 'undefined' || await Notification.requestPermission() !== 'granted')) {
        setIssue('浏览器未允许通知，仍会在终端内显示。');
        return;
      }
      localStorage.setItem(enabled, active ? 'no' : 'yes');
      setActive(!active);
      setIssue('');
      window.dispatchEvent(new Event(inboxChanged));
    } catch { setIssue('无法开启浏览器通知，仍会保留站内提醒。'); }
  }
  return <>
    <button type="button" className="secondary-button" aria-pressed={active} onClick={request}>
      <BellRing size={15} aria-hidden />{active ? '关闭浏览器通知' : '开启浏览器通知'}
    </button>
    {issue && <span role="status">{issue}</span>}
  </>;
}

function noticeKey(item: Notice) {
  // Running, queued and deferred states belong to the same observation.
  return item.id + '/' + item.updatedAt;
}

const earlyLabels = {
  statement: '议息声明 · 待利率验证', publication: '新披露 · 等待后续数据',
  forecast: '日前观察 · 待实测', observed: '早期偏离 · 待持续确认', withdrawn: '预测已撤回',
  matched: '实测确认负荷偏离', missed: '实测未确认负荷偏离', review: '早期观察复核',
};

function noticeTitle(item: Notice) {
  if (item.brief?.review?.recoveredTopic === 'muCash') return '美光现金流复核完成';
  if (item.brief?.review?.opportunity) return 'Agent 提出机会假设 · 待验证';
  if (item.early) return earlyLabels[item.early];
  if (item.state === 'agentCross') return '第二跟踪条件触发';
  if (item.state === 'agentSupplied') return '研究资料已补齐';
  if (item.state === 'agentChanged') return '研究指标已变化';
  if (item.brief?.assessment?.challenging) return assessmentLabels[item.brief.assessment.status];
  if (item.state === 'followup') return '预警有新复核';
  if (item.brief?.review?.verdict === 'challenges') return '持续研究发现反证';
  if (item.brief?.review?.verdict) return '持续研究已更新';
  if (item.state === 'ready') return 'AI 研判已生成';
  return '新的重点预警';
}

function desktop(item: Notice, open: () => void) {
  if (!permissions()) return;
  const id = noticeKey(item);
  try {
    const seen = (setting(sent) ?? '').split('|');
    if (seen.includes(id)) return;
    const notification = new Notification('Richman · 主动预警', {
      body: [noticeTitle(item), item.title, item.brief?.symbols.join(' / ')].filter(Boolean).join(' · '), tag: item.id,
    });
    localStorage.setItem(sent, [id, ...seen].slice(0, 80).join('|'));
    notification.onclick = () => { window.focus(); open(); notification.close(); };
  } catch { /* The in-app inbox remains available without OS notification support. */ }
}

function NoticeToast({ item, dismiss, close }: { item: Notice; dismiss: () => void; close: () => void }) {
  const [hover, setHover] = useState(false);
  const [focus, setFocus] = useState(false);
  useLayoutEffect(() => {
    if (hover || focus) return;
    const timer = window.setTimeout(dismiss, 8_000);
    return () => window.clearTimeout(timer);
  }, [dismiss, hover, focus]);
  return <aside className="radar-toast" role="status"
    onMouseEnter={() => setHover(true)} onMouseLeave={() => setHover(false)}
    onFocus={() => setFocus(true)} onBlur={event => {
      if (!event.currentTarget.contains(event.relatedTarget)) setFocus(false);
    }}
    onKeyDown={event => { if (event.key === 'Escape') close(); }}>
    <Link to={radarLink(item.id)} onClick={dismiss}>
      <strong>{noticeTitle(item)}</strong> {item.title}
    </Link>
    <button type="button" aria-label="关闭预警提示" onClick={close}><X size={16} /></button>
  </aside>;
}

export function RadarInbox({ inbox, onChange }: { inbox?: Inbox; onChange: (inbox: Inbox) => void }) {
  const [toast, setToast] = useState<Notice>();
  const bell = useRef<HTMLAnchorElement>(null);
  const navigate = useNavigate();
  const observed = useRef<string[] | null>(null);
  useEffect(() => {
    let timer: number | undefined;
    let request: AbortController | undefined;
    const reload = async () => {
      window.clearTimeout(timer);
      request?.abort();
      const controller = new AbortController();
      request = controller;
      let interval = 45_000;
      try {
        const data = await readInbox(AbortSignal.any([controller.signal, AbortSignal.timeout(12_000)]));
        if (controller.signal.aborted || !Array.isArray(data.latest)) return;
        onChange(data);
        if (!data.enabled || data.paused) {
          setToast(undefined);
          interval = 180_000;
          return;
        }
        const candidates = data.latest.filter(n => n.priority || n.early);
        const previous = observed.current ?? shownThisTab();
        const item = candidates.find(n => !previous.includes(noticeKey(n)));
        const keys = candidates.map(noticeKey);
        if (item) setToast(item);
        else setToast(old => old && keys.includes(noticeKey(old)) ? old : undefined);
        observed.current = [...new Set([...keys, ...previous])].slice(0, 80);
        try { sessionStorage.setItem(shown, observed.current.join('|')); } catch { /* In-memory fallback. */ }
        // Early observations are in-app only. System opt-in covers priority alerts.
        const first = candidates.find(n => n.priority);
        if (first && !data.systemNotifications) desktop(first, () => void navigate(radarLink(first.id)));
      } catch { /* A transient offline read must not remove the last unread badge. */ }
      finally {
        if (!controller.signal.aborted) timer = window.setTimeout(reload, interval);
      }
    };
    const resume = () => { if (!document.hidden) void reload(); };
    void reload();
    document.addEventListener('visibilitychange', resume);
    window.addEventListener(inboxChanged, reload);
    return () => {
      window.clearTimeout(timer);
      request?.abort();
      document.removeEventListener('visibilitychange', resume);
      window.removeEventListener(inboxChanged, reload);
    };
  }, [navigate, onChange]);
  const dismiss = useCallback(() => setToast(undefined), []);
  function close() {
    dismiss();
    bell.current?.focus({ preventScroll: true });
  }
  const unread = inbox?.unread ?? 0;
  return <>
    <Link ref={bell} className="terminal-action radar-bell" to={unread ? radarPath + '?filter=unread' : '/alerts'}
      aria-label={unread ? '主动预警，' + unread + ' 条未读' : '查看提醒'} title={unread ? '主动预警' : '提醒中心'}>
      <Bell size={18} aria-hidden="true" />
      {unread > 0 && <b>{unread > 99 ? '99+' : unread}</b>}
    </Link>
    {toast && createPortal(<NoticeToast key={noticeKey(toast)} item={toast} dismiss={dismiss} close={close} />, document.body)}
  </>;
}

const labels = { opportunity: '机会线索', risk: '风险提示', mixed: '双向观察' };

const progress = {
  starting: '等待首次扫描', monitoring: '自动监测中', running: '正在扫描',
  late: '扫描延迟', issue: '上轮扫描有异常',
};

function ResearchPulse({ pulse }: { pulse: NonNullable<Inbox['pulse']> }) {
  const trouble = pulse.state === 'late' || pulse.state === 'issue';
  return <aside className="radar-pulse" aria-label="自动投研状态">
    <Link data-warning={trouble} to={radarPath + '?view=feeds'}>{progress[pulse.state]}</Link>
    {pulse.lastScan && <span>上次完成 <UtcTime value={pulse.lastScan} seconds /></span>}
    {pulse.gatewayReachable != null && <Link to={radarPath + '?view=agent'}
      data-warning={!pulse.gatewayReachable}>
      {pulse.gatewayReachable ? '网关端口可连接' : '模型网关离线'}
      {!pulse.gatewayReachable && pulse.gatewaySince && <> · 首次记录 <time dateTime={pulse.gatewaySince}>
        {pulse.gatewaySince.slice(pulse.gatewaySince.slice(0, 10) === pulse.lastScan?.slice(0, 10) ? 11 : 5, 16).replace('T', ' ')} UTC
      </time></>}
    </Link>}
    <Link to="/workspace/claude#claude-costs">今日模型估算 · {pulse.sharedCalls} 次 · {usd(pulse.sharedEstimatedUsd)}
      {pulse.sharedUnpriced > 0 && ' · ' + pulse.sharedUnpriced + ' 次费用待定'}</Link>
  </aside>;
}

export function RadarBrief({ inbox }: { inbox?: Inbox }) {
  if (!inbox?.enabled || inbox.paused) return null;
  const rows = inbox.latest.filter(item => (item.priority || item.early) && item.brief);
  if (!rows.length && !inbox.pulse) return null;
  return <section className="radar-brief" aria-label="重点预警摘要">
    <header>
      <strong><BellRing size={15} aria-hidden /> {rows.length ? '重点预警' : '自动投研'}</strong>
      <nav aria-label="预警快捷入口">
        <Link to={radarPath + '?filter=opportunity'}>机会线索</Link>
        <Link to={radarPath + '?view=agent'}>持续研究</Link>
        <Link to={radarPath + '?view=themes'}>交叉研判</Link>
        <Link to={radarPath + '?view=review'}>复核进度</Link>
        <Link to={radarPath + '?filter=unread'}>全部未读 · {inbox.unread} →</Link>
      </nav>
    </header>
    {inbox.pulse && <ResearchPulse pulse={inbox.pulse} />}
    <div>{rows.map(item => {
      const brief = item.brief!;
      const idea = brief.review?.opportunity;
      const test = idea && confirmation(idea.confirmation, idea.expected, brief.watch?.watchRange);
      return <article key={item.id} data-direction={brief.direction}>
        <div><span>{brief.review?.recoveredTopic === 'muCash' ? '同一公告复核' : idea ? 'Agent 机会假设 · 待验证' : item.early ? earlyLabels[item.early] : item.state === 'followup' ? '后续复核' : labels[brief.direction]}</span>
          <small>{brief.symbols.join(' · ')}</small>
          <time dateTime={item.updatedAt}>{item.updatedAt.slice(5, 16).replace('T', ' ')} UTC</time>
        </div>
        <Link to={radarLink(item.id)}>{item.title} ↗</Link>
        <p>{brief.evidence}</p>
        {idea ? <p><b>有利条件</b>　{idea.hypothesis}</p> : brief.assessment?.challenging && !['agentChanged', 'agentSupplied', 'agentCross'].includes(item.state) && !item.early ?
          <p><b>{assessmentLabels[brief.assessment.status]}</b> · {brief.invalidation}</p> :
          <p>{brief.condition}</p>}
        {brief.review && <div className="brief-review">
          <div className="brief-result">
            {brief.review.recoveredTopic === 'muCash' ? <b>现金覆盖对单项调整敏感</b> :
              brief.review.verdict && <b data-verdict={brief.review.verdict}>
              {idea && '原判断 · '}{brief.review.verdict === 'challenges' ? '出现反证' :
                brief.review.verdict === 'supports' ? '证据支持' : '仍待验证'}
            </b>}
            <small>{item.state === 'cached' ? '复用研判' : brief.review.verdict ? '持续研究' : '自动研判'} · {brief.actualModel}</small>
          </div>
          {test && <p><b>验证门槛</b>　{brief.review.watchLabel}须{test.label}</p>}
          {idea && caveats(idea).map(note => <p key={note}><b>仍需核对</b>　{note}</p>)}
          {brief.watch?.supplement && <p className="brief-match"><b>本机核查</b> {brief.watch.supplement}</p>}
          {idea ? <p><b>其他解释</b>　{idea.alternative}</p> :
            <OpportunityNote gap={brief.review.opportunityGap} label={brief.review.watchLabel} />}
          {brief.review.watchLabel && <Link to={studyLink(item.id)}>
            持续跟踪 · {brief.review.watchLabel} →</Link>}
          {brief.watch && <small className="brief-baseline">{period(brief.watch.baseline)} 基准 {amount(brief.watch.baseline)}
            {' · 关注' + triggers[brief.watch.trigger]}
            {brief.watch.watchRange && <> · 登记范围 {brief.watch.watchRange.low} 至 {brief.watch.watchRange.high} {brief.watch.baseline.unit}</>}</small>}
          {brief.watch?.sourceName && <small className="brief-due">
            {brief.watch.nextCheck ? <>最早可复查 <UtcTime value={brief.watch.nextCheck} /></> : '待信源更新'}
          </small>}
          {brief.watch?.awaiting?.map(wait => <p key={wait.topic}><b>待补证</b> {studyTopic(wait.topic)}
            {wait.dueAt && <> · 最早可复查 <UtcTime value={wait.dueAt} /></>}</p>)}
          {!brief.watch && <p><b>下一步核查</b> {brief.review.nextCheck.text}</p>}
        </div>}
        <footer>
          <details>
            <summary>{brief.review?.comparison ? '交叉判断与反证' : brief.review ? '反证与失效条件' : '失效条件'}</summary>
            {brief.review && <small>报告生成于 <UtcTime value={brief.review.createdAt} /></small>}
            {idea && <p><b>原始筛选条件</b> {brief.condition}</p>}
            {idea && brief.review?.watchLabel && <p>假设预期{brief.review.watchLabel}{triggers[idea.expected]}。仅核查指标方向，不预测收益。</p>}
            {brief.review?.comparison && <p>{brief.review.comparison}</p>}
            {brief.review && <p><b>研判反证</b> {brief.review.counterpoint.text}（{brief.review.counterpoint.refs.join(' ')}）</p>}
            <p><b>失效条件</b> {brief.invalidation}</p>
            {brief.watch && brief.review && <p><b>原报告的复核条件</b> {brief.review.nextCheck.text}</p>}
            {brief.watch?.sourceName && <small>跟踪信源 · {brief.watch.sourceName}</small>}
            {brief.actualModel && !brief.review && <small>原研判模型 {brief.actualModel} · 此处为本地规则摘要</small>}
          </details>
          {brief.review && <Link to={historyPath(brief.review.id)}>核对原证据 · {brief.review.nextCheck.refs.join(' ')} ↗</Link>}
        </footer>
      </article>;
    })}</div>
  </section>;
}
