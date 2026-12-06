import type { ReactNode } from 'react';

type StateKind = 'empty' | 'error' | 'missing';
type StateLayout = 'page' | 'panel' | 'compact';
export type SkeletonVariant = 'overview' | 'table' | 'detail' | 'panel';

export function StatePanel({ title, description, actions, illustration, kind = 'empty', layout = 'panel', announce }: {
  title: string;
  description?: ReactNode;
  actions?: ReactNode;
  illustration?: ReactNode;
  kind?: StateKind;
  layout?: StateLayout;
  announce?: 'polite' | 'assertive';
}) {
  const Heading = layout === 'page' ? 'h1' : layout === 'compact' ? 'h3' : 'h2';
  return <section className="ui-state" data-kind={kind} data-layout={layout} data-illustrated={illustration ? '' : undefined}>
    {illustration ? <div className="ui-state-illustration" aria-hidden="true">{illustration}</div> :
      <span className="ui-state-icon" aria-hidden="true" />}
    <div className="ui-state-copy" role={announce === 'assertive' ? 'alert' : announce === 'polite' ? 'status' : undefined}>
      <Heading tabIndex={layout === 'page' ? -1 : undefined}>{title}</Heading>
      {description && <div className="ui-state-description">{description}</div>}
    </div>
    {actions && <div className="ui-state-actions">{actions}</div>}
  </section>;
}

export function RetryButton({ onRetry, pending = false, disabled = false, label = '重试' }: {
  onRetry: () => void;
  pending?: boolean;
  disabled?: boolean;
  label?: string;
}) {
  return <button className="research-primary ui-retry" type="button" aria-busy={pending} aria-disabled={pending || undefined}
    disabled={disabled && !pending} onClick={() => { if (!pending && !disabled) onRetry(); }}>
    {pending ? '正在重试…' : label}
  </button>;
}

const tableRows = [0, 1, 2, 3, 4];
const columns = [0, 1, 2, 3];

function SkeletonTable() {
  return <div className="ui-skeleton-table">
    <div className="ui-skeleton-row ui-skeleton-row-head">{columns.map((column) => <span key={column} />)}</div>
    {tableRows.map((row) => <div className="ui-skeleton-row" key={row}>
      {columns.map((column) => <span key={column} />)}
    </div>)}
  </div>;
}

export function LoadingSkeleton({ variant = 'panel', label = '正在加载…' }: {
  variant?: SkeletonVariant;
  label?: string;
}) {
  return <div className="ui-loading" data-variant={variant}>
    <p className="ui-loading-status" role="status">{label}</p>
    <div className="ui-skeleton" aria-hidden="true">
      {variant !== 'panel' && <div className="ui-skeleton-heading"><span /><span /></div>}
      {variant === 'table' && <div className="ui-skeleton-tools"><span /><span /><span /></div>}
      {variant === 'overview' && <div className="ui-skeleton-metrics">
        {[0, 1, 2].map((item) => <div className="ui-skeleton-card" key={item}><span /><span /></div>)}
      </div>}
      {variant === 'overview' || variant === 'table' ? <SkeletonTable /> :
        <div className="ui-skeleton-card ui-skeleton-detail"><span /><span /><span />{variant === 'detail' && <div />}</div>}
    </div>
  </div>;
}
