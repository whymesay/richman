import { useLayoutEffect, useRef, useState } from 'react';
import type { FormEvent } from 'react';
import { ArrowRight, Bitcoin, ChartNoAxesCombined, ChevronRight, Landmark, RefreshCw, Waves, X } from 'lucide-react';
import { Link, useLoaderData, useLocation, useNavigate, useNavigation, useNavigationType, useRevalidator, useSearchParams } from 'react-router';
import { PageHeading } from '../shared/page-heading';
import { SearchField } from '../shared/search-field';
import { StatePanel } from '../shared/states';
import { RefreshNotice, usePageRefresh } from '../shared/pageRefresh';
import { marketDetailPath, marketListPath, marketTopics, selectedTopic } from './contract';
import type { ListedMarket, MarketTopic } from './contract';
import { readMarketList, type loadMarketList } from './api';
import { FixtureBadge, formatPercent, MarketTime, StatusBadge, tradingLabels } from './display';
import { pastScheduledEnd, useMarketDeadlines } from './useMarketDeadlines';
import { searchInputId } from './navigation';
import './markets.css';

const filters = [
  { value: 'all', label: '全部' },
  { value: 'open', label: tradingLabels.open },
  { value: 'closed', label: tradingLabels.closed },
] as const;
type MarketFilter = (typeof filters)[number]['value'];
type Order = 'default' | 'volume' | 'soon' | 'balanced';
type ListFilters = { query: string; status: MarketFilter; order: Order };
const topicIcons = { all: Waves, finance: ChartNoAxesCombined, economy: Landmark, crypto: Bitcoin };
const sortLabels: Record<Order, string> = { default: '默认顺序', volume: '24 小时成交量', soon: '即将结束', balanced: '价格接近 50%' };
const volumeFormat = new Intl.NumberFormat('zh-CN', { notation: 'compact', maximumFractionDigits: 2 });

function sortValue(market: ListedMarket, order: Order, now: number) {
  if (order === 'volume' && market.preview?.volume24h != null) return -market.preview.volume24h;
  if (order === 'soon' && market.tradingStatus === 'open' && market.marketEndUtc && !pastScheduledEnd(market, now)) {
    return Date.parse(market.marketEndUtc);
  }
  if (order === 'balanced' && market.preview?.outcomePrices) return Math.abs(market.preview.outcomePrices[0] - .5);
  return Infinity;
}

function MarketValues({ market }: { market: ListedMarket }) {
  const prices = market.preview?.outcomePrices;
  if (!prices) return <div className="market-values">
    {market.outcomeLabels.map(label => <span key={label} data-outcome={label}>{label}</span>)}
  </div>;
  return <div className="market-price-preview">
    <div className="market-price-pair">
      {market.outcomeLabels.map((label, i) => <span key={label} data-outcome={label}>
        {label} <b>{formatPercent(prices[i])}</b>
      </span>)}
    </div>
    <div className="market-price-split" aria-hidden="true">
      {prices.map((price, i) => <i key={market.outcomeLabels[i]} data-outcome={market.outcomeLabels[i]}
        style={{ flex: price }} />)}
    </div>
  </div>;
}
const conditionIdPattern = /^0x[0-9a-f]{64}$/i;
const conditionLinkId = 'market-open-condition';

function readFilters(params: URLSearchParams): ListFilters {
  const key = params.get('sort');
  return {
    order: key && Object.hasOwn(sortLabels, key) ? key as Order : 'default',
    query: params.get('q') ?? '',
    status: filters.find(({ value }) => value === params.get('status'))?.value ?? 'all',
  };
}

function filterParams({ query, status, order }: ListFilters, topic: MarketTopic) {
  const params = new URLSearchParams();
  if (topic !== 'all') params.set('topic', topic);
  if (order !== 'default') params.set('sort', order);
  if (query) params.set('q', query);
  if (status !== 'all') params.set('status', status);
  return params;
}

export function MarketListPage() {
  const initial = useLoaderData<typeof loadMarketList>();
  const [searchParams, setSearchParams] = useSearchParams();
  const refresh = usePageRefresh(initial, (_, signal) => readMarketList(searchParams, signal), 60_000);
  const markets = refresh.data;
  const now = useMarketDeadlines(markets);
  const navigate = useNavigate();
  const navigation = useNavigation();
  const navigationType = useNavigationType();
  const { key: locationKey } = useLocation();
  const [activeFilters, setActiveFilters] = useState(() => readFilters(searchParams));
  const latestFilters = useRef(activeFilters);
  const searchInput = useRef<HTMLInputElement>(null);
  const { query, status, order } = activeFilters;
  const topic = selectedTopic(searchParams);
  const revalidator = useRevalidator();
  const busy = navigation.state !== 'idle' || revalidator.state !== 'idle';
  const urlFilters = readFilters(searchParams);
  const listSearch = urlFilters.query === query && urlFilters.status === status && urlFilters.order === order
    ? searchParams.toString() : filterParams(activeFilters, topic).toString();
  const normalizedQuery = query.trim().toLowerCase();
  const conditionId = conditionIdPattern.test(normalizedQuery) ? normalizedQuery : null;
  const conditionPath = conditionId ? marketDetailPath(conditionId) : null;
  const openingCondition = conditionPath === navigation.location?.pathname;
  const isFixture = markets.some((market) => market.source === 'demo');

  const hasTopics = topic !== 'all' || !isFixture;
  const hasStats = markets.some(market => market.preview);

  useLayoutEffect(() => {
    if (navigationType === 'REPLACE') return;
    const next = readFilters(searchParams);
    if (next.query === latestFilters.current.query && next.status === latestFilters.current.status && next.order === latestFilters.current.order) return;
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
  if (order !== 'default') visibleMarkets.sort((a, b) => sortValue(a, order, now) - sortValue(b, order, now));
  const hasFilters = query !== '' || status !== 'all' || order !== 'default';

  function updateFilters(changes: Partial<ListFilters>) {
    // 导航提交前也要让下一个输入事件读到最新的整组筛选值。
    const next = { ...latestFilters.current, ...changes };
    latestFilters.current = next;
    setActiveFilters(next);
    const nextTopic = navigation.location?.pathname === marketListPath
      ? selectedTopic(new URLSearchParams(navigation.location.search)) : topic;
    setSearchParams(filterParams(next, nextTopic), { replace: true, preventScrollReset: true });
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
    updateFilters({ query: '', status: 'all', order: 'default' });
    searchInput.current?.focus();
  }

  return (
    <div className="market-list">
      <PageHeading title="Polymarket 预测市场" description="查看二元市场的隐含概率、结算规则与兑付结果。">
        {isFixture ? <FixtureBadge /> : <button className="secondary-button" type="button" disabled={busy || refresh.retrying}
          onClick={refresh.retry} title="列表缓存 60 秒" aria-label="刷新列表">
          <RefreshCw size={15} aria-hidden="true" /><span>刷新列表</span>
        </button>}
      </PageHeading>
      <RefreshNotice subject="预测市场列表" refresh={refresh} />

      {hasTopics && <nav className="market-topics" aria-label="市场分类">
        {(Object.keys(marketTopics) as MarketTopic[]).map(value => {
          const Icon = topicIcons[value];
          return <Link key={value} to={{ search: filterParams(activeFilters, value).toString() }}
            aria-current={value === topic ? 'page' : undefined}>
            <Icon size={16} aria-hidden="true" />{marketTopics[value]}
          </Link>;
        })}
      </nav>}
      <div className="list-toolbar">
        <div className="market-filter-row">
          <form className="market-search" role="search" aria-label="预测市场搜索" onSubmit={submitSearch}>
            <label className="sr-only" htmlFor={searchInputId}>搜索市场、事件或条件 ID</label>
            <SearchField
              id={searchInputId}
              ref={searchInput}
              placeholder="搜索市场、事件或条件 ID"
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
          <select className="field-control market-sort" aria-label="市场排序" value={order}
            onChange={event => updateFilters({ order: event.target.value as Order })}>
            {Object.entries(sortLabels).map(([key, label]) => <option key={key} value={key}>{label}</option>)}
          </select>
        </div>
        <div className="market-filter-note">
          <p id="market-search-scope" className="market-search-scope">
            {isFixture ? '输入完整条件 ID 可直达详情' : '仅搜索已载入的市场。输入完整条件 ID 可直达其他市场。'}
          </p>
          {conditionPath && (
            <Link id={conditionLinkId} className="research-ghost-link market-id-link" to={conditionPath}
              state={detailState(conditionLinkId)} aria-busy={openingCondition || undefined}
              aria-disabled={openingCondition || undefined}
              onClick={(event) => {
                if (openingCondition && !event.metaKey && !event.ctrlKey && !event.altKey && !event.shiftKey) event.preventDefault();
              }}>
              {openingCondition ? '正在打开详情…' : <>按条件 ID 打开详情 <ArrowRight size={15} aria-hidden="true" /></>}
            </Link>
          )}
        </div>
      </div>

      <div className="market-results-heading">
        <h2>市场列表</h2>
        <div className="market-count" role="status">
          <strong>{visibleMarkets.length}</strong> 个市场{visibleMarkets.length !== markets.length && <> · 已载入 {markets.length} 个</>}
        </div>
        {hasStats && <span className="market-catalog-note">参考价来自市场目录，详情以盘口和成交为准。</span>}
        {hasFilters && visibleMarkets.length > 0 && <button className="button-quiet market-reset" type="button" onClick={clearFilters}>
          <X size={14} aria-hidden="true" />清除筛选
        </button>}
      </div>
      {visibleMarkets.length > 0 ? (
        <div className="market-table-wrap ui-table-frame">
          <table className="market-table ui-table" role="table" aria-label="预测市场列表">
            <colgroup>
              <col className="market-cell-title" />
              <col className="market-cell-outcomes" />
              {hasStats && <col className="market-cell-volume" />}
              <col className="market-cell-status" />
              <col className="market-cell-date" />
            </colgroup>
            <thead role="rowgroup">
              <tr role="row">
                <th role="columnheader" scope="col">市场</th>
                <th role="columnheader" scope="col">{hasStats ? '结果与参考价' : '结果选项'}</th>
                {hasStats && <th role="columnheader" scope="col" className="market-cell-volume">24 小时成交量</th>}
                <th role="columnheader" scope="col" className="market-cell-status">交易状态</th>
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
                        <span>{market.question}</span><ChevronRight className="market-arrow" size={16} aria-hidden="true" />
                      </Link>
                      {market.eventTitle && market.eventTitle !== market.question && <div className="market-context">{market.eventTitle}</div>}
                    </td>
                    <td role="cell" className="market-cell-outcomes">
                      <MarketValues market={market} />
                    </td>
                    {hasStats && <td role="cell" className="market-cell-volume">
                      <span className="market-field-label" aria-hidden="true">24h 成交量</span>
                      <span title={market.preview?.volume24h?.toLocaleString('zh-CN')}>
                        {market.preview?.volume24h != null ? volumeFormat.format(market.preview.volume24h) : '—'}
                      </span>
                      {market.preview && <small title={market.preview.updatedAt}>
                        更新 <time dateTime={market.preview.updatedAt}>{market.preview.updatedAt.slice(5, 10)} {market.preview.updatedAt.slice(11, 16)} UTC</time>
                      </small>}
                    </td>}
                    <td role="cell" className="market-cell-status">
                      <StatusBadge status={market.tradingStatus} />
                    </td>
                    <td role="cell" className="market-cell-date">
                      <span className="market-field-label" aria-hidden="true">结束时间</span>
                      <MarketTime value={market.marketEndUtc} />
                      {pastScheduledEnd(market, now) && <small className="market-overdue">已到预定时间</small>}
                    </td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>
      ) : (
        <StatePanel layout="compact"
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
