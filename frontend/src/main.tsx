import { StrictMode, useEffect, useRef, useState } from 'react';
import type { KeyboardEvent, MouseEvent, PropsWithChildren } from 'react';
import { createRoot } from 'react-dom/client';
import {
  Link, NavLink, Outlet, ScrollRestoration, createBrowserRouter, isRouteErrorResponse, matchPath,
  useLocation, useNavigate, useNavigation, useNavigationType, useRevalidator, useRouteError,
} from 'react-router';
import type { Location, ShouldRevalidateFunctionArgs } from 'react-router';
import { RouterProvider } from 'react-router/dom';
import { loadMarketDetail, loadMarketList } from './prediction-markets/api';
import { marketListPath } from './prediction-markets/contract';
import { MarketDetailPage } from './prediction-markets/MarketDetail';
import { MarketListPage } from './prediction-markets/MarketList';
import { MarketBackLink, restoreMarketListFocus } from './prediction-markets/navigation';
import { loadInstruments, loadOverview } from './stocks/api';
import { cryptoPath, stocksPath } from './stocks/contract';
import {
  loadEvents, loadEvidence, loadHistory, loadLab, loadMacro, loadMonitors, loadOverview as loadResearchOverview,
  loadInstrumentSettings, loadPortfolio, loadPrediction, loadRadar, loadReport, loadSettings, loadTheses,
  loadWorkspace, submitWorkspace, workspacePath,
} from './research/api';
import { ResearchRouteError } from './research/ui';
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
const navIcons: Record<string, string> = {
  '/': 'M3 13h8V3H3v10zm0 8h8v-6H3v6zm10 0h8V11h-8v10zm0-18v6h8V3h-8z',
  '/intelligence': 'M13 2L3 14h8l-1 8 10-12h-8l1-8z',
  '/radar': 'M12 2a10 10 0 1 0 10 10h-2a8 8 0 1 1-8-8V2zm0 4a6 6 0 1 0 6 6h-2a4 4 0 1 1-4-4V6zm0 4a2 2 0 1 0 2 2 2 2 0 0 0-2-2z',
  '/thesis': 'M4 5h16M4 10h12M4 15h16M4 20h9',
  [stocksPath]: 'M4 19h16M5 15l4-4 3 3 6-7',
  [cryptoPath]: 'M12 2v20M17 6H9.5a3.5 3.5 0 0 0 0 7h5a3.5 3.5 0 0 1 0 7H7',
  [marketListPath]: 'M4 18V6m6 12V10m6 8V4m4 14H2',
  '/macro': 'M3 21h18M5 21V9l7-5 7 5v12M9 21v-6h6v6',
  '/portfolio': 'M21 12V7H5a2 2 0 0 1 0-4h14v4M3 5v14a2 2 0 0 0 2 2h16v-5M18 14h.01',
  '/lab': 'M9 3h6M10 3v5l-5 9a2 2 0 0 0 1.7 3h10.6a2 2 0 0 0 1.7-3l-5-9V3',
  [workspacePath]: 'M21 15a2 2 0 0 1-2 2H7l-4 4V5a2 2 0 0 1 2-2h14a2 2 0 0 1 2 2z',
  '/agents': 'M12 2v4m0 12v4M4.93 4.93l2.83 2.83m8.48 8.48l2.83 2.83M2 12h4m12 0h4M4.93 19.07l2.83-2.83m8.48-8.48l2.83-2.83',
  '/history': 'M12 8v4l3 3m6-3a9 9 0 1 1-18 0 9 9 0 0 1 18 0z',
  '/sources': 'M4 6c0 1.66 3.58 3 8 3s8-1.34 8-3-3.58-3-8-3-8 1.34-8 3zm0 6c0 1.66 3.58 3 8 3s8-1.34 8-3m-16 6c0 1.66 3.58 3 8 3s8-1.34 8-3V6',
  '/settings': 'M12 15a3 3 0 1 0 0-6 3 3 0 0 0 0 6zm7.4-3a1.7 1.7 0 0 0 .34 1.87l.06.06a2 2 0 1 1-2.83 2.83l-.06-.06a1.7 1.7 0 0 0-1.87-.34 1.7 1.7 0 0 0-1 1.51V18a2 2 0 1 1-4 0v-.09a1.7 1.7 0 0 0-1-1.51 1.7 1.7 0 0 0-1.87.34l-.06.06a2 2 0 1 1-2.83-2.83l.06-.06a1.7 1.7 0 0 0 .34-1.87 1.7 1.7 0 0 0-1.51-1H4a2 2 0 1 1 0-4h.09a1.7 1.7 0 0 0 1.51-1 1.7 1.7 0 0 0-.34-1.87l-.06-.06a2 2 0 1 1 2.83-2.83l.06.06a1.7 1.7 0 0 0 1.87.34h.08a1.7 1.7 0 0 0 1-1.51V4a2 2 0 1 1 4 0v.09a1.7 1.7 0 0 0 1 1.51 1.7 1.7 0 0 0 1.87-.34l.06-.06a2 2 0 1 1 2.83 2.83l-.06.06a1.7 1.7 0 0 0-.34 1.87v.08a1.7 1.7 0 0 0 1.51 1H20a2 2 0 1 1 0 4h-.09a1.7 1.7 0 0 0-1.51 1z',
};

const navigationGroups = [
  { title: '研究中心', items: [['市场总览', '/'], ['情报中心', '/intelligence'], ['机会雷达', '/radar'], ['投资主题', '/thesis']] },
  { title: '市场数据', items: [['美股行情', stocksPath], ['加密货币', cryptoPath], ['Polymarket', marketListPath], ['宏观经济', '/macro']] },
  { title: '个人研究', items: [['个人持仓', '/portfolio'], ['预测与回测', '/lab'], ['AI 研究工作台', workspacePath], ['自动研究任务', '/agents'], ['研究历史', '/history']] },
  { title: '系统', items: [['数据源管理', '/sources'], ['系统设置', '/settings']] },
];
const navigationItems = navigationGroups.flatMap(({ items }) => items);
const compactNavigation = '(max-width: 960px)';
const navigationKeywords: Record<string, string> = {
  '/': '首页 overview dashboard', '/intelligence': '新闻 news', '/radar': '信号 signal',
  '/thesis': '论点 thesis', [stocksPath]: '股票 stock equity', [cryptoPath]: '币 crypto BTC',
  [marketListPath]: '预测市场 prediction polymarket', '/macro': 'CPI 利率 macro',
  '/portfolio': '资产 组合 portfolio holdings', '/lab': '实验 lab backtest', [workspacePath]: '提问 workspace',
  '/agents': '监控 agents monitor', '/history': '报告 archive history', '/sources': '连接 sources', '/settings': '配置 settings',
};

function NavIcon({ path }: { path: string }) {
  const d = navIcons[path];
  if (!d) return null;
  return (
    <svg className="terminal-nav-icon" viewBox="0 0 24 24" width="15" height="15" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
      <path d={d} />
    </svg>
  );
}

function TerminalClock() {
  const [now, setNow] = useState(() => new Date().toISOString());
  useEffect(() => {
    const tick = () => setNow(new Date().toISOString());
    const id = window.setInterval(tick, 15_000);
    return () => window.clearInterval(id);
  }, []);
  return <time className="terminal-clock" dateTime={now} title={`${now.slice(0, 16).replace('T', ' ')} UTC`}>
    {now.slice(11, 16)} <span>UTC</span>
  </time>;
}

function NavigationLinks({ onSelect }: { onSelect?: (event: MouseEvent<HTMLAnchorElement>) => void }) {
  return <nav className="terminal-index-nav" aria-label="终端导航">
    {navigationGroups.map(({ title, items }) => <section className="terminal-nav-group" key={title}>
      <h2>{title}</h2>{items.map(([label, path]) => <NavLink to={path} end={path === '/'} key={path} onClick={onSelect}>
        <NavIcon path={path} /><span>{label}</span>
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
      <span className="terminal-menu-icon" aria-hidden="true" />
    </button>
    <dialog className="ui-dialog terminal-drawer" id="terminal-navigation-drawer" data-placement="start"
      aria-labelledby="terminal-navigation-title" ref={drawer}
      onClick={(event) => { if (event.target === event.currentTarget) event.currentTarget.close(); }}>
      <header className="ui-dialog-head">
        <h2 id="terminal-navigation-title">终端导航</h2>
        <button className="secondary-button terminal-jump-close" type="button" aria-label="关闭终端导航"
          onClick={() => drawer.current?.close()}>×</button>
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
  const navigate = useNavigate();
  const { pathname } = useLocation();
  const shortcut = navigator.platform.startsWith('Mac') ? '⌘ K' : 'Ctrl K';
  const terms = query.trim().toLowerCase().split(/\s+/).filter(Boolean);
  const groups = navigationGroups.map(({ title, items }) => ({
    title,
    items: items.filter(([label, path]) => terms.every((term) => `${label} ${path} ${navigationKeywords[path]}`.toLowerCase().includes(term))),
  })).filter(({ items }) => items.length > 0);

  useEffect(() => {
    const shortcutListener = (event: globalThis.KeyboardEvent) => {
      if (event.defaultPrevented || event.isComposing || event.repeat || !(event.metaKey || event.ctrlKey) ||
          event.altKey || event.shiftKey || event.key.toLowerCase() !== 'k') return;
      const command = dialog.current;
      if (!command || (!command.open && document.querySelector('dialog:modal'))) return;
      event.preventDefault();
      if (!command.open) command.showModal();
    };
    window.addEventListener('keydown', shortcutListener);
    return () => window.removeEventListener('keydown', shortcutListener);
  }, []);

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
      const firstPath = groups[0]?.items[0]?.[1];
      if (firstPath) jump(firstPath);
      return;
    }
    if (event.key !== 'ArrowDown' && event.key !== 'ArrowUp') return;
    const buttons = Array.from(results.current?.querySelectorAll('button') ?? []);
    const index = buttons.findIndex((button) => button === event.target);
    if (index < 0 && event.target !== search.current) return;
    event.preventDefault();
    const next = event.key === 'ArrowDown' ? buttons[index + 1] : buttons[index - 1];
    (next ?? search.current)?.focus();
  }

  return <>
    <button className="button-quiet terminal-jump-trigger" type="button" aria-label="快速跳转" aria-haspopup="dialog"
      aria-keyshortcuts="Meta+K Control+K" onClick={() => dialog.current?.showModal()}>
      <SearchIcon /><span>快速跳转</span><kbd aria-hidden="true">{shortcut}</kbd>
    </button>
    <dialog className="ui-dialog terminal-jump" data-placement="top" aria-label="快速跳转" ref={dialog} onClose={() => setQuery('')} onKeyDown={moveFocus}
      onClick={(event) => { if (event.target === event.currentTarget) event.currentTarget.close(); }}>
      <div className="ui-dialog-head terminal-jump-input">
        <SearchField autoFocus ref={search} aria-label="搜索页面" placeholder="例如持仓、宏观或行情"
          value={query} onValueChange={updateQuery} />
        <button type="button" className="secondary-button terminal-jump-close" aria-label="关闭快速跳转" onClick={() => dialog.current?.close()}>×</button>
      </div>
      <div className="ui-dialog-body terminal-jump-results" ref={results}>
        {groups.map(({ title, items }) => <section className="terminal-jump-group" key={title}>
          <h2>{title}</h2>
          {items.map(([label, path]) => <button key={path} type="button" data-current={pathname === path || pathname.startsWith(`${path}/`)}
            onClick={() => jump(path)}><NavIcon path={path} /><span>{label}</span><span className="terminal-jump-arrow" aria-hidden="true">↗</span></button>)}
        </section>)}
        {!groups.length && <StatePanel layout="compact" title="没有匹配的页面" announce="polite" />}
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
  return <TerminalLayout><RouteLoading pathname={pathname} /></TerminalLayout>;
}

function TerminalLayout({ children }: PropsWithChildren) {
  const location = useLocation();
  const { pathname } = location;
  const navigation = useNavigation();
  const revalidation = useRevalidator().state;
  const navigationType = useNavigationType();
  const main = useRef<HTMLElement>(null);
  const previousLocation = useRef<Location | null>(null);
  const shouldFocusAfterRetry = useRef(false);
  const [skeletonKey, setSkeletonKey] = useState<string>();
  const pendingLocation = navigation.state === 'loading' && !navigation.formMethod && navigation.location.pathname !== pathname
    ? navigation.location : null;
  const pendingKey = pendingLocation?.key;
  const skeletonPath = pendingLocation && skeletonKey === pendingKey ? pendingLocation.pathname : null;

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
    if (matchPath(marketListPath, pathname)) {
      if (from && navigationType === 'POP' && restoreMarketListFocus(from, location)) return;
    } else {
      window.scrollTo(0, 0);
    }
    main.current?.querySelector('h1')?.focus({ preventScroll: true });
  }, [children, location, navigationType, pathname]);

  return (
    <>
      <a className="skip-link" href="#main-content">跳到主要内容</a>
      <header className="terminal-bar">
        <div className="terminal-bar-inner">
          <div className="terminal-brand">
            <TerminalMobileNavigation />
            <Link className="wordmark" to="/" aria-label="richman 首页">
              <img className="wordmark-mark" src={`${import.meta.env.BASE_URL}brand/richman-mark-v2.webp`} alt="" width={30} height={30} />
              <span>richman<span className="wordmark-dot" aria-hidden="true">.</span></span>
            </Link>
            <span className="terminal-subtitle">金融研究终端</span>
          </div>
          <div className="terminal-bar-right">
            <TerminalJump />
            <TerminalClock />
          </div>
        </div>
      </header>
      <div className="terminal-shell">
        <aside className="terminal-index"><NavigationLinks /></aside>
        <main className="workspace" id="main-content" ref={main} tabIndex={-1}>
          {pendingLocation && <div className="navigation-progress" aria-hidden="true" />}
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
    hydrateFallbackElement: <TerminalFallback />,
    children: [
      { index: true, loader: loadResearchOverview, shouldRevalidate: shouldRevalidateReport, errorElement: <ResearchRouteError />,
        lazy: async () => ({ Component: (await reportPages()).OverviewPage }) },
      { path: '/intelligence', loader: loadEvents, errorElement: <ResearchRouteError />, lazy: async () => ({ Component: (await researchPages()).IntelligencePage }) },
      { path: '/radar', loader: loadRadar, errorElement: <ResearchRouteError />, lazy: async () => ({ Component: (await reportPages()).RadarPage }) },
      { path: '/thesis', loader: loadTheses, errorElement: <ResearchRouteError />, lazy: async () => ({ Component: (await researchPages()).ThesisPage }) },
      { path: '/macro', loader: loadMacro, errorElement: <ResearchRouteError />, lazy: async () => ({ Component: (await researchPages()).MacroPage }) },
      { path: '/portfolio', loader: loadPortfolio, errorElement: <ResearchRouteError />, lazy: async () => ({ Component: (await personalPages()).PortfolioPage }) },
      { path: '/lab', loader: loadLab, errorElement: <ResearchRouteError />, lazy: async () => ({ Component: (await personalPages()).LabPage }) },
      { path: '/lab/predictions/:predictionId', loader: loadPrediction, errorElement: <ResearchRouteError />,
        lazy: async () => ({ Component: (await personalPages()).PredictionPage }) },
      { path: `${workspacePath}/:answerId?`, loader: loadWorkspace, action: submitWorkspace,
        errorElement: <ResearchRouteError />, lazy: async () => ({ Component: (await researchPages()).WorkspacePage }) },
      { path: '/agents', loader: loadMonitors, errorElement: <ResearchRouteError />, lazy: async () => ({ Component: (await researchPages()).AgentsPage }) },
      { path: '/history', loader: loadHistory, errorElement: <ResearchRouteError />, lazy: async () => ({ Component: (await reportPages()).HistoryPage }) },
      { path: '/history/:reportId', loader: loadReport, shouldRevalidate: shouldRevalidateReport, errorElement: <ResearchRouteError />,
        lazy: async () => ({ Component: (await reportPages()).ReportPage }) },
      { path: '/history/evidence/:id', loader: loadEvidence,
        errorElement: <ResearchRouteError />, lazy: async () => ({ Component: (await reportPages()).EvidencePage }) },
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
        shouldRevalidate: ({ currentUrl, nextUrl, defaultShouldRevalidate }) => (
          currentUrl.pathname === nextUrl.pathname && currentUrl.search !== nextUrl.search ? false : defaultShouldRevalidate
        ),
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
