import { useLayoutEffect, useRef, useState } from 'react';
import { Link, useLoaderData, useLocation, useNavigationType, useSearchParams } from 'react-router';
import { marketDetailPath } from './contract';
import type { loadMarketList } from './api';
import { FixtureBadge, MarketTime, StatusBadge, tradingLabels } from './display';

const filters = [
  { value: 'all', label: '全部' },
  { value: 'open', label: tradingLabels.open },
  { value: 'closed', label: tradingLabels.closed },
] as const;
type MarketFilter = (typeof filters)[number]['value'];
type ListFilters = { query: string; status: MarketFilter };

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
  const navigationType = useNavigationType();
  const { key: locationKey } = useLocation();
  const [activeFilters, setActiveFilters] = useState(() => readFilters(searchParams));
  const latestFilters = useRef(activeFilters);
  const { query, status } = activeFilters;
  const listSearch = filterParams(activeFilters).toString();
  const normalizedQuery = query.trim().toLowerCase();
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
    return matchesStatus && searchText.includes(normalizedQuery);
  });

  function updateFilters(changes: Partial<ListFilters>) {
    // 导航提交前也要让下一个输入事件读到最新的整组筛选值。
    const next = { ...latestFilters.current, ...changes };
    latestFilters.current = next;
    setActiveFilters(next);
    setSearchParams(filterParams(next), { replace: true });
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
        <div className="market-search">
          <span aria-hidden="true" className="search-icon" />
          <label className="sr-only" htmlFor="market-search">搜索市场或事件</label>
          <input
            id="market-search"
            type="search"
            placeholder="搜索市场或事件"
            value={query}
            onChange={(event) => updateFilters({ query: event.currentTarget.value })}
          />
        </div>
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
              {visibleMarkets.map((market) => (
                <tr role="row" key={market.conditionId}>
                  <td role="cell" className="market-cell-title">
                    <Link
                      className="market-link"
                      to={marketDetailPath(market.conditionId)}
                      state={{ listSearch }}
                    >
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
              ))}
            </tbody>
          </table>
        </div>
      ) : (
        <section className="empty-state">
          <h2>{markets.length ? '没有符合条件的市场' : '暂无二元市场'}</h2>
          {markets.length > 0 && (
            <button className="secondary-button" type="button" onClick={() => updateFilters({ query: '', status: 'all' })}>
              清除筛选
            </button>
          )}
        </section>
      )}
    </>
  );
}
