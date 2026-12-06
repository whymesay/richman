import type { ReactNode } from 'react';
import { BrandIcon } from './brand-icon';
import type { BrandIconName } from './brand-icon';
import './page-art.css';

type PageTheme = 'stocks' | 'portfolio' | 'macro' | 'polymarket' | 'intelligence' | 'workspace' | 'radar' | 'thesis' | 'history';
const assetBase = `${import.meta.env.BASE_URL}brand/`;

export function PageArt({ theme, kind, className }: (
  { theme: PageTheme; kind: 'empty' } | { theme: BrandIconName; kind: 'icon' }
) & { className?: string }) {
  const classes = `page-art page-art-${kind}${className ? ` ${className}` : ''}`;
  if (kind === 'icon') return <BrandIcon name={theme} className={classes} size={40} />;
  return <img className={classes} alt="" src={`${assetBase}${theme}-empty-v2.webp`}
    width={112} height={112} loading="lazy" decoding="async" />;
}

export function PageHero({ theme, title, description, children, icon }: {
  theme: PageTheme | 'dashboard'; title: string; description?: string; children?: ReactNode; icon?: BrandIconName;
}) {
  const dashboard = theme === 'dashboard';
  return <header className="page-hero" data-theme={theme}>
    <picture className="page-hero-art" aria-hidden="true">
      <source media="(max-width: 720px)" srcSet={`${assetBase}${theme}-banner-mobile-v2.webp`} width={780} height={390} />
      <img src={`${assetBase}${theme}-banner-v2.webp`} alt="" width={1440} height={480} fetchPriority="high" decoding="async" />
    </picture>
    <span className="page-hero-ambience" aria-hidden="true" />
    <div className="page-hero-content">
      <div className="page-hero-title">
        {!dashboard && <PageArt theme={icon ?? theme} kind="icon" />}
        <h1 tabIndex={-1}>{title}</h1>
      </div>
      {description && <p>{description}</p>}
      {children && <div className="research-actions page-hero-actions">{children}</div>}
    </div>
  </header>;
}
