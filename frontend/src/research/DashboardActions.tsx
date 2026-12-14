import { useEffect, useRef, useState } from 'react';
import type { ReactNode } from 'react';
import { CalendarDays, Plus, X } from 'lucide-react';
import { Link } from 'react-router';
import { remember } from '../shared/preferences';
import { Notice } from '../shared/surfaces';
import { useHiddenAmounts } from './AmountPrivacy';
import type { Priority } from './dashboardViews';
import { currencyKey, localDay, readCashflowSummary } from './cashflow/api';
import type { CashflowSummary } from './cashflow/contract';
import { CashflowEditor } from './cashflow/Editor';
import { useResearchAction } from './ui';

const calendar = new Intl.DateTimeFormat('zh-CN', { year: 'numeric', month: 'long', day: 'numeric' });
const weekday = new Intl.DateTimeFormat('zh-CN', { weekday: 'short' });

function PersonalDate({ demo }: { demo: boolean }) {
  const [today, setToday] = useState(() => new Date());
  useEffect(() => {
    const midnight = new Date();
    midnight.setHours(24, 0, 0, 0);
    const timer = window.setTimeout(() => setToday(new Date()), midnight.getTime() - Date.now() + 100);
    return () => window.clearTimeout(timer);
  }, [today]);
  return <div className="dash-status-strip">
    <span><CalendarDays size={14} aria-hidden="true" /><time dateTime={localDay(today)}>{calendar.format(today)} {weekday.format(today)}</time></span>
    <span>{demo ? '样例账本' : '本地账本'}</span>
  </div>;
}

export function PersonalHeader({ priority, heading, config, refresh, demo }: {
  priority: Priority; heading: ReactNode; config: ReactNode; refresh: () => void; demo: boolean;
}) {
  const hidden = useHiddenAmounts();
  const [sheet, setSheet] = useState<CashflowSummary>();
  const [notice, setNotice] = useState<{ message: string; link: string }>();
  const controller = useRef<AbortController | null>(null);
  const task = useResearchAction();
  useEffect(() => {
    if (hidden) {
      setSheet(undefined);
      setNotice(undefined);
    }
    return () => controller.current?.abort();
  }, [hidden]);

  function open() {
    setNotice(undefined);
    const active = new AbortController();
    controller.current = active;
    void task.execute(async () => {
      // Get the current revision without loading personal notes or transaction details.
      const current = await readCashflowSummary(active.signal);
      if (!active.signal.aborted) setSheet(current);
    });
  }

  return <>
    <header className="page-heading dash-heading dash-personal-heading">
      <div className="page-heading-content">{heading}<PersonalDate demo={demo} /></div>
      <div className="dash-actions">
        {config}
        {!hidden && (priority === 'wealth' ?
          <button type="button" className="research-primary" disabled={task.busy} aria-busy={task.busy}
            aria-haspopup="dialog" onClick={open}><Plus size={17} aria-hidden="true" />记一笔</button> :
          <Link className="research-primary" to="/portfolio#position-editor"><Plus size={17} aria-hidden="true" />录入持仓</Link>)}
      </div>
    </header>
    {!hidden && sheet && <CashflowEditor data={sheet} request={{ mode: 'record' }} close={() => { setSheet(undefined); refresh(); }}
      onSaved={async (month, currency, message) => {
        if (month === localDay().slice(0, 7)) remember(currencyKey, currency);
        setSheet(undefined);
        refresh();
        setNotice({ message, link: `/cashflow?month=${month}&currency=${currency}` });
      }} />}
    {!hidden && task.problem && <Notice tone="error" announce="assertive">
      无法读取账本。<Link className="text-link" to="/cashflow">查看收支</Link>
    </Notice>}
    {!hidden && notice && <Notice tone="success" announce="polite" className="dash-entry-note">
      {notice.message}<Link to={notice.link} className="text-link">查看明细</Link>
      <button type="button" className="icon-control" aria-label="关闭记账提示" onClick={() => setNotice(undefined)}>
        <X size={15} aria-hidden="true" />
      </button>
    </Notice>}
  </>;
}
