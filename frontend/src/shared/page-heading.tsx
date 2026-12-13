import type { ReactNode } from 'react';

export function PageHeading({ title, description, children }: {
  title: string;
  description?: string;
  children?: ReactNode;
}) {
  return <header className="page-heading">
    <div className="page-heading-content">
      <h1 tabIndex={-1}>{title}</h1>
      {description && <p>{description}</p>}
    </div>
    {children && <div className="page-heading-actions">{children}</div>}
  </header>;
}
