import { useLayoutEffect, useRef, useState } from 'react';
import type { FormEvent } from 'react';
import { ArrowRight, ChevronDown, ChevronRight, RefreshCw, Star, X } from 'lucide-react';
import { Link, useLocation, useNavigate, useNavigation, useNavigationType, useRevalidator, useSearchParams } from 'react-router';
import { PageHeading } from '../shared/page-heading';
import { SearchField } from '../shared/search-field';
import { StatePanel } from '../shared/states';
import { RefreshNotice } from '../shared/pageRefresh';
import { marketDetailPath, marketEventPath, marketListPath, marketTopics, selectedOrder, selectedTopic, sortLabels } from './contract';
import type { ListedMarket, MarketTopic, Order } from './contract';
import { useMarketDirectory } from './useMarketDirectory';
import { FixtureBadge, formatPercent, MarketTime, StatusBadge, tradingLabels } from './display';
import { pastScheduledEnd, useMarketDeadlines } from './useMarketDeadlines';
import { searchInputId } from './navigation';
import { ActivityTabs } from './ActivityTabs';
import { FavoriteButton, useFavorites } from './favorites';
import { useTitles } from './Translation';
import './markets.css';

const filters = [
  { value: 'all', label: '全部' },
  { value: 'open', label: tradingLabels.open },
  { value: 'closed', label: tradingLabels.closed },
] as const;
type MarketFilter = (typeof filters)[number]['value'];
type ListFilters = { query: string; search: string; status: MarketFilter; order: Order };
const changeFormat = new Intl.NumberFormat('zh-CN', { signDisplay: 'exceptZero', maximumFractionDigits: 2 });
const volumeFormat = new Intl.NumberFormat('zh-CN', { notation: 'compact', maximumFractionDigits: 2 });

function sortValue(market: ListedMarket, order: Order, now: number) {
  const change = market.preview?.priceChange24h;
  if (order === 'rising' && change != null) return -change;
  if (order === 'falling' && change != null) return change;
  if (order === 'liquidity' && market.preview?.liquidity != null) return -market.preview.liquidity;
  if (order === 'total' && market.totalVolume != null) return -market.totalVolume;
  if (order === 'volume' && market.preview?.volume24h != null) return -market.preview.volume24h;
  if (order === 'soon' && market.tradingStatus === 'open' && market.marketEndUtc && !pastScheduledEnd(market, now)) {
    return Date.parse(market.marketEndUtc);
  }
  if (order === 'balanced' && market.preview?.outcomePrices) return Math.abs(market.preview.outcomePrices[0] - .5);
  return Infinity;
}

function Amount({ value }: { value?: number | null }) {
  return <span title={value?.toLocaleString('zh-CN')}>{value == null ? '—' : volumeFormat.format(value)}</span>;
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
  const search = params.get('search')?.trim().slice(0, 120) ?? '';
  return {
    order: selectedOrder(params), search,
    query: params.get('q') ?? search,
    status: filters.find(({ value }) => value === params.get('status'))?.value ?? 'all',
  };
}

function filterParams({ query, search, status, order }: ListFilters, topic: MarketTopic, event: string | null = null, favorites = false) {
  const params = new URLSearchParams();
  if (favorites) params.set('favorites', '1');
  else if (event) params.set('event', event);
  else if (topic !== 'all') params.set('topic', topic);
  if (order !== 'default') params.set('sort', order);
  if (search) params.set('search', search);
  if (query && query !== search) params.set('q', query);
  if (status !== 'all') params.set('status', status);
  return params;
}

export function MarketListPage() {
  const [searchParams, setSearchParams] = useSearchParams();
  const { refresh, directory, loadMore, loading, error } = useMarketDirectory(searchParams);
  const { nextCursor, provider, pages } = directory;
  const favorites = useFavorites();
  const savedOnly = searchParams.get('favorites') === '1';
  const markets = savedOnly ? directory.markets.filter(item => favorites.has(item.conditionId)) : directory.markets;
  const now = useMarketDeadlines(markets);
  const navigate = useNavigate();
  const navigation = useNavigation();
  const navigationType = useNavigationType();
  const { key: locationKey } = useLocation();
  const [activeFilters, setActiveFilters] = useState(() => readFilters(searchParams));
  const latestFilters = useRef(activeFilters);
  const searchInput = useRef<HTMLInputElement>(null);
  const { query, search, status, order } = activeFilters;
  const topic = selectedTopic(searchParams);
  const eventSlug = savedOnly ? null : searchParams.get('event');
  const language = useTitles(markets, /\p{Script=Han}/u.test(query));
  const revalidator = useRevalidator();
  const busy = navigation.state !== 'idle' || revalidator.state !== 'idle';
  const urlFilters = readFilters(searchParams);
  const listSearch = urlFilters.search === search && urlFilters.query === query && urlFilters.status === status && urlFilters.order === order
    ? searchParams.toString() : filterParams(activeFilters, topic, eventSlug, savedOnly).toString();
  const normalizedQuery = query.trim().toLowerCase();
  const conditionId = conditionIdPattern.test(normalizedQuery) ? normalizedQuery : null;
  const conditionPath = conditionId ? marketDetailPath(conditionId) : null;
  const openingCondition = conditionPath === navigation.location?.pathname;
  const isFixture = provider === 'demo';
  const official = provider === 'polymarket';
  const hasTopics = !savedOnly && !eventSlug && (topic !== 'all' || official);
  const hasStats = markets.some(market => market.preview);
  const hasTotals = order === 'total' || (!hasStats && markets.some(market => market.totalVolume != null));
  const expanded = pages > 1;
  const canSearch = !savedOnly && official && !eventSlug && !conditionPath && query.trim() !== '' && query.trim() !== search;
  const defaultSort = savedOnly ? '最近加入' : eventSlug ? '事件原序' : search ? '相关度' : status === 'closed' ? '最近关闭' : '24 小时成交量';

  const orderOptions = (Object.keys(sortLabels) as Order[]).filter(key => {
    if (key === 'default' || key === order) return true;
    if (status === 'closed') return key === 'total';
    if (search || eventSlug || savedOnly) return key !== 'newest';
    return key !== 'volume';
  });
  function sortLabel(key: Order) {
    if (key === 'default') return defaultSort;
    const local = !savedOnly && !eventSlug && (search || key === 'balanced');
    return sortLabels[key] + (local ? ' · 已载入' : '');
  }

  useLayoutEffect(() => {
    if (navigationType === 'REPLACE') return;
    const next = readFilters(searchParams);
    const current = latestFilters.current;
    if (next.search === current.search && next.query === current.query &&
      next.status === current.status && next.order === current.order) return;
    latestFilters.current = next;
    setActiveFilters(next);
  }, [locationKey, navigationType, searchParams]);

  const matchingMarkets = markets.filter((market) => {
    if (!normalizedQuery || (!savedOnly && query === search)) return true;
    const zh = language.titles.get(market.conditionId);
    const searchText = [market.question, market.eventTitle, zh?.question, zh?.eventTitle].join(' ').toLowerCase();
    return searchText.includes(normalizedQuery) || market.conditionId === conditionId;
  });
  const visibleMarkets = status === 'all' ? matchingMarkets : matchingMarkets.filter(market => market.tradingStatus === status);
  if (order !== 'default') visibleMarkets.sort((a, b) => sortValue(a, order, now) - sortValue(b, order, now));
  const hasFilters = query !== '' || status !== 'all' || order !== 'default';

  function updateFilters(changes: Partial<ListFilters>) {
    // 导航提交前也要让下一个输入事件读到最新的整组筛选值。
    const next = { ...latestFilters.current, ...changes };
    if (!next.query) next.search = '';
    if (changes.status && (changes.status === 'closed' || latestFilters.current.status === 'closed')) next.order = 'default';
    latestFilters.current = next;
    setActiveFilters(next);
    const nextTopic = navigation.location?.pathname === marketListPath
      ? selectedTopic(new URLSearchParams(navigation.location.search)) : topic;
    setSearchParams(filterParams(next, nextTopic, eventSlug, savedOnly), { replace: true, preventScrollReset: true });
  }

  function detailState(listFocusId: string) {
    return { listSearch, listFocusId };
  }

  function submitSearch(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (canSearch) updateFilters({ search: query.trim(), query: query.trim(), order: 'default' });
    else if (conditionPath && !openingCondition) void navigate(conditionPath, { state: detailState(searchInputId) });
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
        <Link to={savedOnly ? marketListPath : '?favorites=1'} className="secondary-button market-favorites"
          aria-label={savedOnly ? '返回全部市场' : '我的自选'} title={savedOnly ? '返回全部市场' : '我的自选'}>
          <Star size={15} fill={savedOnly ? 'currentColor' : 'none'} aria-hidden="true" />
          <span>{savedOnly ? '返回全部市场' : '我的自选'}</span>{favorites.size}
        </Link>
        {!isFixture && language.control}
        {isFixture ? <FixtureBadge /> : <button className="secondary-button" type="button" disabled={busy || refresh.retrying || loading}
          onClick={refresh.retry} title={expanded ? '刷新并回到首批' : '列表缓存 60 秒'} aria-label="刷新列表">
          <RefreshCw size={15} aria-hidden="true" /><span>{expanded ? '刷新并回到首批' : '刷新列表'}</span>
        </button>}
      </PageHeading>
      <ActivityTabs />
      <RefreshNotice subject="预测市场列表" refresh={refresh} />

      {savedOnly && markets.length > 0 && !!directory.missing && <p className="market-panel-note">部分自选市场暂时无法更新，仅显示已保存的名称与选项。</p>}
      {eventSlug && <div className="market-event-banner">
        <strong>{(markets[0] && language.display(markets[0]).eventTitle) || eventSlug}</strong>
        <Link className="text-link" to={marketListPath}><X size={14} aria-hidden="true" />退出事件</Link>
      </div>}
      {hasTopics && <nav className="market-topics" aria-label="市场分类">
        {(Object.keys(marketTopics) as MarketTopic[]).map(value => (
          <Link key={value} to={{ search: filterParams(activeFilters, value).toString() }}
            aria-current={value === topic ? 'page' : undefined}>{marketTopics[value]}</Link>
        ))}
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
              maxLength={120}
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
            {official && !savedOnly && !eventSlug && <button className="secondary-button" type="submit" disabled={busy || (!conditionPath && !canSearch)}>
              {conditionPath ? '打开详情' : '搜索目录'}
            </button>}
          </form>
          <div className="market-filters segmented-control" role="group" aria-label="交易状态筛选">
            {filters.filter(filter => official || isFixture || filter.value !== 'closed').map(filter => (
              <button key={filter.value} className="segmented-option" type="button"
                aria-pressed={status === filter.value} onClick={() => updateFilters({ status: filter.value })}>
                {official && !savedOnly && filter.value === 'all' ? '未关闭' : filter.value === 'closed' ? '已关闭' : filter.label}
              </button>
            ))}
          </div>
          {official && <select className="field-control market-sort" aria-label="市场排序" value={order}
            onChange={event => updateFilters({ order: event.target.value as Order })}>
            {orderOptions.map(key => <option key={key} value={key}>{sortLabel(key)}</option>)}
          </select>}
        </div>
        <div className="market-filter-note">
          <p id="market-search-scope" className="market-search-scope">
            {savedOnly ? '自选保存在当前浏览器，可按中英文名称筛选。' : eventSlug ? '仅筛选当前事件的合约，输入完整条件 ID 可直达详情。' : official ? search ? <>目录搜索「{search}」 · 按事件展示相关合约</> :
              '输入中英文筛选已载入的市场，按回车搜索目录或打开完整条件 ID。' :
              isFixture ? '输入完整条件 ID 可直达详情' : 'Skewtape · 仅筛选已载入的市场，完整条件 ID 可直达详情。'}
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
        <h2>{savedOnly ? '我的自选' : search ? '搜索结果' : '市场列表'}</h2>
        <div className="market-count" role="status">
          {visibleMarkets.length !== markets.length && <>匹配 <strong>{visibleMarkets.length}</strong> 个 · </>}
          已载入 <strong>{markets.length}</strong> 个{expanded && ' · 自动刷新已暂停'}
        </div>
        {nextCursor && <button type="button" className="text-link market-more" disabled={busy || loading || refresh.retrying}
          onClick={error === 'expired' ? refresh.retry : loadMore}>
          {error === 'expired' ? '翻页失效，刷新列表' : error ? '加载失败，重试' : loading ? '加载中…' : '加载更多'}
        </button>}
        {hasStats && <span className="market-catalog-note">目录参考价 · 24h 变化按首个结果计算，单位为百分点</span>}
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
              {hasStats && <col className="market-cell-change" />}
              {(hasStats || hasTotals) && <col className="market-cell-volume" />}
              {hasStats && <col className="market-cell-liquidity" />}
              <col className="market-cell-date" />
            </colgroup>
            <thead role="rowgroup">
              <tr role="row">
                <th role="columnheader" scope="col">市场</th>
                <th role="columnheader" scope="col">{hasStats ? '结果与参考价' : '结果选项'}</th>
                {hasStats && <th scope="col" className="market-cell-change">24h 变化</th>}
                {(hasStats || hasTotals) && <th scope="col" className="market-cell-volume">{hasTotals ? '累计成交量' : '24h 成交量'}</th>}
                {hasStats && <th scope="col" className="market-cell-liquidity">流动性</th>}
                <th role="columnheader" scope="col">市场结束时间</th>
              </tr>
            </thead>
            <tbody role="rowgroup">
              {visibleMarkets.map((market) => {
                const { question, eventTitle } = language.display(market);
                const change = market.preview?.priceChange24h;
                const linkId = `market-link-${market.conditionId}`;
                return (
                  <tr role="row" key={market.conditionId}>
                    <td role="cell" className="market-cell-title">
                      <FavoriteButton compact market={market} />
                      <Link id={linkId} className="market-link" to={marketDetailPath(market.conditionId)} state={detailState(linkId)}>
                        <span title={market.question}>{question}</span><ChevronRight className="market-arrow" size={16} aria-hidden="true" />
                      </Link>
                      <div className="market-context">
                        {savedOnly && !isFixture && market.source === 'demo' && <FixtureBadge />}
                        <StatusBadge status={market.tradingStatus} />
                        {market.preview && <time title={market.preview.updatedAt} dateTime={market.preview.updatedAt}>
                          更新 {market.preview.updatedAt.slice(5, 10)} {market.preview.updatedAt.slice(11, 16)} UTC
                        </time>}
                        {official && !eventSlug && market.eventSlug && market.marketUrl && market.eventTitle !== market.question &&
                          <Link className="market-event-link" to={marketEventPath(market.eventSlug, status === 'closed')}
                            title={eventTitle ?? undefined}>同事件合约</Link>}
                        {!eventSlug && market.eventTitle && market.eventTitle !== market.question && <span title={market.eventTitle}>{eventTitle}</span>}
                      </div>
                    </td>
                    <td role="cell" className="market-cell-outcomes">
                      <MarketValues market={market} />
                    </td>
                    {hasStats && <td role="cell" className="market-cell-change">
                      <span className="market-field-label" aria-hidden="true">24h 变化</span>
                      <span data-direction={change == null || change === 0 ? undefined : change > 0 ? 'up' : 'down'}>
                        {change == null ? '—' : changeFormat.format(change * 100)}
                      </span>
                    </td>}
                    {(hasStats || hasTotals) && <td role="cell" className="market-cell-volume">
                      <span className="market-field-label" aria-hidden="true">{hasTotals ? '累计成交量' : '24h 成交量'}</span>
                      <Amount value={hasTotals ? market.totalVolume : market.preview?.volume24h} />
                    </td>}
                    {hasStats && <td role="cell" className="market-cell-liquidity">
                      <span className="market-field-label" aria-hidden="true">流动性</span>
                      <Amount value={market.preview?.liquidity} />
                    </td>}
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
          title={language.loading && query ? '正在匹配中文标题…' : savedOnly && !markets.length ? '暂无自选市场' : hasFilters ? '当前列表没有匹配项' : '暂无二元市场'}
          description={savedOnly && !markets.length ? '点击市场标题旁的星标，将市场加入自选。' : canSearch ? '按回车在官方目录中搜索这个关键词。' : nextCursor ? '可以继续加载更多市场。' :
            hasFilters ? '试试其他关键词，或输入完整条件 ID。' : '当前数据源没有返回可展示的二元市场。'}
          actions={hasFilters && (
            <button className="research-ghost-link" type="button" onClick={clearFilters}>
              清除筛选
            </button>
          )}
        />
      )}
      {!isFixture && (nextCursor || expanded) && <div className="market-pagination">
        {error && <span role="alert">{error === 'expired' ? '翻页已失效，请刷新列表。' : '加载失败，已保留当前列表。'}</span>}
        {error === 'expired' ? <button type="button" className="secondary-button" onClick={refresh.retry}>刷新列表</button>
          : nextCursor ? <button type="button" className="secondary-button" disabled={busy || loading || refresh.retrying}
            aria-busy={loading} onClick={loadMore}>
            <ChevronDown size={16} aria-hidden="true" />{loading ? '正在加载…' : error ? '重试加载' : '加载更多市场'}
          </button> : <span>已全部载入</span>}
        <span>已载入 {markets.length} 个</span>
        <button type="button" className="text-link" onClick={() => window.scrollTo({ top: 0 })}>回到顶部</button>
      </div>}
    </div>
  );
}
