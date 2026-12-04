import { useLayoutEffect, useRef, useState } from 'react';
import type { FormEvent } from 'react';
import { Link, useLoaderData, useLocation, useNavigate, useNavigationType, useSearchParams } from 'react-router';
import { marketDetailPath } from './contract';
import type { loadMarketList } from './api';
import { FixtureBadge, MarketTime, StatusBadge, tradingLabels } from './display';
import { searchInputId } from './navigation';

const filters = [
  { value: 'all', label: '全部' },
  { value: 'open', label: tradingLabels.open },
  { value: 'closed', label: tradingLabels.closed },
] as const;
type MarketFilter = (typeof filters)[number]['value'];
type ListFilters = { query: string; status: MarketFilter };
const conditionIdPattern = /^0x[0-9a-f]{64}$/i;
const conditionLinkId = 'market-open-condition';

function readFilters(params: URLSearchParams): ListFilters {
  return {
    query: params.get('q') ?? '',
    status: filters.find(({ value }) => value === params.get('status'))?.value ?? 'all',
  };
}

function filterParams({ query, status }: ListFilters) {
  const params = new URLSearchParams();
  if (query) params.set('q', query);
  if (status !== 'all') params.set('status', status);
  return params;
}

export function MarketListPage() {
  const markets = useLoaderData<typeof loadMarketList>();
  const [searchParams, setSearchParams] = useSearchParams();
  const navigate = useNavigate();
  const navigationType = useNavigationType();
  const { key: locationKey } = useLocation();
  const [activeFilters, setActiveFilters] = useState(() => readFilters(searchParams));
  const latestFilters = useRef(activeFilters);
  const searchInput = useRef<HTMLInputElement>(null);
  const { query, status } = activeFilters;
  const urlFilters = readFilters(searchParams);
  const listSearch = urlFilters.query === query && urlFilters.status === status
    ? searchParams.toString() : filterParams(activeFilters).toString();
  const normalizedQuery = query.trim().toLowerCase();
  const conditionId = conditionIdPattern.test(normalizedQuery) ? normalizedQuery : null;
  const conditionPath = conditionId ? marketDetailPath(conditionId) : null;
  const isFixture = markets.some((market) => market.source === 'demo');

  useLayoutEffect(() => {
    if (navigationType === 'REPLACE') return;
    const next = readFilters(searchParams);
    if (next.query === latestFilters.current.query && next.status === latestFilters.current.status) return;
    latestFilters.current = next;
    setActiveFilters(next);
  }, [locationKey, navigationType, searchParams]);

  const visibleMarkets = markets.filter((market) => {
    const matchesStatus = status === 'all' || market.tradingStatus === status;
    const searchText = `${market.question} ${market.eventTitle ?? ''}`.toLowerCase();
    return matchesStatus && (searchText.includes(normalizedQuery) || market.conditionId === conditionId);
  });
  const hasFilters = query !== '' || status !== 'all';

  function updateFilters(changes: Partial<ListFilters>) {
    // 导航提交前也要让下一个输入事件读到最新的整组筛选值。
    const next = { ...latestFilters.current, ...changes };
    latestFilters.current = next;
    setActiveFilters(next);
    setSearchParams(filterParams(next), { replace: true, preventScrollReset: true });
  }

  function detailState(listFocusId: string) {
    return { listSearch, listFocusId };
  }

  function submitSearch(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (conditionPath) void navigate(conditionPath, { state: detailState(searchInputId) });
  }

  function clearFilters() {
    updateFilters({ query: '', status: 'all' });
    searchInput.current?.focus();
  }

  return (
    <>
      <header className="page-heading">
        <div className="heading-line">
          <h1 tabIndex={-1}>Polymarket 预测市场</h1>
          {isFixture && <FixtureBadge />}
        </div>
      </header>

      <div className="list-toolbar">
        <form className="market-search" onSubmit={submitSearch}>
          <span aria-hidden="true" className="search-icon" />
          <label className="sr-only" htmlFor={searchInputId}>搜索市场、事件或条件 ID</label>
          <input
            id={searchInputId}
            ref={searchInput}
            type="search"
            placeholder="搜索市场、事件或条件 ID"
            aria-describedby="market-search-scope"
            value={query}
            onChange={(event) => updateFilters({ query: event.currentTarget.value })}
          />
        </form>
        <div className="filters" role="group" aria-label="交易状态筛选">
          {filters.map((filter) => (
            <button
              key={filter.value}
              type="button"
              aria-pressed={status === filter.value}
              onClick={() => updateFilters({ status: filter.value })}
            >
              {filter.label}
            </button>
          ))}
        </div>
      </div>

      <p id="market-search-scope" className="market-search-scope">
        {isFixture ? '搜索本地样例。输入完整条件 ID 可打开详情。' : '实时列表只载入部分尚未关闭的二元市场。已关闭或未列出的市场可用完整条件 ID 直达。'}
      </p>
      {conditionPath && (
        <Link id={conditionLinkId} className="secondary-button market-id-link" to={conditionPath} state={detailState(conditionLinkId)}>
          按条件 ID 打开详情 <span aria-hidden="true">→</span>
        </Link>
      )}
      <div className="market-count" role="status">{visibleMarkets.length} 个市场</div>
      {visibleMarkets.length > 0 ? (
        <div className="market-table-wrap">
          <table className="market-table" role="table" aria-label="预测市场列表">
            <colgroup>
              <col className="market-cell-title" />
              <col className="market-cell-outcomes" />
              <col className="market-cell-status" />
              <col className="market-cell-date" />
            </colgroup>
            <thead className="sr-only" role="rowgroup">
              <tr role="row">
                <th role="columnheader" scope="col">市场</th>
                <th role="columnheader" scope="col">结果选项</th>
                <th role="columnheader" scope="col">交易状态</th>
                <th role="columnheader" scope="col">市场结束时间</th>
              </tr>
            </thead>
            <tbody role="rowgroup">
              {visibleMarkets.map((market) => {
                const linkId = `market-link-${market.conditionId}`;
                return (
                  <tr role="row" key={market.conditionId}>
                    <td role="cell" className="market-cell-title">
                      <Link id={linkId} className="market-link" to={marketDetailPath(market.conditionId)} state={detailState(linkId)}>
                        {market.question}<span className="market-arrow" aria-hidden="true">→</span>
                      </Link>
                      {market.eventTitle && <div className="market-context">{market.eventTitle}</div>}
                    </td>
                    <td role="cell" className="market-cell-outcomes">
                      <span className="market-field-label" aria-hidden="true">结果选项</span>
                      <div className="market-values">
                        {market.outcomeLabels.map((label) => <span key={label}>{label}</span>)}
                      </div>
                    </td>
                    <td role="cell" className="market-cell-status"><StatusBadge status={market.tradingStatus} /></td>
                    <td role="cell" className="market-cell-date">
                      <span className="market-field-label" aria-hidden="true">市场结束时间</span>
                      <MarketTime value={market.marketEndUtc} />
                    </td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>
      ) : (
        <section className="empty-state">
          <h2>{hasFilters ? '当前列表没有匹配项' : '暂无二元市场'}</h2>
          {hasFilters && (
            <button className="secondary-button" type="button" onClick={clearFilters}>
              清除筛选
            </button>
          )}
        </section>
      )}
    </>
  );
}
