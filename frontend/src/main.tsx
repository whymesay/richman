import { StrictMode, useCallback, useEffect, useRef, useState } from 'react';
import type { ComponentType, KeyboardEvent, MouseEvent, PropsWithChildren } from 'react';
import { createRoot } from 'react-dom/client';
import { loadSignals } from './research/signals/api';
import { RadarBrief, RadarInbox } from './research/signals/RadarInbox';
import type { Inbox } from './research/signals/contract';
import { ChevronDown, CornerDownLeft, Moon, PanelLeftClose, PanelLeftOpen, Settings, Sun, UserRound } from 'lucide-react';
import {
  Link, NavLink, Outlet, ScrollRestoration, createBrowserRouter, isRouteErrorResponse, matchPath,
  useLocation, useMatches, useNavigate, useNavigation, useNavigationType, useRevalidator, useRouteError,
} from 'react-router';
import type { Location, ShouldRevalidateFunctionArgs } from 'react-router';
import { RouterProvider } from 'react-router/dom';
import { loadActivity, loadMarketDetail, loadMarketList, revalidateActivity, revalidateMarketList } from './prediction-markets/api';
import { activityPath, marketListPath } from './prediction-markets/contract';
import { MarketBackLink, restoreMarketListFocus } from './prediction-markets/navigation';
import { loadInstruments, loadMarketBoard, loadOverview, readInstruments } from './stocks/api';
import type { InstrumentDetail } from './stocks/api';
import { cryptoPath, stockPath, stocksPath } from './stocks/contract';
import type { Instrument } from './stocks/contract';
import { marketShortcut } from './stocks/boardNavigation';
import { instrumentMatch } from './stocks/instrumentSearch';
import { DirectoryLookup } from './stocks/DirectoryLookup';
import {
  loadEarnings, loadEvents, loadNewsArchive, loadEvidence, loadHistory, loadLab, loadMacro, loadMonitors, loadOverview as loadResearchOverview,
  loadInstrumentSettings, loadPortfolio, loadPrediction, loadRadar, loadReport, loadRisk, loadScreener, loadSettings, loadTheses,
  loadAnswers, loadWorkspace, workspacePath,
  loadAutopilot,
} from './research/api';
import { NewsJump } from './research/NewsJump';
import { newsArchivePath } from './shared/newsArchive';
import { loadAlerts } from './research/alerts/api';
import { AlertActivity } from './research/alerts/AlertActivity';
import { loadCashflow } from './research/cashflow/api';
import { loadWealth } from './research/wealth/api';
import { savedPriority, viewPriority, views } from './research/dashboardViews';
import { loadBoard, loadClaude, loadReview } from './research/claude/api';
import { loadQuality } from './research/quality/api';
import { loadCompany } from './research/company/api';
import { loadDaily, loadWatchlist } from './research/boards/api';
import { BrandIcon } from './shared/brand-icon';
import { useQuoteDisplay } from './shared/QuoteDisplay';
import { SessionClock, SessionProvider, useMarketSession } from './shared/SessionClock';
import { AssetIcon, instrumentNames } from './shared/AssetIcon';
import type { BrandIconName } from './shared/brand-icon';
import { SearchField, SearchIcon } from './shared/search-field';
import { LoadingSkeleton, PageLoadFailure, RetryButton, StatePanel } from './shared/states';
import type { SkeletonVariant } from './shared/states';
import './styles.css';
import './shared/controls.css';
import './shared/surfaces.css';
import './shared/states.css';
import './shared/tabs.css';
import './terminal.css';
import './research/research.css';

// Keep recovery in the entry chunk. A failed module import cannot be fixed
// by revalidating API loaders, and automatic reloads can discard local drafts.
function page(load: () => Promise<ComponentType>) {
  return async () => {
    try {
      return { Component: await load() };
    } catch {
      return { Component: PageLoadFailure };
    }
  };
}

const reportPages = () => import('./research/Overview');
const researchPages = () => import('./research/ResearchPages');
const personalPages = () => import('./research/PersonalPages');

function shouldRevalidateWorkspace({ currentUrl, nextUrl, formMethod, defaultShouldRevalidate }: ShouldRevalidateFunctionArgs) {
  // Closing the evidence drawer must keep the displayed answer and its active stream.
  if (!formMethod && currentUrl.pathname === nextUrl.pathname && currentUrl.search === nextUrl.search
    && currentUrl.hash !== nextUrl.hash) return false;
  return defaultShouldRevalidate;
}

// A client-side filter does not change the data fetched by the route loader.
function revalidateFor(...keys: string[]) {
  return ({ currentUrl, nextUrl, formMethod, defaultShouldRevalidate }: ShouldRevalidateFunctionArgs) => {
    if (!formMethod && currentUrl.pathname === nextUrl.pathname && currentUrl.search !== nextUrl.search
      && keys.every((key) => currentUrl.searchParams.get(key) === nextUrl.searchParams.get(key))) return false;
    return defaultShouldRevalidate;
  };
}

type NavigationItem = [label: string, path: string, icon: BrandIconName, detail?: string];

type NavigationGroup = { title: string; items: NavigationItem[]; compact?: boolean };
const navigationGroups: NavigationGroup[] = [
  { title: '我的空间', items: [
    ['首页总览', '/', 'overview'],
    ['AI 自动驾驶', '/autopilot', 'agents'],
    ['自选看板', '/watchlist', 'watchlist'],
    ['净资产', '/wealth', 'wealth'],
    ['月度收支', '/cashflow', 'cashflow'],
    ['个人持仓', '/portfolio', 'portfolio'],
    ['风险与资金', '/risk', 'radar'],
    ['每日摘要', '/daily', 'daily'],
  ] },
  { title: '全球市场', items: [
    ['美股行情', stocksPath, 'stocks'],
    ['加密货币', cryptoPath, 'crypto'],
    ['宏观经济', '/macro', 'macro'],
    ['Polymarket', marketListPath, 'polymarket'],
  ] },
  { title: '研究中心', items: [
    ['公司研究', '/companies', 'thesis'],
    ['AI 研究工作台', workspacePath, 'workspace'],
    ['主动预警', '/workspace/radar', 'alerts'],
    ['情报中心', '/intelligence', 'intelligence'],
    ['标的筛选', '/screener', 'search'],
    ['机会雷达', '/radar', 'radar'],
  ] },
  { title: '更多研究工具', compact: true, items: [
    ['财报与预期', '/earnings', 'calendar'],
    ['投资主题', '/thesis', 'thesis'],
    ['预测与回测', '/lab', 'lab'],
    ['提醒中心', '/alerts', 'alerts'],
    ['自动研究任务', '/agents', 'agents'],
    ['研究历史', '/history', 'history'],
  ] },
  { title: '数据与设置', compact: true, items: [
    ['数据源管理', '/sources', 'sources'],
    ['数据质量', '/quality', 'quality'],
    ['系统设置', '/settings', 'settings'],
  ] },
];
const jumpGroups: NavigationGroup[] = [
  { title: '首页视图', items: [
    [views.market, '/?view=market', 'overview'],
    [views.wealth, '/?view=wealth', 'wealth'],
    [views.portfolio, '/?view=portfolio', 'portfolio'],
  ] },
  ...navigationGroups.slice(0, -1).map(({ title, items }) => ({ title, items: items.filter(([, path]) => path !== '/') })),
  { title: '时段与档案', items: [
    ['盘前准备', '/?view=market&period=premarket', 'overview'],
    ['盘中跟踪', '/?view=market&period=intraday', 'overview'],
    ['收盘复盘', '/?view=market&period=close', 'overview'],
    ['每周总结', '/?view=market&period=weekly', 'overview'],
    ['美股热力图', '/stocks?view=heat', 'stocks'],
    ['多空判断验证', '/stocks/research/validation', 'stocks'],
    ['等覆盖检验', '/stocks/research/validation?tab=breadth', 'stocks'],
    ['看空错因', '/stocks/research/validation?tab=breadth&panel=failures', 'stocks'],
    ['看空逐笔复盘', '/stocks/research/validation?tab=bears', 'stocks'],
    ['扩展股票池', '/stocks/research/validation?tab=pool', 'stocks'],
    ['加密货币热力图', '/crypto?view=heat', 'crypto'],
    ['新闻档案', '/intelligence/news', 'intelligence'],
    ['AIHOT 采集状态', '/workspace/radar?view=feeds', 'alerts'],
    ['AI 研究历史', '/workspace/history', 'history'],
  ] },
  { title: '公开数据研判', items: [
    ['投研速览', '/workspace/claude/board', 'workspace'],
    ['研判复核', '/workspace/claude/review', 'workspace'],
    ['银行准备金', '/workspace/claude?focus=reserves', 'macro'],
    ['宏观合读', '/workspace/claude?focus=macroBrief', 'macro'],
    ['Claude Code · 美债收益率曲线', '/workspace/claude', 'workspace'],
    ['十年期实际利率分解', '/workspace/claude?focus=realRates', 'macro'],
    ['利率与净仓', '/workspace/claude?focus=positionRates', 'macro'],
    ['每股收益分解', '/workspace/claude?focus=perShare', 'workspace'],
    ['营运资金与流动负债覆盖', '/workspace/claude?focus=workingCapital', 'workspace'],
    ['营业利润分解', '/workspace/claude?focus=profitBridge', 'workspace'],
    ['美联储议息窗口', '/workspace/claude?focus=policy', 'macro'],
    ['通胀与就业研判', '/workspace/claude?focus=inflation', 'macro'],
    ['美国 ETF 净发行', '/workspace/claude?focus=etf', 'portfolio'],
    ['跨境资金', '/workspace/claude?focus=flows', 'macro'],
    ['机构期货持仓', '/workspace/claude?focus=positions', 'portfolio'],
  ] },
  { title: '常用设置', items: [
    ['功能开关', '/settings?section=features', 'settings'],
    ['数据源优先级', '/settings?section=sources', 'sources'],
    ['新闻与披露', '/settings?section=news', 'intelligence'],
    ['关注与日历', '/settings?section=subscriptions', 'watchlist'],
  ] },
  navigationGroups[navigationGroups.length - 1],
];

const loadingRoutes: NavigationItem[] = [['首页总览', '/', 'overview'],
  ...jumpGroups.flatMap(group => group.items).filter(([, path]) => !path.includes('?'))];
loadingRoutes.sort((a, b) => b[1].length - a[1].length);

// Nested pages and filtered shortcuts should have exactly one current entry.
function currentShortcut(groups: NavigationGroup[], pathname: string, search: string) {
  const params = new URLSearchParams(search);
  if (pathname === '/') params.set('view', viewPriority(params.get('view')) ?? savedPriority());
  let current = '';
  for (const { items } of groups) {
    for (const [, path] of items) {
      if (path.length <= current.length) continue;
      const [prefix, values] = path.split('?');
      if (pathname !== prefix && !pathname.startsWith(`${prefix}/`)) continue;
      if (values && [...new URLSearchParams(values)].some(([name, value]) => params.get(name) !== value)) continue;
      current = path;
    }
  }
  return current;
}
const compactNavigation = '(max-width: 1040px)';
const navigationKeywords: Record<string, string> = {
  '/?view=market&period=premarket': '盘前报告 premarket', '/?view=market&period=intraday': '盘中报告 实时行情 分时 intraday',
  '/?view=market&period=close': '盘后报告 收盘报告 close', '/?view=market&period=weekly': '周报 周度 weekly',
  '/stocks?view=heat': '股票热力图 行情地图 heatmap', '/crypto?view=heat': '加密热力图 行情地图 crypto heatmap',
  '/stocks/research/validation': '美股 样本外 方向 准确性 回测 多空 看多 看空 过拟合 验证 基准 SPY 中盘股',
  '/stocks/research/validation?tab=bears': '做空 盈亏 借券 失误',
  '/stocks/research/validation?tab=breadth': '小盘股 空头持仓 因子检验 IJR 样本外 交易成本',
  '/stocks/research/validation?tab=breadth&panel=failures': '看空失败原因 盈亏 错误 代付股息 亏损',
  '/stocks/research/validation?tab=pool': '标普成分股 样本 财报 多空分歧',
  '/intelligence/news': '新闻正文 全文检索 新闻归档 历史版本 补采 news archive',
  '/settings?section=features': '开启 启用 关闭 功能设置 AIHOT 新闻正文归档 features',
  '/settings?section=sources': '行情来源 来源顺序', '/settings?section=news': 'AIHOT 采集设置 新闻与披露',
  '/settings?section=subscriptions': '订阅 关注标的', '/workspace/history': '问答历史 提问记录',
  '/companies': '公司研究 档案 基本面 历史财报 持仓复盘 竞争对手 产业链 估值 投资逻辑 管理层承诺',
  '/workspace/radar': '主动预警 事件传导 产业链 财报 宏观 资金流 持仓风险 AIHOT 自动 Claude',
  '/workspace/claude/board': '研究主题 证据更新 免费复用 Claude',
  '/workspace/claude': '美债 期限利差 公开数据 投研 AI treasury rates',
  '/workspace/claude?focus=reserves': '美联储 资产负债表 H.4.1 TGA 逆回购 银行准备金 流动性',
  '/workspace/claude?focus=macroBrief': 'CPI 就业 通胀 美债 研判 macro brief',
  '/workspace/claude?focus=realRates': 'TIPS 通胀补偿 实际利率 real yields breakeven',
  '/workspace/claude?focus=perShare': 'EPS 稀释 股数 净利润 每股收益',
  '/workspace/claude?focus=workingCapital': '应收 存货 流动比率 偿债 working capital',
  '/workspace/claude?focus=profitBridge': '财报 毛利率 收入规模 盈利能力 operating income',
  '/workspace/claude?focus=positionRates': 'CFTC 十年期 美债净仓 机构杠杆',
  '/workspace/claude?focus=policy': 'FOMC Fed 利率决议 政策声明 加息 降息',
  '/workspace/claude?focus=inflation': 'CPI FRED 失业率',
  '/workspace/claude?focus=etf': 'ETF 净发行 资产流向 美联储 Z.1 申赎',
  '/workspace/claude?focus=flows': 'TIC 资金流向 海外 净买入',
  '/workspace/claude?focus=positions': 'CFTC COT 杠杆资金 净持仓',
  '/daily': '每日研究摘要 隔夜 daily digest', '/watchlist': '自选股 关注 watchlist',
  '/alerts': '预警 条件 alerts', '/quality': '覆盖 延迟 缺失 quality',
  '/?view=market': '首页总览 市场看板 market overview dashboard', '/?view=wealth': '首页 财务看板 我的财务 finance dashboard',
  '/?view=portfolio': '首页 持仓看板 portfolio dashboard',
  '/risk': '风险贡献 波动 回撤 资金流向 净投入 财报日程 利率敏感度 risk CMF',
  '/screener': '资金流向 CMF 选股 量比 相对强弱 走势对比 compare screener', '/intelligence': '新闻 news', '/radar': '信号 signal',
  '/earnings': '财报日历 预期差 每股收益 earnings consensus EPS',
  '/thesis': '论点 thesis', [stocksPath]: '股票 stock equity', [cryptoPath]: '币 crypto BTC',
  [marketListPath]: '预测市场 prediction polymarket', '/macro': 'CPI 利率 macro',
  '/cashflow': '花费 记账 预算 收入 支出 现金流 cashflow budget spending',
  '/wealth': '净值 现金 存款 负债 wealth net worth', '/portfolio': '资产 组合 portfolio holdings', '/lab': '实验 lab backtest', [workspacePath]: '提问 Claude Code 公开数据 投研 workspace',
  '/agents': '监控 agents monitor', '/history': '报告 archive history', '/sources': '连接 sources', '/settings': '配置 settings',
  '/autopilot': 'AI 自动驾驶 买入 卖出 长线 组合 通知 主题 复盘 autopilot',
};

function ThemeToggle() {
  const [light, setLight] = useState(() => document.documentElement.dataset.theme === 'light');
  const label = light ? '切换至深色模式' : '切换至浅色模式';
  function toggle() {
    const theme = light ? 'dark' : 'light';
    document.documentElement.dataset.theme = theme;
    const meta = document.querySelector<HTMLMetaElement>('meta[name="theme-color"]');
    if (meta) meta.content = getComputedStyle(document.documentElement).getPropertyValue('--paper').trim();
    setLight(!light);
    try { localStorage.setItem('richman.theme', theme); } catch { /* Keep the choice for this tab. */ }
  }
  return <button type="button" className="terminal-action" aria-label={label} title={label} onClick={toggle}>
    {light ? <Moon size={18} aria-hidden="true" /> : <Sun size={19} aria-hidden="true" />}
  </button>;
}

type OnNavigate = (event: MouseEvent<HTMLAnchorElement>) => void;

function SidebarGroup({ group: { title, items, compact }, onSelect, collapsed }: {
  group: NavigationGroup; onSelect?: OnNavigate; collapsed?: boolean;
}) {
  const { pathname } = useLocation();
  const active = items.some(([, path]) => pathname === path || pathname.startsWith(`${path}/`));
  const [opened, setOpened] = useState(!compact || active || !!onSelect);
  const group = useRef<HTMLElement>(null);
  const revealGroup = useRef(false);
  useEffect(() => { if (active) setOpened(true); }, [active, pathname]);
  useEffect(() => {
    const section = group.current;
    const scroll = section?.closest<HTMLElement>('.terminal-index-scroll');
    if (!scroll || !section) return;
    const item = revealGroup.current ? section : section.querySelector<HTMLElement>('[aria-current="page"]');
    revealGroup.current = false;
    if (!item) return;
    const top = item.offsetTop;
    if (top < scroll.scrollTop) scroll.scrollTop = Math.max(0, top - 12);
    else if (top + item.offsetHeight > scroll.scrollTop + scroll.clientHeight) {
      scroll.scrollTop = Math.min(top, top + item.offsetHeight + 12 - scroll.clientHeight);
    }
  }, [opened, pathname, collapsed]);
  return <section className="terminal-nav-group" ref={group}>
    <h2><button type="button" aria-expanded={opened} onClick={() => {
      revealGroup.current = !opened;
      setOpened(!opened);
    }}>
      {title}<ChevronDown size={13} aria-hidden="true" />
    </button></h2>
    {(opened || collapsed) && items.map(([label, path, icon]) => <NavLink to={path} end={path === '/' || (path === workspacePath && pathname.startsWith('/workspace/radar'))} key={path} onClick={onSelect}>
      <BrandIcon name={icon} className="terminal-nav-icon" /><span>{label}</span>
    </NavLink>)}
  </section>;
}

function NavigationLinks({ onSelect, collapsed }: { onSelect?: OnNavigate; collapsed?: boolean }) {
  return <nav className="terminal-index-nav" aria-label="终端导航">
    {navigationGroups.map(group => <SidebarGroup key={group.title} group={group} onSelect={onSelect} collapsed={collapsed} />)}
  </nav>;
}

const bottomLinks: NavigationItem[] = [
  ['总览', '/', 'overview'], ['自选', '/watchlist', 'watchlist'], ['持仓', '/portfolio', 'portfolio'],
  ['研究', workspacePath, 'workspace'], ['提醒', '/alerts', 'alerts'],
];

function MobileShortcuts() {
  return <nav className="mobile-shortcuts" aria-label="快捷导航">
    {bottomLinks.map(([label, path, icon]) => <NavLink to={path} key={path} end={path === '/'}>
      <BrandIcon name={icon} /><span>{label}</span>
    </NavLink>)}
  </nav>;
}

function TerminalMobileNavigation() {
  const drawer = useRef<HTMLDialogElement>(null);
  const trigger = useRef<HTMLButtonElement>(null);
  useEffect(() => {
    const layout = window.matchMedia(compactNavigation);
    const change = () => { if (!layout.matches) drawer.current?.close(); };
    layout.addEventListener('change', change);
    return () => layout.removeEventListener('change', change);
  }, []);

  function openDrawer() {
    const dialog = drawer.current;
    if (!dialog || dialog.open) return;
    trigger.current?.focus({ preventScroll: true });
    dialog.showModal();
    dialog.querySelector<HTMLAnchorElement>('[aria-current="page"]')?.focus();
  }

  function selectPage(event: MouseEvent<HTMLAnchorElement>) {
    if (!event.defaultPrevented && event.button === 0 && !event.metaKey && !event.ctrlKey && !event.altKey && !event.shiftKey) {
      drawer.current?.close();
    }
  }

  return <>
    <button className="button-quiet terminal-drawer-trigger" type="button" ref={trigger} aria-label="打开终端导航"
      aria-haspopup="dialog" aria-controls="terminal-navigation-drawer" onClick={openDrawer}>
      <BrandIcon name="menu" />
    </button>
    <dialog className="ui-dialog terminal-drawer" id="terminal-navigation-drawer" data-placement="start"
      aria-labelledby="terminal-navigation-title" ref={drawer}
      onClick={(event) => { if (event.target === event.currentTarget) event.currentTarget.close(); }}>
      <header className="ui-dialog-head">
        <h2 id="terminal-navigation-title">终端导航</h2>
        <button className="secondary-button terminal-jump-close" type="button" aria-label="关闭终端导航"
          onClick={() => drawer.current?.close()}><BrandIcon name="close" /></button>
      </header>
      <div className="ui-dialog-body"><NavigationLinks onSelect={selectPage} /></div>
    </dialog>
  </>;
}

function TerminalJump() {
  const dialog = useRef<HTMLDialogElement>(null);
  const search = useRef<HTMLInputElement>(null);
  const results = useRef<HTMLDivElement>(null);
  const [query, setQuery] = useState('');
  const [news, setNews] = useState(false);
  const [open, setOpen] = useState(false);
  const [catalog, setCatalog] = useState<Instrument[]>();
  const [failed, setFailed] = useState(false);
  const navigate = useNavigate();
  const { pathname, search: params } = useLocation();
  const shortcut = navigator.platform.startsWith('Mac') ? '⌘ K' : 'Ctrl K';
  const session = useMarketSession();
  const display = useQuoteDisplay();
  const live = session?.dataMode === 'live' && display;
  const shortcutResult = open && !news && catalog && query.trim() ? marketShortcut(catalog, query, live) : undefined;
  const terms = query.trim().toLowerCase().split(/\s+/).filter(Boolean);
  const groups = (open && !news ? jumpGroups : []).map(({ title, items }) => ({
    title,
    items: items.filter(([label, path]) => terms.every((term) =>
      `${label} ${path.split('?')[0]} ${navigationKeywords[path] ?? ''}`.toLowerCase().includes(term))),
  })).filter(({ items }) => items.length > 0);
  if (!news && terms.length && catalog) {
    const exact: NavigationItem[] = [];
    const partial: NavigationItem[] = [];
    for (const item of catalog) {
      const match = instrumentMatch(item, query);
      if (!match) continue;
      const result: NavigationItem = [item.symbol, stockPath(item.id), item.assetClass === 'crypto' ? 'crypto' : 'stocks',
        [item.name !== item.symbol && item.name, instrumentNames[item.symbol] !== item.name && instrumentNames[item.symbol], item.assetClass === 'crypto' ? '加密货币' : item.mic ?? '美股'].filter(Boolean).join(' · ')];
      (match === 'exact' ? exact : partial).push(result);
    }
    if (exact.length) groups.unshift({ title: '匹配标的', items: exact });
    if (partial.length) groups.push({ title: '相关标的', items: partial });
  }
  if (shortcutResult) groups.unshift({ title: '直达行情', items: [
    [shortcutResult.label, shortcutResult.path, shortcutResult.crypto ? 'crypto' : 'stocks'],
  ] });
  const activePath = open && !news ? currentShortcut(groups, pathname, params) : '';

  useEffect(() => {
    if (!open || news || catalog) return;
    const request = new AbortController();
    readInstruments(request.signal).then((items) => {
      if (!request.signal.aborted) setCatalog(items);
    }).catch(() => {
      if (!request.signal.aborted) setFailed(true);
    });
    return () => request.abort();
  }, [open, news, catalog]);

  const openJump = useCallback(() => {
    const command = dialog.current;
    if (!command || command.open) return;
    // close is dispatched asynchronously. A shortcut may reopen the dialog
    // before that event has cleared the last query.
    setQuery('');
    setNews(false);
    setFailed(false);
    setOpen(true);
    command.showModal();
    results.current?.scrollTo(0, 0);
  }, []);

  useEffect(() => {
    const shortcutListener = (event: globalThis.KeyboardEvent) => {
      if (event.defaultPrevented || event.isComposing || event.repeat || !(event.metaKey || event.ctrlKey) ||
          event.altKey || event.shiftKey || event.key.toLowerCase() !== 'k') return;
      const command = dialog.current;
      if (!command || (!command.open && document.querySelector('dialog:modal'))) return;
      event.preventDefault();
      openJump();
    };
    window.addEventListener('keydown', shortcutListener);
    return () => window.removeEventListener('keydown', shortcutListener);
  }, [openJump]);

  function jump(path: string) {
    dialog.current?.close();
    void navigate(path);
  }

  function updateQuery(value: string) {
    setQuery(value);
    results.current?.scrollTo(0, 0);
  }

  function moveFocus(event: KeyboardEvent<HTMLDialogElement>) {
    if (event.nativeEvent.isComposing) return;
    if (event.key === 'Escape') {
      event.preventDefault();
      dialog.current?.close();
      return;
    }
    if (event.key === 'Enter' && event.target === search.current) {
      // Closing the dialog restores trigger focus before the browser's default Enter action.
      event.preventDefault();
      const firstPath = news ? newsArchivePath(undefined, { q: query.trim() }) : groups[0]?.items[0]?.[1];
      if (firstPath) jump(firstPath);
      else results.current?.querySelector<HTMLButtonElement>('button:enabled')?.focus();
      return;
    }
    const { key } = event;
    const fromSearch = event.target === search.current;
    if (key !== 'ArrowDown' && key !== 'ArrowUp' && key !== 'Home' && key !== 'End') return;
    if (fromSearch && (key === 'Home' || key === 'End')) return;
    const buttons = Array.from(results.current?.querySelectorAll<HTMLButtonElement>('button:enabled') ?? []);
    const index = buttons.findIndex((button) => button === event.target);
    if (index < 0 && !fromSearch) return;
    event.preventDefault();
    let next: HTMLButtonElement | undefined;
    switch (key) {
      case 'ArrowDown': next = buttons[index + 1]; break;
      case 'ArrowUp': next = fromSearch ? buttons.at(-1) : buttons[index - 1]; break;
      case 'Home': next = buttons[0]; break;
      case 'End': next = buttons.at(-1); break;
    }
    (next ?? search.current)?.focus();
  }

  return <>
    <button className="button-quiet terminal-jump-trigger" type="button" aria-label="快速跳转" aria-haspopup="dialog"
      aria-keyshortcuts="Meta+K Control+K" onClick={event => {
        // showModal restores the element that had focus when it opened.
        // Pointer and assistive clicks don't always focus the button first.
        event.currentTarget.focus({ preventScroll: true });
        openJump();
      }}>
      <SearchIcon /><span className="terminal-jump-label">搜索标的、页面或新闻</span><kbd aria-hidden="true">{shortcut}</kbd>
    </button>
    <dialog className="ui-dialog terminal-jump" data-placement="top" aria-label="快速跳转" ref={dialog}
      onClose={event => {
        if (event.currentTarget.open) return;
        setOpen(false);
        setQuery('');
        setCatalog(undefined);
      }} onKeyDown={moveFocus}
      onClick={(event) => { if (event.target === event.currentTarget) event.currentTarget.close(); }}>
      <div className="ui-dialog-head terminal-jump-input">
        <SearchField autoFocus ref={search} aria-label={news ? '搜索新闻正文' : '搜索页面或标的'}
          placeholder={news ? '检索本机新闻标题、摘要和正文' : '搜索页面、股票代码或交易对'} maxLength={150} spellCheck={false}
          value={query} onValueChange={updateQuery} />
        <button type="button" className="secondary-button terminal-jump-close" aria-label="关闭快速跳转" onClick={() => dialog.current?.close()}>Esc</button>
      </div>
      <div role="group" className="terminal-jump-scope" aria-label="搜索范围">
        {['页面与标的', '新闻正文'].map((label, index) => <button type="button" key={label}
          aria-pressed={news === (index === 1)} onClick={() => {
            setNews(index === 1);
            results.current?.scrollTo(0, 0);
            search.current?.focus();
          }}>{label}</button>)}
      </div>
      <div className="ui-dialog-body terminal-jump-results" ref={results}>
        {!news && !query.trim() && <p className="terminal-jump-example">
          输入「QQQ SPY」对比走势{live && '，或输入「NVDA 盘前」查看指定时段'}。
        </p>}
        {open && news && <NewsJump key={query.trim()} keyword={query.trim()} jump={jump} />}
        {groups.map(({ title, items }) => <section className="terminal-jump-group" key={title}>
          <h2>{title}</h2>
          {items.map(([label, path, icon, detail]) => <button key={path} type="button" data-current={activePath === path}
            aria-current={activePath === path ? 'page' : undefined}
            onClick={() => jump(path)}>{detail ? <AssetIcon symbol={label} size={22} /> : <BrandIcon name={icon} className="terminal-nav-icon" />}<span>{label}</span>
            {detail && <small className="terminal-jump-detail">{detail}</small>}
            <CornerDownLeft className="terminal-jump-arrow" size={14} aria-hidden="true" /></button>)}
        </section>)}
        {open && !news && !shortcutResult && catalog && query.trim() && <DirectoryLookup value={query} items={catalog}
          onAdded={item => jump(stockPath(item.id))}
          empty={!groups.length && <StatePanel layout="compact" announce="polite" title="没有匹配的页面或标的" />} />}
        {!news && !groups.length && !failed && !catalog && <StatePanel layout="compact" announce="polite" title="正在读取标的目录…" />}
        {!news && failed && terms.length > 0 && <p className="terminal-jump-warning" role="status">标的目录暂不可用，仍可搜索页面。重新打开可重试。</p>}
      </div>
      <div className="ui-dialog-actions terminal-jump-hint" aria-hidden="true"><span><kbd>↑</kbd> <kbd>↓</kbd> 选择</span><span><kbd>↵</kbd> 打开</span><span><kbd>Esc</kbd> 关闭</span></div>
    </dialog>
  </>;
}

function RouteLoading({ pathname }: { pathname: string }) {
  const [label, route] = loadingRoutes.find(([, path]) => pathname === path || pathname.startsWith(`${path}/`)) ?? [];
  const variant: SkeletonVariant = route === '/' || route === '/wealth' || route === '/cashflow' || route === '/portfolio' ? 'overview' :
    pathname !== route || route === workspacePath ? 'detail' : 'table';
  return <LoadingSkeleton variant={variant} label={`正在加载${route === marketListPath ? '预测市场' : label ?? '页面'}…`} />;
}

function TerminalFallback() {
  const { pathname } = useLocation();
  return <RouteLoading pathname={pathname} />;
}

type ReturnLink = { href: string; index: number; scrollLeft: number };

function matchingLinks(container: HTMLElement, href: string) {
  return Array.from(container.querySelectorAll<HTMLAnchorElement>('a[href]')).filter((link) => link.href === href);
}

function TerminalLayout({ children }: PropsWithChildren) {
  const [inbox, setInbox] = useState<Inbox>();
  const showInbox = useCallback((value: Inbox) => {
    setInbox(previous => JSON.stringify(previous) === JSON.stringify(value) ? previous : value);
  }, []);
  const location = useLocation();
  const { pathname } = location;
  const current = useMatches().at(-1);
  const symbol = current?.params.instrumentId ? (current.loaderData as InstrumentDetail | undefined)?.overview.instrument.symbol : null;
  const navigation = useNavigation();
  const revalidation = useRevalidator().state;
  const navigationType = useNavigationType();
  const main = useRef<HTMLElement>(null);
  const [collapsed, setCollapsed] = useState(() => {
    try { return localStorage.getItem('richman.sidebar') === 'collapsed'; } catch { return false; }
  });
  function toggleSidebar() {
    setCollapsed(!collapsed);
    try { localStorage.setItem('richman.sidebar', collapsed ? 'expanded' : 'collapsed'); } catch { /* Session only. */ }
  }
  const toggleLabel = collapsed ? '展开侧栏' : '收起侧栏';
  const previousLocation = useRef<Location | null>(null);
  const returnLinks = useRef(new Map<string, ReturnLink>());
  const shouldFocusAfterRetry = useRef(false);
  const [skeletonKey, setSkeletonKey] = useState<string>();
  const pendingLocation = navigation.state === 'loading' && !navigation.formMethod && navigation.location.pathname !== pathname
    ? navigation.location : null;
  const pendingKey = pendingLocation?.key;
  const skeletonPath = pendingLocation && skeletonKey === pendingKey ? pendingLocation.pathname : null;

  useEffect(() => {
    if (children) return;
    const heading = main.current?.querySelector('h1')?.textContent || '金融研究终端';
    document.title = [symbol, heading, 'richman'].filter(Boolean).join(' · ');
  }, [children, pathname, location.search, symbol, revalidation]);

  function rememberLink(event: MouseEvent<HTMLElement>) {
    if (event.button !== 0 || event.ctrlKey || event.metaKey || event.shiftKey || event.altKey) return;
    const link = event.target instanceof Element && event.target.closest<HTMLAnchorElement>('a[href]');
    if (!link || link.target || link.origin !== window.location.origin || link.pathname === pathname) return;
    const index = matchingLinks(event.currentTarget, link.href).indexOf(link);
    const scrollLeft = link.closest('.ui-table-viewport')?.scrollLeft ?? 0;
    const links = returnLinks.current;
    links.set(location.key, { href: link.href, index, scrollLeft });
    if (links.size > 40) links.delete(links.keys().next().value!);
  }

  useEffect(() => {
    if (!pendingKey) return;
    const timer = window.setTimeout(() => setSkeletonKey(pendingKey), 180);
    return () => window.clearTimeout(timer);
  }, [pendingKey]);

  useEffect(() => {
    const errorSelector = '.ui-state[data-layout="page"][data-kind="error"]';
    if (revalidation !== 'idle') {
      if (document.activeElement?.matches(`${errorSelector} .ui-retry`)) shouldFocusAfterRetry.current = true;
    } else if (shouldFocusAfterRetry.current) {
      shouldFocusAfterRetry.current = false;
      if (!main.current?.querySelector(errorSelector)) main.current?.querySelector('h1')?.focus({ preventScroll: true });
    }
  }, [revalidation]);

  useEffect(() => {
    if (children) return;
    const from = previousLocation.current;
    previousLocation.current = location;
    // The shell is usable while the first route loads. Preserve focus in search,
    // the inbox or another control the user reached before the page was ready.
    if (!from && document.activeElement && document.activeElement !== document.body) return;
    if ((pathname.startsWith('/history/') || ['/settings', '/portfolio', '/wealth', '/alerts', '/agents'].includes(pathname)) &&
        location.hash && (from?.pathname !== pathname || from.hash !== location.hash || from.search !== location.search)) {
      const target = document.getElementById(location.hash.slice(1));
      if (target) {
        target.scrollIntoView();
        target.focus({ preventScroll: true });
        return;
      }
    }
    if (from?.pathname === pathname) return;
    if (from && navigationType === 'POP' && main.current) {
      if (matchPath(marketListPath, pathname) && restoreMarketListFocus(from, location)) return;
      // ScrollRestoration handles the document. Restore the exact link and its table independently.
      const saved = returnLinks.current.get(location.key);
      const link = saved && matchingLinks(main.current, saved.href)[saved.index];
      if (saved && link?.getClientRects().length) {
        const viewport = link.closest('.ui-table-viewport');
        if (viewport) viewport.scrollLeft = saved.scrollLeft;
        link.focus({ preventScroll: true });
        link.scrollIntoView({ block: 'nearest', inline: 'nearest' });
        return;
      }
    }
    main.current?.querySelector('h1')?.focus({ preventScroll: true });
  }, [children, location, navigationType, pathname]);

  return (
    <SessionProvider>
      <a className="skip-link" href="#main-content">跳到主要内容</a>
      <header className="terminal-bar" data-collapsed={collapsed}>
        <div className="terminal-bar-inner">
          <div className="terminal-brand">
            <TerminalMobileNavigation />
            <Link className="wordmark" to="/" aria-label="richman 首页">
              <span className="wordmark-mark">
                <img src={`${import.meta.env.BASE_URL}brand/richman-mark.png`} alt="" width={25} height={25} />
              </span>
              <span className="wordmark-name">Richman</span>
            </Link>
          </div>
          <div className="terminal-bar-tools">
            <button className="terminal-action terminal-collapse" type="button" title={toggleLabel} aria-label={toggleLabel}
              aria-expanded={!collapsed} aria-controls="terminal-sidebar" onClick={toggleSidebar}>
              {collapsed ? <PanelLeftOpen size={19} aria-hidden="true" /> : <PanelLeftClose size={19} aria-hidden="true" />}
            </button>
            <TerminalJump />
            <div className="terminal-utilities">
              <SessionClock />
              <AlertActivity />
              <RadarInbox inbox={inbox} onChange={showInbox} />
              <ThemeToggle />
              <Link className="terminal-action terminal-settings" to="/settings" aria-label="打开系统设置" title="系统设置"><Settings size={18} aria-hidden="true" /></Link>
            </div>
          </div>
        </div>
      </header>
      <div className="terminal-shell" data-collapsed={collapsed}>
        <aside className="terminal-index" id="terminal-sidebar">
          <div className="terminal-index-scroll"><NavigationLinks collapsed={collapsed} /></div>
          <Link className="terminal-profile" to="/settings" aria-label="个人工作区设置" title="个人工作区设置">
            <span className="profile-avatar"><UserRound size={17} aria-hidden="true" /></span>
            <span className="profile-copy"><strong>个人工作区</strong><small>本机存储</small></span>
            <Settings size={16} aria-hidden="true" />
          </Link>
        </aside>
        <main className="workspace" id="main-content" ref={main} tabIndex={-1} onClickCapture={rememberLink}>
          <div className="terminal-route">
            <div className="terminal-route-content" inert={skeletonPath !== null}>
              {children ?? <Outlet context={inbox} />}
              {!children && ['/alerts', '/workspace'].includes(pathname) && <RadarBrief inbox={inbox} />}
            </div>
            {skeletonPath && <div className="terminal-route-loading"><RouteLoading pathname={skeletonPath} /></div>}
          </div>
        </main>
      </div>
      <MobileShortcuts />
      <ScrollRestoration />
    </SessionProvider>
  );
}

function ResearchRouteError() {
  const error = useRouteError();
  const missing = isRouteErrorResponse(error) && error.status === 404;
  const revalidator = useRevalidator();
  if (missing) return <StatePanel layout="page" kind="missing" title="找不到研究记录"
    description="可在研究历史中查找其他已保存的记录。"
    actions={<Link className="secondary-button" to="/history">查看研究历史</Link>} />;
  return <StatePanel layout="page" kind="error" title="暂时无法加载研究数据" description="请确认本地后端已启动，再重试当前页面。"
    actions={<RetryButton pending={revalidator.state !== 'idle'} onRetry={() => void revalidator.revalidate()} />} />;
}

function StockRouteError({ detail = false }: { detail?: boolean }) {
  const error = useRouteError();
  const revalidator = useRevalidator();
  const missing = detail && isRouteErrorResponse(error) && error.status === 404;
  return <StatePanel kind={missing ? 'missing' : 'error'} layout={detail ? 'panel' : 'page'}
    title={missing ? '找不到该标的' : detail ? '无法加载概览' : '无法加载标的列表'}
    description={missing ? '请从列表中选择其他标的。' : '请确认本地后端已启动，再重试。'}
    actions={!missing && <RetryButton onRetry={() => void revalidator.revalidate()} pending={revalidator.state !== 'idle'} />} />;
}

function MarketRouteError({ detail = false }: { detail?: boolean }) {
  const error = useRouteError();
  const revalidator = useRevalidator();
  const status = isRouteErrorResponse(error) ? error.status : null;
  const missing = detail && (status === 404 || status === 422);
  const restricted = status === 451;
  const title = missing ? '找不到该市场' : detail ? '无法加载市场详情' : '无法加载市场列表';

  return <StatePanel layout="page" kind={missing ? 'missing' : 'error'} title={title}
    description={missing ? '请确认市场链接，或返回列表选择其他市场。' : restricted ? '当前运行地的市场接口不可访问。' : '暂时无法读取预测市场数据，可以重试当前请求。'}
    actions={<>{!missing && <RetryButton pending={revalidator.state !== 'idle'} onRetry={() => void revalidator.revalidate()} />}
      {detail && <MarketBackLink />}</>} />;
}

const router = createBrowserRouter([
  {
    path: '/',
    element: <TerminalLayout />,
    hydrateFallbackElement: <TerminalLayout><TerminalFallback /></TerminalLayout>,
    children: [
      { index: true, loader: loadResearchOverview, shouldRevalidate: revalidateFor('period'), errorElement: <ResearchRouteError />,
        lazy: page(async () => (await reportPages()).OverviewPage) },
      { path: '/watchlist', loader: loadWatchlist, shouldRevalidate: revalidateFor(), errorElement: <ResearchRouteError />,
        lazy: page(async () => (await import('./research/WatchlistPage')).WatchlistPage) },
      { path: '/autopilot', loader: loadAutopilot, shouldRevalidate: revalidateFor(), errorElement: <ResearchRouteError />,
        lazy: page(async () => (await import('./research/AutopilotPage')).AutopilotPage) },
      { path: '/daily', loader: loadDaily, errorElement: <ResearchRouteError />,
        lazy: page(async () => (await import('./research/DailyPage')).DailyPage) },
      { path: '/companies', loader: loadCompany, shouldRevalidate: revalidateFor('instrument', 'peer'),
        errorElement: <ResearchRouteError />,
        lazy: page(async () => (await import('./research/company/CompanyPage')).CompanyPage) },
      { path: '/screener', loader: loadScreener, errorElement: <ResearchRouteError />,
        shouldRevalidate: revalidateFor('reportId'),
        lazy: page(async () => (await import('./research/ScreenerPage')).ScreenerPage) },
      { path: '/screener/compare', loader: loadScreener, errorElement: <ResearchRouteError />,
        shouldRevalidate: revalidateFor('reportId'),
        lazy: page(async () => (await import('./research/ComparisonPage')).ComparisonPage) },
      { path: '/earnings', loader: loadEarnings, errorElement: <ResearchRouteError />,
        shouldRevalidate: revalidateFor('instrument', 'start', 'end'),
        lazy: page(async () => (await import('./research/EarningsPage')).EarningsPage) },
      { path: '/intelligence/news', loader: loadNewsArchive, errorElement: <ResearchRouteError />,
        lazy: page(async () => (await import('./research/NewsArchive')).NewsArchive) },
      { path: '/intelligence', loader: loadEvents, errorElement: <ResearchRouteError />, lazy: page(async () => (await researchPages()).IntelligencePage) },
      { path: '/radar', loader: loadRadar, errorElement: <ResearchRouteError />, shouldRevalidate: revalidateFor('reportId'),
        lazy: page(async () => (await reportPages()).RadarPage) },
      { path: '/thesis', loader: loadTheses, errorElement: <ResearchRouteError />, lazy: page(async () => (await researchPages()).ThesisPage) },
      { path: '/macro', loader: loadMacro, shouldRevalidate: revalidateFor(), errorElement: <ResearchRouteError />, lazy: page(async () => (await researchPages()).MacroPage) },
      { path: '/cashflow', loader: loadCashflow, shouldRevalidate: revalidateFor('month', 'currency'), errorElement: <ResearchRouteError />,
        lazy: page(async () => (await import('./research/cashflow/CashflowPage')).CashflowPage) },
      { path: '/wealth', loader: loadWealth, shouldRevalidate: revalidateFor('currency'), errorElement: <ResearchRouteError />,
        lazy: page(async () => (await import('./research/wealth/WealthPage')).WealthPage) },
      { path: '/risk', loader: loadRisk, shouldRevalidate: revalidateFor('sessions', 'days'), errorElement: <ResearchRouteError />,
        lazy: page(async () => (await import('./research/RiskPage')).RiskPage) },
      { path: '/portfolio', loader: loadPortfolio, shouldRevalidate: revalidateFor(), errorElement: <ResearchRouteError />, lazy: page(async () => (await personalPages()).PortfolioPage) },
      { path: '/lab', loader: loadLab, errorElement: <ResearchRouteError />, lazy: page(async () => (await personalPages()).LabPage) },
      { path: '/lab/predictions/:predictionId', loader: loadPrediction, errorElement: <ResearchRouteError />,
        lazy: page(async () => (await personalPages()).PredictionPage) },
      { path: '/workspace/radar', loader: loadSignals, shouldRevalidate: revalidateFor('eventId', 'view', 'filter', 'before'), errorElement: <ResearchRouteError />,
        lazy: page(async () => (await import('./research/signals/SignalPage')).SignalPage) },
      { path: '/workspace/claude/board', loader: loadBoard, shouldRevalidate: revalidateFor(), errorElement: <ResearchRouteError />,
        lazy: page(async () => (await import('./research/claude/BoardPage')).BoardPage) },
      { path: '/workspace/claude/review', loader: loadReview, shouldRevalidate: revalidateFor('recordId'), errorElement: <ResearchRouteError />,
        lazy: page(async () => (await import('./research/claude/ReviewPage')).ReviewPage) },
      { path: '/workspace/claude/:recordId?', loader: loadClaude, errorElement: <ResearchRouteError />,
        lazy: page(async () => (await import('./research/claude/ClaudePage')).ClaudePage) },
      { path: '/workspace/history', loader: loadAnswers, errorElement: <ResearchRouteError />,
        lazy: page(async () => (await import('./research/AnswerHistory')).AnswerHistoryPage) },
      { path: `${workspacePath}/:answerId?`, loader: loadWorkspace, shouldRevalidate: shouldRevalidateWorkspace,
        action: async args => (await import('./research/agents/api')).submitWorkspace(args),
        errorElement: <ResearchRouteError />, lazy: page(async () => (await researchPages()).WorkspacePage) },
      { path: '/alerts', loader: loadAlerts, shouldRevalidate: revalidateFor('cursor'), errorElement: <ResearchRouteError />,
        lazy: page(async () => (await import('./research/AlertsPage')).AlertsPage) },
      { path: '/agents', loader: loadMonitors, errorElement: <ResearchRouteError />, lazy: page(async () => (await researchPages()).AgentsPage) },
      { path: '/history', loader: loadHistory, errorElement: <ResearchRouteError />, lazy: page(async () => (await reportPages()).HistoryPage) },
      { path: '/history/:reportId', loader: loadReport, shouldRevalidate: revalidateFor(), errorElement: <ResearchRouteError />,
        lazy: page(async () => (await reportPages()).ReportPage) },
      { path: '/history/evidence/:id', loader: loadEvidence,
        errorElement: <ResearchRouteError />, lazy: page(async () => (await reportPages()).EvidencePage) },
      { path: '/quality', loader: loadQuality, shouldRevalidate: revalidateFor('days'), errorElement: <ResearchRouteError />,
        lazy: page(async () => (await import('./research/QualityPage')).QualityPage) },
      { path: '/sources', loader: loadSettings, shouldRevalidate: revalidateFor(), errorElement: <ResearchRouteError />,
        lazy: page(async () => (await researchPages()).SourcesPage) },
      { path: '/settings', loader: loadInstrumentSettings, errorElement: <ResearchRouteError />, lazy: page(async () => (await researchPages()).SettingsPage) },
      { path: '/stocks/research/validation', errorElement: <StockRouteError />,
        lazy: page(async () => (await import('./stocks/validation/ValidationPage')).ValidationPage) },
      ...[stocksPath, cryptoPath].map((path) => ({
        path,
        loader: loadInstruments,
        shouldRevalidate: (args: ShouldRevalidateFunctionArgs) =>
          args.currentParams.instrumentId !== args.nextParams.instrumentId || revalidateFor()(args),
        errorElement: <StockRouteError />,
        lazy: page(async () => (await import('./stocks/StockLayout')).StockLayout),
        children: [
          { index: true, loader: loadMarketBoard, shouldRevalidate: revalidateFor(), errorElement: <StockRouteError />,
            lazy: page(async () => (await import('./stocks/MarketBoardPage')).MarketBoardPage) },
          {
            path: ':instrumentId',
            loader: loadOverview,
            shouldRevalidate: revalidateFor(),
            errorElement: <StockRouteError detail />,
            lazy: page(async () => (await import('./stocks/StocksPage')).StockDetailPage),
          },
        ],
      })),
      {
        path: marketListPath,
        loader: loadMarketList,
        lazy: page(async () => (await import('./prediction-markets/MarketList')).MarketListPage),
        errorElement: <MarketRouteError />,
        shouldRevalidate: revalidateMarketList,
      },
      {
        path: activityPath,
        loader: loadActivity,
        lazy: page(async () => (await import('./prediction-markets/MarketActivity')).MarketActivityPage),
        errorElement: <MarketRouteError />,
        shouldRevalidate: revalidateActivity,
      },
      {
        path: `${marketListPath}/:conditionId`,
        loader: loadMarketDetail,
        lazy: page(async () => (await import('./prediction-markets/MarketDetail')).MarketDetailPage),
        errorElement: <MarketRouteError detail />,
      },
      {
        path: '*',
        element: (
          <StatePanel layout="page" kind="missing" title="页面不存在" description="请检查地址，或从市场总览重新开始。"
            actions={<Link className="research-ghost-link" to="/">返回市场总览</Link>} />
        ),
      },
    ],
  },
]);

// Simultaneous module invalidations can evaluate the entry point more than once.
// Keep one React root per document and give every replacement a fresh router tree.
const hot = import.meta.hot?.data;
const root = hot?.root ?? createRoot(document.getElementById('root')!);
const revision = (hot?.revision ?? 0) + 1;
if (hot) {
  hot.router?.dispose();
  Object.assign(hot, { root, revision, router });
}
root.render(<StrictMode><RouterProvider key={revision} router={router} /></StrictMode>);
