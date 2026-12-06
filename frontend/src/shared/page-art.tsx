import type { ReactNode } from 'react';
import './page-art.css';

type PageTheme = 'stocks' | 'portfolio' | 'macro' | 'polymarket' | 'intelligence' | 'workspace' | 'radar' | 'thesis' | 'history';
const assetBase = `${import.meta.env.BASE_URL}brand/`;

export function PageArt({ theme, kind, className }: { theme: PageTheme; kind: 'icon' | 'empty'; className?: string }) {
  const size = kind === 'icon' ? 40 : 112;
  return <img className={`page-art page-art-${kind}${className ? ` ${className}` : ''}`} alt=""
    src={`${assetBase}${theme}-${kind}-v2.webp`} width={size} height={size}
    loading={kind === 'empty' ? 'lazy' : undefined} decoding="async" />;
}

export function PageHero({ theme, title, description, children }: {
  theme: PageTheme | 'dashboard'; title: string; description?: string; children?: ReactNode;
}) {
  const dashboard = theme === 'dashboard';
  return <header className="page-hero" data-theme={theme}>
    <picture className="page-hero-art" aria-hidden="true">
      <source media="(max-width: 720px)" srcSet={`${assetBase}${theme}-banner-mobile-v2.webp`} width={780} height={390} />
      <img src={`${assetBase}${theme}-banner-v2.webp`} alt="" width={1440} height={480} fetchPriority="high" decoding="async" />
    </picture>
    <div className="page-hero-content">
      <div className="page-hero-title">
        {!dashboard && <PageArt theme={theme} kind="icon" />}
        <h1 tabIndex={-1}>{title}</h1>
      </div>
      {description && <p>{description}</p>}
      {children && <div className="research-actions page-hero-actions">{children}</div>}
    </div>
  </header>;
}
