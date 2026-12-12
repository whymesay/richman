import { StrictMode, useCallback, useEffect, useRef, useState } from 'react';
import type { KeyboardEvent, MouseEvent, PropsWithChildren } from 'react';
import { createRoot } from 'react-dom/client';
import { Bell, Clock3, CornerDownLeft, Moon, PanelLeftClose, PanelLeftOpen, Settings, Sun } from 'lucide-react';
import {
  Link, NavLink, Outlet, ScrollRestoration, createBrowserRouter, isRouteErrorResponse, matchPath,
  useLocation, useMatches, useNavigate, useNavigation, useNavigationType, useRevalidator, useRouteError,
} from 'react-router';
import type { Location, ShouldRevalidateFunctionArgs } from 'react-router';
import { RouterProvider } from 'react-router/dom';
import { loadMarketDetail, loadMarketList } from './prediction-markets/api';
import { marketListPath } from './prediction-markets/contract';
import { MarketDetailPage } from './prediction-markets/MarketDetail';
import { MarketListPage } from './prediction-markets/MarketList';
import { MarketBackLink, restoreMarketListFocus } from './prediction-markets/navigation';
import { loadInstruments, loadOverview, readInstruments } from './stocks/api';
import type { InstrumentDetail } from './stocks/api';
import { cryptoPath, stockPath, stocksPath } from './stocks/contract';
import type { Instrument } from './stocks/contract';
import { instrumentMatch } from './stocks/instrumentSearch';
import {
  loadEarnings, loadEvents, loadEvidence, loadHistory, loadLab, loadMacro, loadMonitors, loadOverview as loadResearchOverview,
  loadInstrumentSettings, loadPortfolio, loadPrediction, loadRadar, loadReport, loadScreener, loadSettings, loadTheses,
  loadAnswers, loadWorkspace, submitWorkspace, workspacePath,
} from './research/api';
import { ResearchRouteError } from './research/ui';
import { loadAlerts } from './research/alerts/api';
import { loadQuality } from './research/quality/api';
import { loadDaily, loadWatchlist } from './research/boards/api';
import { BrandIcon } from './shared/brand-icon';
import type { BrandIconName } from './shared/brand-icon';
import { SearchField, SearchIcon } from './shared/search-field';
import { LoadingSkeleton, RetryButton, StatePanel } from './shared/states';
import type { SkeletonVariant } from './shared/states';
import './styles.css';
import './shared/controls.css';
import './shared/surfaces.css';
import './shared/states.css';
import './shared/tabs.css';
import './terminal.css';
import './research/research.css';

const stockPages = () => import('./stocks/StocksPage');
const reportPages = () => import('./research/Overview');
const researchPages = () => import('./research/ResearchPages');
const personalPages = () => import('./research/PersonalPages');

function shouldRevalidateReport({ currentUrl, nextUrl, defaultShouldRevalidate, formMethod }: ShouldRevalidateFunctionArgs) {
  if (!formMethod && currentUrl.pathname === nextUrl.pathname && currentUrl.searchParams.get('asset') !== nextUrl.searchParams.get('asset')) {
    const current = new URLSearchParams(currentUrl.search);
    const next = new URLSearchParams(nextUrl.search);
    current.delete('asset');
    next.delete('asset');
    if (current.toString() === next.toString()) return false;
  }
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

const navigationGroups: { title: string; items: NavigationItem[] }[] = [
  { title: '研究中心', items: [
    ['市场总览', '/', 'overview'],
    ['自选看板', '/watchlist', 'watchlist'],
    ['每日摘要', '/daily', 'daily'],
    ['AI 研究工作台', workspacePath, 'workspace'],
  ] },
  { title: '市场数据', items: [
    ['美股行情', stocksPath, 'stocks'],
    ['加密货币', cryptoPath, 'crypto'],
    ['Polymarket', marketListPath, 'polymarket'],
    ['宏观经济', '/macro', 'macro'],
  ] },
  { title: '研究工具', items: [
    ['标的筛选', '/screener', 'search'],
    ['财报与预期', '/earnings', 'calendar'],
    ['情报中心', '/intelligence', 'intelligence'],
    ['机会雷达', '/radar', 'radar'],
    ['投资主题', '/thesis', 'thesis'],
  ] },
  { title: '个人研究', items: [
    ['个人持仓', '/portfolio', 'portfolio'],
    ['预测与回测', '/lab', 'lab'],
    ['提醒中心', '/alerts', 'alerts'],
    ['自动研究任务', '/agents', 'agents'],
    ['研究历史', '/history', 'history'],
  ] },
  { title: '系统', items: [
    ['数据源管理', '/sources', 'sources'],
    ['数据质量', '/quality', 'quality'],
    ['系统设置', '/settings', 'settings'],
  ] },
];
const navigationItems = navigationGroups.flatMap(({ items }) => items);
const compactNavigation = '(max-width: 1040px)';
const navigationKeywords: Record<string, string> = {
  '/daily': '每日研究摘要 隔夜 daily digest', '/watchlist': '自选股 关注 watchlist',
  '/alerts': '预警 条件 alerts', '/quality': '覆盖 延迟 缺失 quality',
  '/': '首页 overview dashboard', '/screener': '选股 量比 相对强弱 走势对比 compare screener', '/intelligence': '新闻 news', '/radar': '信号 signal',
  '/earnings': '财报日历 预期差 每股收益 earnings consensus EPS',
  '/thesis': '论点 thesis', [stocksPath]: '股票 stock equity', [cryptoPath]: '币 crypto BTC',
  [marketListPath]: '预测市场 prediction polymarket', '/macro': 'CPI 利率 macro',
  '/portfolio': '资产 组合 portfolio holdings', '/lab': '实验 lab backtest', [workspacePath]: '提问 workspace',
  '/agents': '监控 agents monitor', '/history': '报告 archive history', '/sources': '连接 sources', '/settings': '配置 settings',
};

function TerminalClock() {
  const [now, setNow] = useState(() => new Date().toISOString());
  useEffect(() => {
    const tick = () => setNow(new Date().toISOString());
    const id = window.setInterval(tick, 15_000);
    return () => window.clearInterval(id);
  }, []);
  return <time className="terminal-clock" dateTime={now} title={`${now.slice(0, 16).replace('T', ' ')} UTC`}>
    <Clock3 aria-hidden="true" size={15} />
    {now.slice(11, 16)} <span>UTC</span>
  </time>;
}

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

function NavigationLinks({ onSelect }: { onSelect?: (event: MouseEvent<HTMLAnchorElement>) => void }) {
  return <nav className="terminal-index-nav" aria-label="终端导航">
    {navigationGroups.map(({ title, items }) => <section className="terminal-nav-group" key={title}>
      <h2>{title}</h2>{items.map(([label, path, icon]) => <NavLink to={path} end={path === '/'} key={path} onClick={onSelect}>
        <BrandIcon name={icon} className="terminal-nav-icon" /><span>{label}</span>
      </NavLink>)}
    </section>)}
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
  const [open, setOpen] = useState(false);
  const [catalog, setCatalog] = useState<Instrument[]>();
  const [failed, setFailed] = useState(false);
  const navigate = useNavigate();
  const { pathname } = useLocation();
  const shortcut = navigator.platform.startsWith('Mac') ? '⌘ K' : 'Ctrl K';
  const terms = query.trim().toLowerCase().split(/\s+/).filter(Boolean);
  const groups = navigationGroups.map(({ title, items }) => ({
    title,
    items: items.filter(([label, path]) => terms.every((term) => `${label} ${path} ${navigationKeywords[path]}`.toLowerCase().includes(term))),
  })).filter(({ items }) => items.length > 0);
  if (terms.length && catalog) {
    const exact: NavigationItem[] = [];
    const partial: NavigationItem[] = [];
    for (const item of catalog) {
      const match = instrumentMatch(item, query);
      if (!match) continue;
      const result: NavigationItem = [item.symbol, stockPath(item.id), item.assetClass === 'crypto' ? 'crypto' : 'stocks',
        [item.name !== item.symbol && item.name, item.assetClass === 'crypto' ? '加密货币' : item.mic ?? '美股'].filter(Boolean).join(' · ')];
      (match === 'exact' ? exact : partial).push(result);
    }
    if (exact.length) groups.unshift({ title: '匹配标的', items: exact });
    if (partial.length) groups.push({ title: '相关标的', items: partial });
  }

  useEffect(() => {
    if (!open || catalog) return;
    const request = new AbortController();
    readInstruments(request.signal).then((items) => {
      if (!request.signal.aborted) setCatalog(items);
    }).catch(() => {
      if (!request.signal.aborted) setFailed(true);
    });
    return () => request.abort();
  }, [open, catalog]);

  const openJump = useCallback(() => {
    const command = dialog.current;
    if (!command || command.open) return;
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
      const firstPath = groups[0]?.items[0]?.[1];
      if (firstPath) jump(firstPath);
      return;
    }
    const { key } = event;
    const fromSearch = event.target === search.current;
    if (key !== 'ArrowDown' && key !== 'ArrowUp' && key !== 'Home' && key !== 'End') return;
    if (fromSearch && (key === 'Home' || key === 'End')) return;
    const buttons = Array.from(results.current?.querySelectorAll('button') ?? []);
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
      aria-keyshortcuts="Meta+K Control+K" onClick={openJump}>
      <SearchIcon /><span className="terminal-jump-label">搜索标的、交易对或页面</span><kbd aria-hidden="true">{shortcut}</kbd>
    </button>
    <dialog className="ui-dialog terminal-jump" data-placement="top" aria-label="快速跳转" ref={dialog}
      onClose={() => { setOpen(false); setQuery(''); }} onKeyDown={moveFocus}
      onClick={(event) => { if (event.target === event.currentTarget) event.currentTarget.close(); }}>
      <div className="ui-dialog-head terminal-jump-input">
        <SearchField autoFocus ref={search} aria-label="搜索页面或标的" placeholder="搜索页面、股票代码或交易对" spellCheck={false}
          value={query} onValueChange={updateQuery} />
        <button type="button" className="secondary-button terminal-jump-close" aria-label="关闭快速跳转" onClick={() => dialog.current?.close()}>Esc</button>
      </div>
      <div className="ui-dialog-body terminal-jump-results" ref={results}>
        {groups.map(({ title, items }) => <section className="terminal-jump-group" key={title}>
          <h2>{title}</h2>
          {items.map(([label, path, icon, detail]) => <button key={path} type="button" data-current={pathname === path || pathname.startsWith(`${path}/`)}
            onClick={() => jump(path)}><BrandIcon name={icon} className="terminal-nav-icon" /><span>{label}</span>
            {detail && <small className="terminal-jump-detail">{detail}</small>}
            <CornerDownLeft className="terminal-jump-arrow" size={14} aria-hidden="true" /></button>)}
        </section>)}
        {!groups.length && !failed && <StatePanel layout="compact" announce="polite"
          title={catalog ? '没有匹配的页面或标的' : '正在读取标的目录…'} />}
        {failed && terms.length > 0 && <p className="terminal-jump-warning" role="status">标的目录暂不可用，仍可搜索页面。重新打开可重试。</p>}
      </div>
      <div className="ui-dialog-actions terminal-jump-hint" aria-hidden="true"><span><kbd>↑</kbd> <kbd>↓</kbd> 选择</span><span><kbd>↵</kbd> 打开</span><span><kbd>Esc</kbd> 关闭</span></div>
    </dialog>
  </>;
}

function RouteLoading({ pathname }: { pathname: string }) {
  const [label, route] = navigationItems.find(([, path]) => pathname === path || pathname.startsWith(`${path}/`)) ?? [];
  const variant: SkeletonVariant = route === '/' || route === '/portfolio' ? 'overview' :
    pathname !== route || route === stocksPath || route === cryptoPath || route === workspacePath ? 'detail' : 'table';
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
  const location = useLocation();
  const { pathname } = location;
  const current = useMatches().at(-1);
  const symbol = current?.params.instrumentId ? (current.loaderData as InstrumentDetail | undefined)?.overview.instrument.symbol : null;
  const navigation = useNavigation();
  const revalidation = useRevalidator().state;
  const navigationType = useNavigationType();
  const main = useRef<HTMLElement>(null);
  const index = useRef<HTMLElement>(null);
  const [collapsed, setCollapsed] = useState(() => {
    try { return localStorage.getItem('richman.sidebar') === 'collapsed'; } catch { return false; }
  });
  function toggleSidebar() {
    setCollapsed(!collapsed);
    try { localStorage.setItem('richman.sidebar', collapsed ? 'expanded' : 'collapsed'); } catch { /* Session only. */ }
  }
  const toggleLabel = collapsed ? '展开侧栏' : '收起侧栏';
  useEffect(() => {
    const sidebar = index.current;
    const link = sidebar?.querySelector<HTMLElement>('[aria-current="page"]');
    if (!sidebar || !link) return;
    const top = link.offsetTop;
    if (top < sidebar.scrollTop || top + link.offsetHeight > sidebar.scrollTop + sidebar.clientHeight) {
      sidebar.scrollTop = top - sidebar.clientHeight / 2;
    }
  }, [pathname, collapsed]);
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
  }, [children, pathname, symbol, revalidation]);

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
    if (pathname.startsWith('/history/') && location.hash && (from?.pathname !== pathname || from.hash !== location.hash)) {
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
    <>
      <a className="skip-link" href="#main-content">跳到主要内容</a>
      <header className="terminal-bar" data-collapsed={collapsed}>
        <div className="terminal-bar-inner">
          <div className="terminal-brand">
            <TerminalMobileNavigation />
            <Link className="wordmark" to="/" aria-label="richman 首页">
              <span className="wordmark-mark">
                <img src={`${import.meta.env.BASE_URL}brand/richman-mark.png`} alt="" width={25} height={25} />
              </span>
              <span className="wordmark-name">richman</span>
            </Link>
          </div>
          <div className="terminal-bar-tools">
            <button className="terminal-action terminal-collapse" type="button" title={toggleLabel} aria-label={toggleLabel}
              aria-expanded={!collapsed} aria-controls="terminal-sidebar" onClick={toggleSidebar}>
              {collapsed ? <PanelLeftOpen size={19} aria-hidden="true" /> : <PanelLeftClose size={19} aria-hidden="true" />}
            </button>
            <TerminalJump />
            <div className="terminal-utilities">
              <TerminalClock />
              <Link className="terminal-action" to="/alerts" aria-label="查看提醒" title="提醒中心"><Bell size={18} aria-hidden="true" /></Link>
              <ThemeToggle />
              <Link className="terminal-action terminal-settings" to="/settings" aria-label="打开系统设置" title="系统设置"><Settings size={18} aria-hidden="true" /></Link>
            </div>
          </div>
        </div>
      </header>
      <div className="terminal-shell" data-collapsed={collapsed}>
        <aside className="terminal-index" id="terminal-sidebar" ref={index}><NavigationLinks /></aside>
        <main className="workspace" id="main-content" ref={main} tabIndex={-1} onClickCapture={rememberLink}>
          <div className="terminal-route">
            <div className="terminal-route-content" inert={skeletonPath !== null}>{children ?? <Outlet />}</div>
            {skeletonPath && <div className="terminal-route-loading"><RouteLoading pathname={skeletonPath} /></div>}
          </div>
        </main>
      </div>
      <ScrollRestoration />
    </>
  );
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
      { index: true, loader: loadResearchOverview, shouldRevalidate: shouldRevalidateReport, errorElement: <ResearchRouteError />,
        lazy: async () => ({ Component: (await reportPages()).OverviewPage }) },
      { path: '/watchlist', loader: loadWatchlist, shouldRevalidate: revalidateFor(), errorElement: <ResearchRouteError />,
        lazy: async () => ({ Component: (await import('./research/WatchlistPage')).WatchlistPage }) },
      { path: '/daily', loader: loadDaily, errorElement: <ResearchRouteError />,
        lazy: async () => ({ Component: (await import('./research/DailyPage')).DailyPage }) },
      { path: '/screener', loader: loadScreener, errorElement: <ResearchRouteError />,
        shouldRevalidate: revalidateFor('reportId'),
        lazy: async () => ({ Component: (await import('./research/ScreenerPage')).ScreenerPage }) },
      { path: '/screener/compare', loader: loadScreener, errorElement: <ResearchRouteError />,
        shouldRevalidate: revalidateFor('reportId'),
        lazy: async () => ({ Component: (await import('./research/ComparisonPage')).ComparisonPage }) },
      { path: '/earnings', loader: loadEarnings, errorElement: <ResearchRouteError />,
        shouldRevalidate: revalidateFor('instrument', 'start', 'end'),
        lazy: async () => ({ Component: (await import('./research/EarningsPage')).EarningsPage }) },
      { path: '/intelligence', loader: loadEvents, errorElement: <ResearchRouteError />, lazy: async () => ({ Component: (await researchPages()).IntelligencePage }) },
      { path: '/radar', loader: loadRadar, errorElement: <ResearchRouteError />, shouldRevalidate: revalidateFor('reportId'),
        lazy: async () => ({ Component: (await reportPages()).RadarPage }) },
      { path: '/thesis', loader: loadTheses, errorElement: <ResearchRouteError />, lazy: async () => ({ Component: (await researchPages()).ThesisPage }) },
      { path: '/macro', loader: loadMacro, errorElement: <ResearchRouteError />, lazy: async () => ({ Component: (await researchPages()).MacroPage }) },
      { path: '/portfolio', loader: loadPortfolio, errorElement: <ResearchRouteError />, lazy: async () => ({ Component: (await personalPages()).PortfolioPage }) },
      { path: '/lab', loader: loadLab, errorElement: <ResearchRouteError />, lazy: async () => ({ Component: (await personalPages()).LabPage }) },
      { path: '/lab/predictions/:predictionId', loader: loadPrediction, errorElement: <ResearchRouteError />,
        lazy: async () => ({ Component: (await personalPages()).PredictionPage }) },
      { path: '/workspace/history', loader: loadAnswers, errorElement: <ResearchRouteError />,
        lazy: async () => ({ Component: (await import('./research/AnswerHistory')).AnswerHistoryPage }) },
      { path: `${workspacePath}/:answerId?`, loader: loadWorkspace, action: submitWorkspace,
        errorElement: <ResearchRouteError />, lazy: async () => ({ Component: (await researchPages()).WorkspacePage }) },
      { path: '/alerts', loader: loadAlerts, shouldRevalidate: revalidateFor('cursor'), errorElement: <ResearchRouteError />,
        lazy: async () => ({ Component: (await import('./research/AlertsPage')).AlertsPage }) },
      { path: '/agents', loader: loadMonitors, errorElement: <ResearchRouteError />, lazy: async () => ({ Component: (await researchPages()).AgentsPage }) },
      { path: '/history', loader: loadHistory, errorElement: <ResearchRouteError />, lazy: async () => ({ Component: (await reportPages()).HistoryPage }) },
      { path: '/history/:reportId', loader: loadReport, shouldRevalidate: shouldRevalidateReport, errorElement: <ResearchRouteError />,
        lazy: async () => ({ Component: (await reportPages()).ReportPage }) },
      { path: '/history/evidence/:id', loader: loadEvidence,
        errorElement: <ResearchRouteError />, lazy: async () => ({ Component: (await reportPages()).EvidencePage }) },
      { path: '/quality', loader: loadQuality, shouldRevalidate: revalidateFor('days'), errorElement: <ResearchRouteError />,
        lazy: async () => ({ Component: (await import('./research/QualityPage')).QualityPage }) },
      { path: '/sources', loader: loadSettings, errorElement: <ResearchRouteError />, lazy: async () => ({ Component: (await researchPages()).SourcesPage }) },
      { path: '/settings', loader: loadInstrumentSettings, errorElement: <ResearchRouteError />, lazy: async () => ({ Component: (await researchPages()).SettingsPage }) },
      ...[stocksPath, cryptoPath].map((path) => ({
        path,
        loader: loadInstruments,
        lazy: async () => {
          const { StockLayout, StockRouteError } = await stockPages();
          return { Component: StockLayout, ErrorBoundary: StockRouteError };
        },
        children: [
          { index: true, lazy: async () => ({ Component: (await stockPages()).StockLanding }) },
          {
            path: ':instrumentId',
            loader: loadOverview,
            lazy: async () => {
              const { StockDetailPage, StockRouteError } = await stockPages();
              return { Component: StockDetailPage, errorElement: <StockRouteError detail /> };
            },
          },
        ],
      })),
      {
        path: marketListPath,
        loader: loadMarketList,
        element: <MarketListPage />,
        errorElement: <MarketRouteError />,
        shouldRevalidate: revalidateFor(),
      },
      {
        path: `${marketListPath}/:conditionId`,
        loader: loadMarketDetail,
        element: <MarketDetailPage />,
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

createRoot(document.getElementById('root')!).render(<StrictMode><RouterProvider router={router} /></StrictMode>);
