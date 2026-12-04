import { StrictMode, useEffect, useRef, useState } from 'react';
import type { PropsWithChildren } from 'react';
import { createRoot } from 'react-dom/client';
import {
  Link, NavLink, Outlet, ScrollRestoration, createBrowserRouter, isRouteErrorResponse, matchPath,
  useLocation, useNavigation, useNavigationType, useRevalidator, useRouteError,
} from 'react-router';
import type { Location } from 'react-router';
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
import './styles.css';
import './research/research.css';

const stockPages = () => import('./stocks/StocksPage');
const reportPages = () => import('./research/Overview');
const researchPages = () => import('./research/ResearchPages');
const personalPages = () => import('./research/PersonalPages');
const navigationGroups = [
  { title: '研究中心', items: [['市场总览', '/'], ['情报中心', '/intelligence'], ['机会雷达', '/radar'], ['投资主题', '/thesis']] },
  { title: '市场数据', items: [['美股', stocksPath], ['加密货币', cryptoPath], ['Polymarket', marketListPath], ['宏观经济', '/macro']] },
  { title: '个人研究', items: [['个人持仓', '/portfolio'], ['预测与回测', '/lab'], ['AI 研究工作台', workspacePath], ['自动研究任务', '/agents'], ['研究历史', '/history']] },
  { title: '系统', items: [['数据源管理', '/sources'], ['系统设置', '/settings']] },
];
const compactNavigation = '(max-width: 1100px)';

function TerminalNavigation({ pathname }: { pathname: string }) {
  const [open, setOpen] = useState(() => !window.matchMedia(compactNavigation).matches);
  useEffect(() => {
    const layout = window.matchMedia(compactNavigation);
    const change = () => setOpen(!layout.matches);
    layout.addEventListener('change', change);
    return () => layout.removeEventListener('change', change);
  }, []);
  const active = navigationGroups.flatMap((group) => group.items).find(([, path]) => pathname === path || pathname.startsWith(`${path}/`));
  return <details className="terminal-index" open={open} onToggle={(event) => setOpen(event.currentTarget.open)}>
    <summary>终端导航 {active && `· ${active[0]}`}</summary>
    <nav className="terminal-index-nav" aria-label="终端导航">
      {navigationGroups.map(({ title, items }) => <section className="terminal-nav-group" key={title}>
        <h2>{title}</h2>{items.map(([label, path]) => <NavLink to={path} end={path === '/'} key={path}
          onClick={() => { if (window.matchMedia(compactNavigation).matches) setOpen(false); }}>{label}</NavLink>)}
      </section>)}
    </nav>
  </details>;
}

function TerminalLayout({ children }: PropsWithChildren) {
  const location = useLocation();
  const { pathname } = location;
  const navigation = useNavigation();
  const navigationType = useNavigationType();
  const main = useRef<HTMLElement>(null);
  const previousLocation = useRef<Location | null>(null);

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
            <Link className="wordmark" to="/" aria-label="richman 首页">richman<span className="wordmark-dot" aria-hidden="true">.</span></Link>
            <span className="terminal-subtitle">Personal Research Terminal</span>
          </div>
          <span className="terminal-mode">只读终端</span>
        </div>
      </header>
      <div className="terminal-shell">
        <TerminalNavigation pathname={pathname} />
        <main className="workspace" id="main-content" ref={main} tabIndex={-1}>
          {navigation.state === 'loading' && navigation.location.pathname !== pathname && (
            <p className="navigation-progress" role="status">正在加载…</p>
          )}
          {children ?? <Outlet />}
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

  return (
    <section className="empty-state route-state">
      <h1 tabIndex={-1}>{title}</h1>
      <p>{missing ? '请确认市场链接，或返回列表选择其他市场。' : restricted ? '当前运行地的市场接口不可访问。' : '市场接口暂不可用，请稍后重试。'}</p>
      <div className="error-actions">
        {!missing && (
          <button className="secondary-button" type="button" onClick={() => revalidator.revalidate()} disabled={revalidator.state !== 'idle'}>
            {revalidator.state === 'idle' ? '重试' : '正在重试…'}
          </button>
        )}
        {detail && <MarketBackLink />}
      </div>
    </section>
  );
}

const router = createBrowserRouter([
  {
    path: '/',
    element: <TerminalLayout />,
    hydrateFallbackElement: <TerminalLayout><p className="empty-state route-state" role="status">正在加载…</p></TerminalLayout>,
    children: [
      { index: true, loader: loadResearchOverview, errorElement: <ResearchRouteError />, lazy: async () => ({ Component: (await reportPages()).OverviewPage }) },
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
      { path: '/history/:reportId', loader: loadReport, errorElement: <ResearchRouteError />, lazy: async () => ({ Component: (await reportPages()).ReportPage }) },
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
          <section className="empty-state route-state">
            <h1 tabIndex={-1}>页面不存在</h1>
            <Link className="text-link" to={marketListPath}>返回预测市场</Link>
          </section>
        ),
      },
    ],
  },
]);

createRoot(document.getElementById('root')!).render(<StrictMode><RouterProvider router={router} /></StrictMode>);
