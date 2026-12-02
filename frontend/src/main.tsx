import { StrictMode, useEffect, useRef } from 'react';
import type { PropsWithChildren } from 'react';
import { createRoot } from 'react-dom/client';
import {
  Link, NavLink, Outlet, ScrollRestoration, createBrowserRouter, isRouteErrorResponse, matchPath, redirect,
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
import { stocksPath } from './stocks/contract';
import './styles.css';

const stockPages = () => import('./stocks/StocksPage');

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
          <Link className="wordmark" to="/" aria-label="richman 首页">
            richman<span className="wordmark-dot" aria-hidden="true">.</span>
          </Link>
          <nav className="terminal-nav" aria-label="终端导航">
            <NavLink to={stocksPath}>行情</NavLink>
            <NavLink to={marketListPath}>Polymarket</NavLink>
          </nav>
          <span className="terminal-mode">只读终端</span>
        </div>
      </header>
      <main className="workspace" id="main-content" ref={main} tabIndex={-1}>
        {navigation.state === 'loading' && navigation.location.pathname !== pathname && (
          <p className="navigation-progress" role="status">正在加载…</p>
        )}
        {children ?? <Outlet />}
      </main>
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
      { index: true, loader: () => redirect(marketListPath) },
      {
        path: stocksPath,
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
      },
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
