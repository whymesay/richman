import { useEffect, useState } from 'react';
import { Link, useLocation, useSearchParams } from 'react-router';
import { Star } from 'lucide-react';
import { AssetIcon, instrumentNames } from '../shared/AssetIcon';
import { FixtureBadge, UtcTime } from '../shared/display';
import { LoadingSkeleton, StatePanel } from '../shared/states';
import { TableFrame } from '../shared/surfaces';
import { formatChange } from '../shared/price';
import { readQualityScreen } from '../research/company/api';
import { delta, periods, sources } from '../research/company/common';
import { cashDivergence, directionMatch, earningsLink, earningsStatus, focusQuality, periodConflict, qualityLabel } from '../research/company/quality';
import type { QualityRow, QualityScreen } from '../research/company/contract';
import type { EquityOpinion, ScreenerRow } from '../research/contract';
import { BoardPages } from './BoardPages';
import { BoardDailyLookup } from './BoardDailyLookup';
import { BoardFilingLookup } from './BoardFilingLookup';
import type { BoardRefresh } from './BoardDailyLookup';
import { directoryState, stockPath } from './contract';
import type { MarketBoard } from './contract';
import { SignalLink, signalFor } from './EquitySignal';
import './research-board.css';

const filters = { '': '全部公司', opposed: '价格与经营相反', cash: '利润与现金流相反',
  period: '单季与近一年相反', earnings: '30 天内财报' };
const fundamentals = { '': '全部经营情况', improving: '经营改善', weakening: '经营走弱', mixed: '经营分化',
  missing: '缺少可比财报' };
const ordering = { '': '优先核对分歧', relative: '跑赢 SPY 优先', growth: '收入增长优先',
  margin: '利润率改善优先', earnings: '财报日期最近', symbol: '股票代码 A–Z' };
type Criterion = keyof typeof filters;
type Order = keyof typeof ordering;
const pageSize = 12;

// A daily lookup may replace either side of an archived comparison. Only compare
// the two actual series on screen, never a cached excess return from a different pair.
function relative(row: ScreenerRow, spy?: ScreenerRow) {
  if (!spy || spy.status !== 'fresh' || row.status !== 'fresh' || spy.currency !== row.currency ||
    !spy.source || !row.source || (spy.source === 'demo') !== (row.source === 'demo') ||
    row.return20Pct == null || spy.return20Pct == null) return null;
  const prices = row.closeHistory.slice(-21);
  const benchmark = spy.closeHistory.slice(-21);
  if (prices.length !== 21 || benchmark.length !== 21 ||
    prices.some((item, i) => item.sessionDate !== benchmark[i].sessionDate)) return null;
  return row.return20Pct - spy.return20Pct;
}

function combine(row: ScreenerRow, quality: QualityRow | undefined, rolling: boolean, stale: boolean, spy?: ScreenerRow) {
  const focus = quality && focusQuality(quality, rolling);
  const match = stale ? null : directionMatch(signalFor(row), focus);
  const cash = cashDivergence(focus?.bridge);
  const contrast = quality?.period === 'quarter' && periodConflict(quality);
  const event = stale ? null : quality?.nextEarnings;
  const issue = match === 'opposed' || !!cash || !!contrast;
  return { row, quality, focus, rolling, contrast, match, cash, event, issue, excess: relative(row, spy) };
}

type Study = ReturnType<typeof combine>;

function fits(item: Study, criterion: Criterion) {
  switch (criterion) {
    case '': return true;
    case 'opposed': return criterion === item.match;
    case 'cash': return !!item.cash;
    case 'period': return !!item.contrast;
    case 'earnings': return item.event && !item.event.stale;
  }
}

function score(item: Study, order: Order) {
  switch (order) {
    case 'relative': return item.excess;
    case 'growth': return item.focus?.bridge?.growthPct;
    case 'margin': return item.focus?.bridge?.marginChangePp;
    case 'earnings': return item.event && !item.event.stale ? -Date.parse(item.event.date) : null;
    default: return Number(item.issue);
  }
}

function sortStudies(a: Study, b: Study, order: Order) {
  if (order === 'symbol') return a.row.symbol.localeCompare(b.row.symbol);
  const left = score(a, order), right = score(b, order);
  return left == null || right == null ? Number(left == null) - Number(right == null) : right - left;
}

function movement(label: string, value: number | null | undefined, unit = '%') {
  return <span className="rb-number" data-change={value ? value > 0 ? 'up' : 'down' : undefined}>
    <small className="rb-inline-title" aria-hidden>{label}</small>
    {unit === '' ? delta(value ?? null, '') : formatChange(value).replace('%', unit)}
  </span>;
}

function StudyTable({ data, opinions, watched }: {
  data: Study[]; opinions: Map<string, EquityOpinion>; watched: Set<string>;
}) {
  const state = directoryState(useLocation());
  return <TableFrame className="rb-frame" label="多空与经营对照">
    <table className="ui-table rb-table" data-sticky="first">
      <caption className="sr-only">多空与经营对照</caption>
      <thead><tr>
        <th scope="col">公司<small>收盘日</small></th>
        <th scope="col">20 日趋势</th>
        <th scope="col">经营变化<small>财报期末</small></th>
        <th scope="col">核对事项</th>
        <th scope="col" className="table-number">20 日涨跌<small>较 SPY</small></th>
        <th scope="col" className="table-number">收入同比<small>营业利润率变化</small></th>
        <th scope="col" className="table-number">营业利润增减<small>自由现金流增减</small></th>
      </tr></thead>
      <tbody>{data.map(({ row, quality, focus, rolling, contrast, match, cash, event, excess }) => {
        const id = row.instrumentId;
        const bridge = focus?.bridge;
        const label = focus ? qualityLabel(focus) : '缺少财报';
        return <tr key={id}>
          <th scope="row">
            <Link className="md-key" to={stockPath(id)} state={state} aria-label={row.symbol + ' 行情详情'}
              title={instrumentNames[row.symbol] ?? row.name}>
              <AssetIcon symbol={row.symbol} size={25} />
              <span><span className="md-symbol">{row.symbol}
                {watched.has(id) && <Star size={12} fill="currentColor" aria-label="已自选" role="img" />}</span>
                <small>{row.status === 'fresh' ? row.sessionDate : row.status === 'stale' ? '日线过期' : '日线缺失'}</small>
              </span>
            </Link>
          </th>
          <td><SignalLink row={row} opinion={opinions.get(id)} state={state} /></td>
          <td>
            <Link className="rb-filing" to={stockPath(id) + '?study=quality' + (rolling ? '&basis=ttm' : '')}
              state={state} data-trend={focus?.trend}
              title={quality?.source && sources[quality.source] || undefined}
              aria-label={row.symbol + ' · ' + label + '，核对财报拆解'}>
              {label}
              {quality?.period && quality.end && <small>{rolling ? '近一年' : periods[quality.period]} <time dateTime={quality.end}>{quality.end}</time></small>}
            </Link>
          </td>
          <td className="rb-check" data-priority={match === 'opposed' || match === 'pending' || !!cash || !!event || !!contrast}>
            {match === 'opposed' && <span>价格与经营相反</span>}
            {match === 'pending' && <span title={'须晚于 ' + focus?.comparisonAfter}>待财报后收盘</span>}
            {cash && <span>{cash}</span>}
            {contrast && <span>{contrast}</span>}
            {event && <Link className="text-link" to={earningsLink(id, event.date)} title={event.date}
              aria-label={row.symbol + ' 财报 ' + event.date + ' ' + earningsStatus(event)}>
              财报 {event.date} · {earningsStatus(event)}</Link>}
            {match !== 'opposed' && match !== 'pending' && !cash && !event && !contrast && (match === 'aligned' ? '方向一致' : '—')}
          </td>
          <td className="table-number">{movement('20 日涨跌', row.status === 'fresh' ? row.return20Pct : null)}{movement('较 SPY', excess, ' pp')}</td>
          <td className="table-number">{movement('收入同比', bridge?.growthPct)}{movement('营业利润率变化', bridge?.marginChangePp, ' pp')}</td>
          <td className="table-number">
            {movement('营业利润增减', bridge?.operatingChange, '')}
            {movement('自由现金流增减', bridge?.cashChange, '')}
            {bridge?.purchaseBasis === 'productivePurchases' && <small>生产性资产口径</small>}
            {!rolling && quality?.bridge?.cashBasis && quality.bridge.cashBasis !== 'direct' && <small>现金流推算</small>}
          </td>
        </tr>;
      })}</tbody>
    </table>
  </TableFrame>;
}

export function ResearchBoard({ board, rows, opinions, refresh, change, clear }: {
  board: MarketBoard; rows: ScreenerRow[]; opinions: Map<string, EquityOpinion>; refresh: BoardRefresh;
  change: (key: string, option: string) => void; clear: () => void;
}) {
  const [query] = useSearchParams();
  const [snapshot, setSnapshot] = useState<{ screen: QualityScreen; stale: boolean } | null>();
  const [attempt, setAttempt] = useState(0);
  const demo = board.dataMode === 'demo';
  useEffect(() => {
    const request = new AbortController();
    readQualityScreen(demo, AbortSignal.any([request.signal, AbortSignal.timeout(15_000)]))
      .then(screen => { if (!request.signal.aborted) setSnapshot({ screen, stale: false }); })
      .catch(error => {
        if (request.signal.aborted) return;
        // Discard data on contract, scope and authorization errors. A transport
        // outage can keep the dated financials but cannot assert a current match.
        const interrupted = !(error instanceof Response) || [500, 503, 504].includes(error.status);
        setSnapshot(old => old && interrupted && old.screen.demo === demo ? { ...old, stale: true } : null);
      });
    return () => request.abort();
  }, [demo, board.freshnessCheckedAt, attempt]);

  if (snapshot === undefined) return <LoadingSkeleton variant="table" label="正在读取本地财报…" />;
  if (!snapshot) return <StatePanel kind="error" title="暂时无法核对本地财报" announce="polite"
    actions={<button type="button" className="secondary-button" onClick={() => {
      setSnapshot(undefined); setAttempt(n => n + 1);
    }}>重新读取财报</button>} />;

  const { screen, stale } = snapshot;
  const quality = new Map(screen.rows.map(item => [item.instrumentId, item]));
  const spy = board.rows.find(row => row.instrumentId === 'ARCX:SPY');
  const rolling = query.get('basis') === 'ttm';
  const data = rows.map(row => combine(row, quality.get(row.instrumentId), rolling, stale, spy));
  const options = Object.keys(filters) as Criterion[];
  const criterion = options.find(key => key === query.get('co')) ?? '';
  const fund = Object.keys(fundamentals).find(key => key === query.get('fund')) ?? '';
  const companies = data.filter(item => !fund || (item.focus?.trend ?? 'missing') === fund);
  const order = (Object.keys(ordering) as Order[]).find(key => key === query.get('rank')) ?? '';
  const filtered = companies.filter(item => fits(item, criterion)).sort((a, b) => sortStudies(a, b, order));
  const pages = Math.max(1, Math.ceil(filtered.length / pageSize));
  const page = Math.max(1, Math.min(pages, Math.floor(Number(query.get('page'))) || 1));
  const selected = filtered.slice((page - 1) * pageSize, page * pageSize);
  return <>
    <div className="md-content rb-content">
      {stale && <div className="rb-stale" role="status">
        <span>财报刷新失败，所示财务数据核对于 <UtcTime value={screen.checkedAt} />。已暂停价格与经营对照、财报日历及补齐操作。</span>
        <button type="button" className="text-link" onClick={() => setAttempt(n => n + 1)}>重新读取财报</button>
      </div>}
      <div className="rb-controls">
        <div role="group" aria-label="经营交叉筛选" className="rb-quick">
          {options.map(key => <button key={key} type="button" aria-pressed={criterion === key}
            onClick={() => change('co', key === criterion ? '' : key)}>{filters[key]} <b>{companies.filter(item => fits(item, key)).length}</b></button>)}
        </div>
        <select className="field-control rb-check-filter" aria-label="核对事项筛选" value={criterion}
          onChange={e => change('co', e.target.value)}>
          {options.map(key => <option key={key} value={key}>{filters[key]} · {companies.filter(item => fits(item, key)).length}</option>)}
        </select>
        <select className="field-control" aria-label="经营周期" value={rolling ? 'ttm' : ''} onChange={e => change('basis', e.target.value)}>
          <option value="">最新报告期</option>
          <option value="ttm">近 12 个月</option>
        </select>
        <select className="field-control" aria-label="经营筛选" value={fund} onChange={e => change('fund', e.target.value)}>
          {Object.entries(fundamentals).map(([key, label]) => <option key={key} value={key}>{label}</option>)}
        </select>
        <select className="field-control" aria-label="研究排序" value={order} onChange={e => change('rank', e.target.value)}>
          {Object.entries(ordering).map(([key, label]) => <option key={key} value={key}>{label}</option>)}
        </select>
      </div>
      <div className="rb-summary">
        <span role="status">匹配 {filtered.length} 家 · {rolling ? '近 12 个月同比' : '最新报告期同比'} · 增减额为百万美元</span>
        {demo ? <FixtureBadge /> : <BoardDailyLookup key={query.toString()} rows={selected.map(item => item.row)}
          refresh={refresh} benchmark={spy} />}
      </div>
      {!demo && <BoardFilingLookup screen={screen} refresh={() => setAttempt(n => n + 1)} scope={query.toString()} stale={stale}
        coverage={selected.map(({ row, focus }) => ({
          id: row.instrumentId, symbol: row.symbol, comparable: !!focus?.trend, cash: focus?.bridge?.cashChange != null,
        }))} />}
      {selected.length ? <StudyTable data={selected} watched={new Set(board.watched)} opinions={opinions} />
        : stale && (criterion === 'opposed' || criterion === 'earnings') ?
          <StatePanel layout="compact" title="当前筛选需要最新财报" description="请重新读取财报或切换核对事项。" />
        : <StatePanel layout="compact" title="没有符合条件的公司" description="可调整多空或经营筛选。基金不参与财报对照。"
          actions={<button type="button" className="secondary-button" onClick={clear}>清除筛选</button>} />}
      <BoardPages page={page} pages={pages} change={change} />
    </div>
    <div className="md-note">
      <span>仅比较美元计价公司股。点趋势看价格依据，点经营变化查财报。收入和营业利润率同比同升为改善，同降为走弱。</span>
      <span>单季与近一年相反指收入、营业利润率、营业利润或自由现金流至少一项同比反向，优先显示第一项。近一年缺期不补算。</span>
      <span>比较方向须有晚于财报披露日的收盘价。披露日未知时按采集日核对。两者同向或相反均不代表因果关系。</span>
      <span>较 SPY 只比较同期 20 个交易日的涨跌幅，pp 为百分点。财报日期取自本地日历，待更新日期不计入筛选。</span>
      <span>日线核对 <UtcTime value={board.freshnessCheckedAt} /> · 报表核对 <UtcTime value={screen.checkedAt} /></span>
    </div>
  </>;
}
