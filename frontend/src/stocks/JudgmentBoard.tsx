import { useEffect, useState } from 'react';
import { Link, useLocation, useSearchParams } from 'react-router';
import { Star } from 'lucide-react';
import { readJudgments } from '../research/company/api';
import { fmt, delta } from '../research/company/common';
import type { ScreenerRow } from '../research/contract';
import { AssetIcon } from '../shared/AssetIcon';
import { formatChange, formatPrice } from '../shared/price';
import { FixtureBadge } from '../shared/display';
import { LoadingSkeleton, StatePanel } from '../shared/states';
import { SignalBadge, directionLabels } from './EquitySignal';
import { directoryState, stockPath } from './contract';
import type { JudgmentBook, JudgmentRow, MarketBoard } from './contract';
import { JudgmentMethod, Vote } from './JudgmentEvidence';
import { AccuracySummary } from './JudgmentReview';
import { checks, fraction, judgmentHorizon, judgmentStatus, lead, matchesCheck, pct, relativeMove, sameDirection } from './judgmentMetrics';
import type { EvidenceFilter } from './judgmentMetrics';
import { BoardPages } from './BoardPages';
import { BoardJudgmentUpdates } from './BoardFilingLookup';
import './judgment.css';
import './judgment-board.css';

const filters = { '': '全部', ...directionLabels, missing: '待数据' };
type Filter = keyof typeof filters;
const priority = { bullish: 0, bearish: 0, neutral: 1, missing: 2 };
const size = 16;

function ArchiveResults({ book, recent, showRecent }: {
  book: JudgmentBook; recent: boolean; showRecent: (value: boolean) => void;
}) {
  const count = book.rows.filter(s => s.accuracy?.accuracy.count).length;
  const report = recent ? book.recent : book.accuracy;
  if (!report || !count) return <p>点公司进入综合判断，先补齐个股与 SPY 日线、SEC 报表。数据足够后可逐段核对历史命中。</p>;
  const gap = lead(report);
  return <details className="cj-global">
    <summary>全目录 {book.horizon} 日检验 · {recent ? '2022 年起' : '全期'}
      <b>{pct(report.accuracy.ratePct)}</b> <span>命中 {fraction(report.accuracy)}</span>
      <span>同日始终看多 {pct(report.alwaysUp.ratePct)}</span>
      {gap != null && <em data-vote={gap > 0 ? 'bullish' : gap < 0 ? 'bearish' : undefined}>{delta(gap, ' pp')}</em>}
    </summary>
    <div className="cj-line">
      <div className="segmented-control" role="group" aria-label="目录验证时段">
        <button className="segmented-option" type="button" aria-pressed={!recent} onClick={() => showRecent(false)}>全期</button>
        <button className="segmented-option" type="button" aria-pressed={recent} onClick={() => showRecent(true)}>2022 年起</button>
      </div>
      <small>按窗口汇总 · 全期 {count} / {book.rows.length} 家有方向样本 · 不随当前筛选改变</small>
    </div>
    <AccuracySummary data={report} book />
    <p>只统计本机目录有历史的公司，无法代表全市场。不同公司上市时间不一，行业可能集中，未纳入已移出目录的股票。</p>
  </details>;
}

type Item = { stock: ScreenerRow; row: JudgmentRow; direction: keyof typeof priority };

function JudgmentTable({ items, watched, book, recent }: {
  items: Item[]; watched: Set<string>; book: JudgmentBook; recent: boolean;
}) {
  const state = directoryState(useLocation());
  return <table className="cj-table">
    <caption className="sr-only">综合判断与历史验证</caption>
    <thead><tr>
      <th scope="col">公司<small>收盘日 · 美元</small></th>
      <th scope="col">综合判断<small>核对依据</small></th>
      <th scope="col">相对强弱<small>20 日较 SPY</small></th>
      <th scope="col">技术趋势<small>20 日涨跌</small></th>
      <th scope="col">经营变化<small>收入同比</small></th>
      <th scope="col">估值位置<small>市盈率 · 分位</small></th>
      <th scope="col">{book.horizon} 日命中<small>{recent ? '2022 年起' : '全期'} · 多空合计</small></th>
    </tr></thead>
    <tbody>{items.map(({ stock: { instrumentId: id, symbol }, row }) => {
      const c = row.current;
      const score = (recent ? row.recent : row.accuracy)?.accuracy;
      const same = sameDirection(row, recent);
      const url = stockPath(id) + '?study=judgment' + (book.horizon === 20 ? '' : '&horizon=' + book.horizon) +
        (recent ? '&cohort=recent' : '');
      const name = c?.direction ? directionLabels[c.direction] : '待数据';
      return <tr key={id}>
        <th scope="row">
          <Link className="md-key" to={url} state={state} aria-label={symbol + ' · 综合' + name}>
            <AssetIcon symbol={symbol} size={24} />
            <span className="cj-listing">
              <span className="md-symbol">{symbol}{watched.has(id) && <Star size={12} aria-label="已自选" />}</span>
              <small className="cj-date">{c?.sessionDate ?? '暂无日线'}</small>
              {c && <small className="cj-price">{formatPrice(c.close)}</small>}
            </span>
          </Link>
        </th>
        <td><Link className="cj-open" to={url} state={state} aria-label={symbol + ' · 查看综合依据'}>
          <SignalBadge direction={c?.direction} /><small>{judgmentStatus(row)}</small>
          {row.experiment && row.experiment.direction !== c?.direction &&
            <small className="cj-scarce">20 日实验判断为{directionLabels[row.experiment.direction]}</small>}
        </Link></td>
        <td data-label="相对强弱"><Vote direction={c?.strength ?? null} /><small>{c ? delta(relativeMove(c), ' pp') : '—'}</small></td>
        <td data-label="技术趋势"><Vote direction={c?.trend ?? null} /><small>{formatChange(c?.return20Pct)}</small>
          {row.residualVol63Pct != null && <small>特有波动 {row.residualVol63Pct.toFixed(2)}%</small>}
        </td>
        <td data-label="经营变化"><Vote direction={c?.operations ?? null} /><small>{c?.operations ? formatChange(row.financials?.growthPct) : '—'}</small></td>
        <td data-label="估值位置"><Vote direction={c?.valuation ?? null} /><small>{fmt(c?.pe, '×')} · {pct(c?.peRankPct)}</small></td>
        <td data-label={book.horizon + ' 日命中' + (recent ? ' · 2022 年起' : '')}><b>{pct(score?.ratePct)}</b>
          <small>{fraction(score)}{!same && score?.count && score.count < 20 ? ' · 样本少' : ''}</small>
          {same && <small className={same.count < 20 ? 'cj-scarce' : ''}>
            同向 {fraction(same)}{same.count < 20 && ' · 少'}
          </small>}
        </td>
      </tr>;
    })}</tbody>
  </table>;
}

export default function JudgmentBoard({ board, rows, change, clear }: {
  board: MarketBoard; rows: ScreenerRow[]; change: (key: string, option: string) => void; clear: () => void;
}) {
  const [query] = useSearchParams();
  const [book, setBook] = useState<JudgmentBook | null>();
  const [attempt, setAttempt] = useState(0);
  const demo = board.dataMode === 'demo';
  const horizon = judgmentHorizon(query.get('horizon'));
  const recent = query.get('cohort') === 'recent';
  useEffect(() => {
    const task = new AbortController();
    readJudgments(demo, horizon, AbortSignal.any([task.signal, AbortSignal.timeout(30_000)]))
      .then(result => { if (!task.signal.aborted) setBook(result); })
      .catch(() => { if (!task.signal.aborted) setBook(null); });
    return () => task.abort();
  }, [demo, attempt, horizon, board.freshnessCheckedAt]);
  if (book === undefined || (book && book.horizon !== horizon)) return <LoadingSkeleton variant="table" label="核对本机日线和历史申报…" />;
  if (!book) return <StatePanel kind="error" title="无法核对综合判断" announce="polite"
    actions={<button className="secondary-button" type="button" onClick={() => {
      setBook(undefined); setAttempt(v => v + 1);
    }}>重新读取</button>} />;

  const byKey = new Map(book.rows.map(entry => [entry.instrumentId, entry]));
  const watched = new Set(board.watched);
  const all: Item[] = rows.flatMap(stock => {
    const row = byKey.get(stock.instrumentId);
    return row ? [{ stock, row, direction: row.current?.direction ?? 'missing' }] : [];
  });
  const keys = Object.keys(filters) as Filter[];
  const active = keys.find(k => k === query.get('call')) ?? '';
  const check = (Object.keys(checks) as EvidenceFilter[]).find(k => query.get('check') === k) ?? '';
  const matched = all.filter(i => matchesCheck(i.row, recent, check));
  const filtered = matched.filter(i => !active || i.direction === active).sort((a, b) =>
    Number(watched.has(b.stock.instrumentId)) - Number(watched.has(a.stock.instrumentId)) ||
    priority[a.direction] - priority[b.direction] || a.stock.symbol.localeCompare(b.stock.symbol));
  const pages = Math.ceil(filtered.length / size);
  const page = Math.max(1, Math.min(pages, Math.floor(Number(query.get('page'))) || 1));
  const selected = filtered.slice((page - 1) * size, page * size);
  return <div className="cj cj-board">
    <div className="eq-filter" role="group" aria-label="综合判断筛选">
      <span>综合判断</span>
      {keys.map(k => <button key={k} type="button" data-bias={k} onClick={() => change('call', active === k ? '' : k)}
        aria-pressed={active === k}>{filters[k]} <b>{k ? matched.filter(i => i.direction === k).length : matched.length}</b></button>)}
      <select aria-label="研究条件" className="field-control" value={check} onChange={e => change('check', e.target.value)}>
        {(Object.keys(checks) as EvidenceFilter[]).filter(k =>
          (k !== 'risk' && k !== 'challenge') || check === k || all.some(item => item.row.experiment)).map(k => <option key={k} value={k}>{checks[k]}</option>)}
      </select>
    </div>
    <div className="md-content">
      <div className="cj-intro">
        <div className="cj-line"><h3>价格与经营估值</h3>
          {demo ? <FixtureBadge /> : <small>{book.readOnly && '只读归档 · '}Yahoo Finance · SEC</small>}
          <div className="segmented-control" role="group" aria-label="目录检验周期">
            {([5, 20, 60] as const).map(h => <button type="button" className="segmented-option" key={h}
              aria-pressed={horizon === h} onClick={() => change('horizon', h === 20 ? '' : String(h))}>{h} 日</button>)}
          </div>
          <small className="cj-push">{book.readOnly ? '归档核对日' : '最近完整收盘'} {book.expected} · 美元</small>
        </div>
        <Link className="cj-test-link" to="/stocks/research/validation">
          <b>样本外检验</b><span>扩展股票池 · 看空对照与扣费表现</span><span aria-hidden>→</span>
        </Link>
        <Link className="cj-test-link" to="/stocks/research/validation?tab=breadth">
          <b>等覆盖检验</b><span>335 家小盘股与 235 家 IWM 持仓股 · 看空错因与扣费复核</span><span aria-hidden>→</span>
        </Link>
        <Link className="cj-test-link" to="/stocks/research/validation?tab=breadth&panel=watch&bias=bearish">
          <b>前瞻研究清单</b><span>2026-12-24 封存 · 328 家中原规则看空 38 家，尚待验证</span><span aria-hidden>→</span>
        </Link>
        <ArchiveResults book={book} recent={recent} showRecent={v => change('cohort', v ? 'recent' : '')} />
        {!demo && !book.readOnly && <BoardJudgmentUpdates rows={selected} scope={query.toString()} book={book}
          refresh={() => setAttempt(n => n + 1)} />}
      </div>
      {filtered.length ? <JudgmentTable items={selected} watched={watched} book={book} recent={recent} />
        : <StatePanel layout="compact" title="没有符合条件的公司" description="综合判断只覆盖可比公司股。"
          actions={<button type="button" className="secondary-button" onClick={clear}>清除筛选</button>} />}
      <BoardPages page={page} pages={pages} change={change} />
    </div>
    <p>价格组与经营估值组同向才标看多或看空。命中列先列全部多空，再列与当前方向一致的历史命中数 / 总数。
      同向不足 20 段会提示样本少。样本数量不代表未来胜率。</p>
    {all.some(i => i.row.residualVol63Pct != null) && <p>特有波动剔除 SPY 的线性影响，按最近 63 个交易日的日波动率显示。
      它只反映风险，不影响方向。<Link className="text-link" to="/stocks/research/validation?tab=breadth&panel=risk">查看风险复核 →</Link></p>}
    <JudgmentMethod demo={demo} />
  </div>;
}
