import { useLayoutEffect, useRef, useState } from 'react';
import type { FormEvent } from 'react';
import { Link, useLoaderData, useLocation, useNavigate, useNavigation, useNavigationType, useSearchParams } from 'react-router';
import { PageArt, PageHero } from '../shared/page-art';
import { SearchField } from '../shared/search-field';
import { StatePanel } from '../shared/states';
import { marketDetailPath } from './contract';
import type { loadMarketList } from './api';
import { FixtureBadge, MarketTime, StatusBadge, tradingLabels } from './display';
import { searchInputId } from './navigation';
import './markets.css';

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
  const navigation = useNavigation();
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
  const openingCondition = conditionPath === navigation.location?.pathname;
  const isFixture = markets.some((market) => market.source === 'demo');

  useLayoutEffect(() => {
    if (navigationType === 'REPLACE') return;
    const next = readFilters(searchParams);
    if (next.query === latestFilters.current.query && next.status === latestFilters.current.status) return;
    latestFilters.current = next;
    setActiveFilters(next);
  }, [locationKey, navigationType, searchParams]);

  const matchingMarkets = markets.filter((market) => {
    const searchText = `${market.question} ${market.eventTitle ?? ''}`.toLowerCase();
    return searchText.includes(normalizedQuery) || market.conditionId === conditionId;
  });
  const filterCounts = {
    all: matchingMarkets.length,
    open: matchingMarkets.filter((market) => market.tradingStatus === 'open').length,
    closed: matchingMarkets.filter((market) => market.tradingStatus === 'closed').length,
  };
  const visibleMarkets = status === 'all' ? matchingMarkets : matchingMarkets.filter((market) => market.tradingStatus === status);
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
    if (conditionPath && !openingCondition) void navigate(conditionPath, { state: detailState(searchInputId) });
  }

  function clearSearch() {
    updateFilters({ query: '' });
    searchInput.current?.focus();
  }

  function clearFilters() {
    updateFilters({ query: '', status: 'all' });
    searchInput.current?.focus();
  }

  return (
    <div className="market-list">
      <PageHero theme="polymarket" title="Polymarket 预测市场" description="查阅二元市场的交易状态、报价和判定规则。">
        {isFixture && <FixtureBadge />}
      </PageHero>

      <div className="research-panel list-toolbar">
        <div className="market-filter-row">
          <form className="market-search" role="search" aria-label="预测市场搜索" onSubmit={submitSearch}>
            <label className="market-control-label" htmlFor={searchInputId}>搜索市场、事件或条件 ID</label>
            <SearchField
              id={searchInputId}
              ref={searchInput}
              placeholder="输入关键词或完整条件 ID"
              aria-describedby="market-search-scope"
              autoCapitalize="off"
              spellCheck={false}
              value={query}
              onValueChange={(query) => updateFilters({ query })}
              onKeyDown={(event) => {
                if (event.key === 'Escape' && query && !event.nativeEvent.isComposing) {
                  event.preventDefault();
                  clearSearch();
                }
              }}
            />
          </form>
          <div className="market-filter-status">
            <span className="market-control-label" aria-hidden="true">交易状态</span>
            <div className="market-filters segmented-control" role="group" aria-label="交易状态筛选">
              {filters.map((filter) => (
                <button
                  key={filter.value}
                  className="segmented-option"
                  type="button"
                  aria-pressed={status === filter.value}
                  aria-label={filter.label}
                  aria-describedby={`market-filter-${filter.value}-count`}
                  onClick={() => updateFilters({ status: filter.value })}
                >
                  {filter.label} <span className="market-filter-count" id={`market-filter-${filter.value}-count`}>
                    {filterCounts[filter.value]}<span className="sr-only"> 个市场</span>
                  </span>
                </button>
              ))}
            </div>
          </div>
        </div>
        <div className="market-filter-note">
          <p id="market-search-scope" className="market-search-scope">
            {isFixture ? '输入完整条件 ID 可直达详情。' : '列表收录部分交易中的二元市场。输入完整条件 ID 可打开其他市场。'}
          </p>
          {conditionPath && (
            <Link id={conditionLinkId} className="research-ghost-link market-id-link" to={conditionPath}
              state={detailState(conditionLinkId)} aria-busy={openingCondition || undefined}
              aria-disabled={openingCondition || undefined}
              onClick={(event) => {
                if (openingCondition && !event.metaKey && !event.ctrlKey && !event.altKey && !event.shiftKey) event.preventDefault();
              }}>
              {openingCondition ? '正在打开详情…' : <>按条件 ID 打开详情 <span aria-hidden="true">→</span></>}
            </Link>
          )}
        </div>
      </div>

      <div className="market-results-heading">
        <h2>市场列表</h2>
        <div className="market-count" role="status">
          <strong>{visibleMarkets.length}</strong> 个市场{hasFilters && <> · 已载入 {markets.length} 个</>}
        </div>
      </div>
      {visibleMarkets.length > 0 ? (
        <div className="market-table-wrap ui-table-frame">
          <table className="market-table ui-table" role="table" aria-label="预测市场列表">
            <colgroup>
              <col className="market-cell-title" />
              <col className="market-cell-outcomes" />
              <col className="market-cell-status" />
              <col className="market-cell-date" />
            </colgroup>
            <thead role="rowgroup">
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
                        <span>{market.question}</span><span className="market-arrow" aria-hidden="true">→</span>
                      </Link>
                      {market.eventTitle && <div className="market-context">{market.eventTitle}</div>}
                    </td>
                    <td role="cell" className="market-cell-outcomes">
                      <span className="market-field-label" aria-hidden="true">结果选项</span>
                      <div className="market-values">
                        {market.outcomeLabels.map((label) => <span key={label}>{label}</span>)}
                      </div>
                    </td>
                    <td role="cell" className="market-cell-status">
                      <span className="market-field-label" aria-hidden="true">交易状态</span>
                      <StatusBadge status={market.tradingStatus} />
                    </td>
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
        <StatePanel layout="compact"
          illustration={<PageArt theme="polymarket" kind="empty" />}
          title={hasFilters ? '当前列表没有匹配项' : '暂无二元市场'}
          description={hasFilters ? '试试其他关键词，或输入完整条件 ID。' : '当前数据源没有返回可展示的二元市场。'}
          actions={hasFilters && (
            <button className="research-ghost-link" type="button" onClick={clearFilters}>
              清除筛选
            </button>
          )}
        />
      )}
    </div>
  );
}
