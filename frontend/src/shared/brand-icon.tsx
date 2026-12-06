export type BrandIconName =
  | 'overview' | 'intelligence' | 'radar' | 'thesis'
  | 'stocks' | 'crypto' | 'polymarket' | 'macro' | 'derivative'
  | 'portfolio' | 'lab' | 'workspace' | 'agents' | 'history'
  | 'sources' | 'settings' | 'search' | 'calendar' | 'menu';

export function BrandIcon({ name, className, size = 20 }: { name: BrandIconName; className?: string; size?: number }) {
  return <img className={className} src={`${import.meta.env.BASE_URL}brand/${name}-icon-v2.webp`}
    width={size} height={size} alt="" aria-hidden="true" decoding="async" />;
}
