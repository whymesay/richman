import type { MouseEvent } from 'react';
import { ArrowLeft } from 'lucide-react';
import { Link, matchPath, useLocation, useNavigate } from 'react-router';
import type { Location } from 'react-router';
import { activityPath, marketListPath } from './contract';

export const searchInputId = 'market-search';

export function restoreMarketListFocus(from: Location, to: Location) {
  const focusId = from.state?.listFocusId;
  if (!matchPath(`${marketListPath}/:conditionId`, from.pathname) || typeof focusId !== 'string'
    || from.state.listSearch !== new URLSearchParams(to.search).toString()) return false;

  const target = document.getElementById(focusId) ?? document.getElementById(searchInputId);
  if (!target) return false;
  target.focus({ preventScroll: true });
  target.scrollIntoView({ block: 'nearest' });
  return true;
}

function isSameTabClick(event: MouseEvent<HTMLAnchorElement>) {
  return !event.defaultPrevented && event.button === 0
    && !event.metaKey && !event.altKey && !event.ctrlKey && !event.shiftKey;
}

export function MarketBackLink() {
  const { state } = useLocation();
  const navigate = useNavigate();
  if (typeof state?.activitySearch === 'string') {
    return <Link className="back-link" to={{ pathname: activityPath, search: state.activitySearch }}>
      <ArrowLeft size={15} aria-hidden="true" />返回市场监控
    </Link>;
  }
  const search = typeof state?.listSearch === 'string' && state.listSearch ? `?${state.listSearch}` : '';

  function returnToList(event: MouseEvent<HTMLAnchorElement>) {
    if (typeof state?.listFocusId !== 'string' || !isSameTabClick(event)) return;
    event.preventDefault();
    void navigate(-1);
  }

  return (
    <Link className="back-link" to={{ pathname: marketListPath, search }} onClick={returnToList}>
      <ArrowLeft size={15} aria-hidden="true" /> 返回预测市场
    </Link>
  );
}
