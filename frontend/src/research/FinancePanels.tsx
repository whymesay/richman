import { formatPrice } from '../shared/price';
import { readPreference, remember } from '../shared/preferences';
import { useEffect, useId, useState } from 'react';
import { ArrowDownLeft, ArrowLeftRight, ArrowUpRight, ChevronDown, Plus, ReceiptText, RefreshCw, Wallet } from 'lucide-react';
import { Link } from 'react-router';
import { AssetIcon } from '../shared/AssetIcon';
import { FixtureBadge } from '../shared/display';
import { RefreshNotice, usePageRefresh } from '../shared/pageRefresh';
import { StatePanel } from '../shared/states';
import { stockPath } from '../stocks/contract';
import { AmountPrivacy, useHiddenAmounts } from './AmountPrivacy';
import { readCashflowSummary } from './cashflow/api';
import { netCashflow } from './cashflow/contract';
import { readWealth } from './wealth/api';
import { WealthSummary } from './wealth/WealthSummary';
import type { WealthOverview } from './wealth/contract';
import { readFx, readPortfolio } from './api';
import { DashboardQuote, useDashboardQuotes, isDailyMarket } from './DashboardQuote';
import { combinedMovement, valuePosition } from './liveValuation';
import { EstimateGain, validPositionNumber } from './PositionPreview';
import type { MarketMark } from './boards/useWatchMarket';
import type { HoldingQuote } from './liveValuation';
import { useLivePortfolio, useLiveWealth } from './useLiveValuation';
import type { FxCurrency, FxReference, Portfolio, Report } from './contract';
import { TrendLine } from '../shared/TrendLine';
import { formatNumber, labelSymbol, ratio, signed, sourceLabel } from './ui';
import './finance-panels.css';

const currencies: Record<FxCurrency, string> = {
  CNY: '人民币', HKD: '港元', EUR: '欧元', JPY: '日元', GBP: '英镑',
};
const currencyKey = 'richman.fx.quote';
const allocationColors = ['var(--accent)', 'var(--line-blue)', 'var(--chart-up)', '#a38aee', 'var(--muted)'];

function initialQuote(): FxCurrency {
  const quote = readPreference(currencyKey);
  return quote && Object.hasOwn(currencies, quote) ? quote as FxCurrency : 'CNY';
}

function useExchangeRate(enabled = true) {
  const [quote, setQuote] = useState(initialQuote);
  const [data, setData] = useState<FxReference>();
  const [failed, setFailed] = useState(false);
  const [attempt, setAttempt] = useState(0);

  useEffect(() => {
    if (!enabled) return;
    let timer: number | undefined;
    let request: AbortController | undefined;
    async function load() {
      request?.abort();
      window.clearTimeout(timer);
      if (document.hidden) return;
      const controller = new AbortController();
      request = controller;
      setFailed(false);
      try {
        const rate = await readFx(quote, AbortSignal.any([controller.signal, AbortSignal.timeout(12_000)]));
        if (controller.signal.aborted) return;
        const last = rate.points.at(-1);
        if (rate.base !== 'USD' || rate.quote !== quote || rate.status === 'unavailable' ||
            !last || !Number.isFinite(last.rate) || last.rate <= 0) throw new Error('fx_unavailable');
        setData(rate);
        timer = window.setTimeout(load, rate.status === 'fresh' ? 15 * 60_000 : 5 * 60_000);
      } catch {
        if (controller.signal.aborted) return;
        setData(old => old?.quote === quote ? { ...old, status: 'stale' } : undefined);
        setFailed(true);
        timer = window.setTimeout(load, 60_000);
      }
    }
    void load();
    document.addEventListener('visibilitychange', load);
    window.addEventListener('online', load);
    return () => {
      request?.abort();
      window.clearTimeout(timer);
      document.removeEventListener('visibilitychange', load);
      window.removeEventListener('online', load);
    };
  }, [quote, attempt, enabled]);

  function select(next: FxCurrency) {
    remember(currencyKey, next);
    if (quote !== next) {
      setData(undefined);
      setFailed(false);
      setQuote(next);
    }
  }

  return { quote, select, data: enabled && data?.quote === quote ? data : undefined, failed, retry: () => setAttempt(n => n + 1) };
}

type Fx = ReturnType<typeof useExchangeRate>;

function approximate(amount: number, unit: string, sample: boolean, rate?: FxReference) {
  const last = rate?.points.at(-1);
  if (unit !== 'USD' || !last || rate?.status !== 'fresh' || (rate.source === 'demo') !== sample) return null;
  return <span className="finance-equivalent" title={`${sourceLabel[rate.source]} · ${last.day} · 1 USD ≈ ${last.rate} ${rate.quote}`}>
    约 {formatNumber(amount * last.rate)} {rate.quote}
  </span>;
}

function QuoteSelect({ fx }: { fx: Fx }) {
  return <label className="ui-select-trigger money-code money-code-select">
    {fx.quote}<ChevronDown size={14} aria-hidden="true" />
    <select value={fx.quote} aria-label="换算币种" onChange={event => fx.select(event.target.value as FxCurrency)}>
      {Object.entries(currencies).map(([code, title]) =>
        <option key={code} value={code}>{code} · {title}</option>)}
    </select>
  </label>;
}

function validNumber(input: string) {
  const value = Number(input);
  return /^(?:\d+\.?\d*|\.\d+)$/.test(input) && Number.isFinite(value) && value <= 1e12 ? value : null;
}

function FxPanel({ fx }: { fx: Fx }) {
  const hidden = useHiddenAmounts();
  const [amount, setAmount] = useState('1000');
  const [reverse, setReverse] = useState(false);
  const { data, quote, failed } = fx;
  const id = useId();
  const last = data?.points.at(-1);
  const from = reverse ? quote : 'USD';
  const to = reverse ? 'USD' : quote;
  const rate = last && (reverse ? 1 / last.rate : last.rate);
  const value = validNumber(amount);
  const result = rate && value != null ? formatNumber(value * rate) : '—';
  const code = <span className="money-code">USD</span>;
  const plot = data?.points.map(point => ({ sessionDate: point.day, close: reverse ? 1 / point.rate : point.rate }));
  const digits = rate && rate < .1 ? 6 : 4;
  return <section className="research-panel finance-panel fx-panel" aria-labelledby={id}>
    <header className="research-panel-heading">
      <h2 id={id}>汇率换算</h2>
      <span className="finance-meta">
        {data?.source === 'demo' && <FixtureBadge />}
        {data?.status === 'stale' && <span className="finance-warning">历史参考</span>}
        {data && data.source !== 'demo' && <span>{sourceLabel[data.source]}</span>}
        {last && <time dateTime={last.day}>{last.day}</time>}
      </span>
    </header>
    <div className="fx-reference">
      <div>
        <span>{currencies[quote]}参考汇率</span>
        {(!failed || rate) && <strong>{rate ? `1 ${from} ≈ ${rate.toFixed(digits)} ${to}` : '正在读取汇率…'}</strong>}
        {failed && <div role="status" className="fx-failure">{rate ? '汇率刷新失败，沿用上次参考值' : '汇率暂不可用'}
          <button type="button" className="text-link" onClick={fx.retry}><RefreshCw size={13} aria-hidden="true" />重试</button>
        </div>}
      </div>
      {plot && plot.length > 1 && <div className="fx-spark" title={`${plot[0].sessionDate} 至 ${last?.day} · 参考汇率`}>
        <TrendLine bars={plot} />
      </div>}
    </div>
    {hidden ? <p className="finance-meta">换算金额已隐藏。<AmountPrivacy scope="换算" /></p> : <>
      <div className="fx-fields">
        <div className="money-field">
          {reverse ? <QuoteSelect fx={fx} /> : code}
          <input type="text" inputMode="decimal" autoComplete="off" maxLength={26} aria-label={`换算金额（${from}）`}
            placeholder="0.00" value={amount} aria-invalid={amount !== '' && value == null}
            onChange={event => setAmount(event.target.value.trim())} />
        </div>
        <button type="button" className="icon-control fx-switch" onClick={() => setReverse(!reverse)}
          aria-label="交换换算方向" title="交换换算方向"><ArrowLeftRight size={17} aria-hidden="true" /></button>
        <div className="money-field">
          {reverse ? code : <QuoteSelect fx={fx} />}
          <output aria-label={`换算结果（${to}）`} title={result}>{result}</output>
        </div>
      </div>
      {amount !== '' && value == null
        ? <p className="finance-warning" role="alert">请输入 0 到 1 万亿之间的数字。</p>
        : <p className="finance-meta">仅供估算，金额在浏览器内计算。</p>}
    </>}
  </section>;
}

export function CurrencyPanel() {
  const fx = useExchangeRate();
  return <FxPanel fx={fx} />;
}

function PositionEstimate({ marks, rate }: { marks: MarketMark[]; rate?: FxReference }) {
  const hidden = useHiddenAmounts();
  const [choice, setChoice] = useState('');
  const [units, setUnits] = useState('1');
  const [cost, setCost] = useState<{ id: string; input: string }>();
  const id = useId();
  const quotes = useDashboardQuotes();
  const options = marks.filter(isDailyMarket);
  const mark = options.find(item => item.id === choice) ?? options[0];
  const quantity = validNumber(units);
  const valid = validPositionNumber(quantity);
  if (hidden) return <section className="research-panel finance-panel">
    <header className="research-panel-heading"><div className="heading-line">
      <h2>持仓试算</h2><AmountPrivacy scope="试算" />
    </div></header>
    <p className="research-muted">显示金额后可试算持仓。</p>
  </section>;
  if (!mark) return <section className="research-panel finance-panel">
    <StatePanel title="开始记录持仓" layout="compact" description="录入标的和数量，用可用的归档行情估算持仓市值。"
      actions={<Link className="secondary-button" to="/portfolio#position-editor">录入持仓</Link>} />
  </section>;
  const sample = mark.source === 'demo';
  const status = mark.currentStatus ?? mark.status;
  const reading = quotes.get(mark.id);
  const price = reading?.price ?? mark.value;
  const input = cost?.id === mark.id ? cost.input : '';
  const entryPrice = validNumber(input);
  const invalidCost = input !== '' && !validPositionNumber(entryPrice);
  const value = valid && price != null && price > 0 ? valuePosition(quantity, entryPrice, price) : null;
  const amount = value?.marketValue ?? null;
  return <section className="research-panel finance-panel position-estimate" aria-labelledby={id}>
    <header className="research-panel-heading">
      <div className="heading-line"><h2 id={id}>持仓试算</h2><AmountPrivacy scope="试算" /></div>
      <Link to="/portfolio" className="text-link">个人持仓<ArrowUpRight size={14} aria-hidden="true" /></Link>
    </header>
    <div className="estimate-inner">
      <div className="estimate-fields">
        <label className="ui-select-trigger estimate-instrument">
          <AssetIcon symbol={mark.name} size={25} />
          <strong>{mark.name}</strong><ChevronDown size={15} aria-hidden="true" />
          <select aria-label="试算标的" value={mark.id} onChange={event => setChoice(event.target.value)}>
            {options.map(item => <option key={item.id} value={item.id}>{item.name} · {formatPrice(quotes.get(item.id)?.price ?? item.value)} {item.unit}</option>)}
          </select>
        </label>
        <label className="estimate-quantity">
          <input type="text" inputMode="decimal" maxLength={26} autoComplete="off" aria-label="试算数量" value={units}
            placeholder="数量" aria-invalid={units !== '' && !valid} onChange={event => setUnits(event.target.value.trim())} />
          <span>{mark.category === 'crypto' ? mark.name.split('/')[0] : '股'}</span>
        </label>
        <label className="estimate-quantity">
          <input type="text" inputMode="decimal" maxLength={26} autoComplete="off" aria-label="试算单位成本" value={input}
            placeholder="单位成本（选填）" aria-invalid={invalidCost}
            onChange={event => setCost({ id: mark.id, input: event.target.value.trim() })} />
          <span>{mark.unit}</span>
        </label>
      </div>
      <div className="estimate-result">
        <span className="finance-meta">估算市值 {sample && <FixtureBadge />}</span>
        <output aria-label="试算市值" className="finance-number">
          {formatPrice(amount)} <small>{mark.unit}</small>
        </output>
        {amount != null && approximate(amount, mark.unit, sample, rate)}
        {value && !invalidCost && <EstimateGain value={value} currency={mark.unit} />}
        {invalidCost && <span className="finance-warning" role="alert">请输入有效的正数成本。</span>}
        {units !== '' && !valid && <span className="finance-warning" role="alert">请输入有效的正数数量。</span>}
      </div>
    </div>
    <div className="estimate-footer">
      <p className="finance-meta">
        {reading ? <DashboardQuote reading={reading} /> : mark.date ? `${mark.date} 收盘` : '暂无价格'}
        <span>{formatPrice(price)} {mark.unit}</span>
        {!reading && status !== 'fresh' && !sample && <span className="finance-warning">{sourceLabel[status]}</span>}
      </p>
      {valid && !invalidCost ? <Link className="secondary-button" to="/portfolio#position-editor"
        state={{ positionDraft: { instrumentId: mark.id, quantity, entryPrice } }}><Plus size={14} aria-hidden="true" />带入录入页</Link>
        : <Link className="secondary-button" to="/portfolio#position-editor">录入持仓</Link>}
    </div>
  </section>;
}


export function valuationGroups(analysis: Portfolio['analysis']) {
  return [
    ...Object.entries(analysis.byCurrency).map(([currency, summary]) => ({ currency, summary, sample: false })),
    ...Object.entries(analysis.demoByCurrency).map(([currency, summary]) => ({ currency, summary, sample: true })),
  ].map(group => {
    const ranked = analysis.positions.flatMap(({ instrumentId, currency, status, marketValue, unrealizedPnl }) =>
      currency === group.currency && marketValue !== null && (status === 'demo') === group.sample
        ? [{ instrumentId, weight: group.summary.marketValue > 0 ? marketValue / group.summary.marketValue : 0, unrealizedPnl }]
        : []);
    ranked.sort((a, b) => b.weight - a.weight || a.instrumentId.localeCompare(b.instrumentId));
    return { ...group, ranked, id: `${group.sample ? 'demo' : 'live'}-${group.currency}` };
  });
}

type Valuation = ReturnType<typeof valuationGroups>[number];

function Allocation({ group, hidden }: { group: Valuation; hidden: boolean }) {
  const { ranked } = group;
  const count = ranked.length <= allocationColors.length ? ranked.length : allocationColors.length - 1;
  const segments = ranked.slice(0, count).map(({ instrumentId, weight }) => ({
    label: labelSymbol(instrumentId).replace(/-(USD|USDT)$/, '/$1'), weight, path: stockPath(instrumentId),
  }));
  if (ranked.length > count) segments.push({
    label: '其他', weight: ranked.slice(count).reduce((sum, item) => sum + item.weight, 0), path: '',
  });
  let start = 0;
  const stops = segments.map(({ weight }, i) => {
    const end = start + weight * 100;
    const stop = `${allocationColors[i]} ${start}% ${end}%`;
    start = end;
    return stop;
  });
  return <div className="allocation" role="group" aria-label="已估值持仓占比">
    <div className="allocation-ring" aria-hidden="true" style={{ background: hidden ? 'var(--control-border)' : `conic-gradient(${stops.join(', ')})` }}>
      <div><strong>{ranked.length}</strong>项持仓</div>
    </div>
    <ul>{segments.map(({ label, weight, path }, i) => <li key={path || label}>
      <i style={{ background: allocationColors[i] }} />
      {path ? <Link to={path}>{label}</Link> : <span>{label}</span>}<span>{hidden ? '••••' : ratio(weight)}</span>
    </li>)}</ul>
  </div>;
}

function PortfolioGlance({ portfolio, rate, home, applied }: {
  portfolio: Portfolio; rate?: FxReference; home: boolean; applied: ReadonlyMap<string, HoldingQuote>;
}) {
  const id = useId();
  const [selection, setSelection] = useState('');
  const hidden = useHiddenAmounts();
  const { analysis } = portfolio;
  const groups = valuationGroups(analysis);
  const group = groups.find(item => item.id === selection) ?? groups[0];
  const manage = home
    ? <Link className="text-link" to="/portfolio">管理持仓<ArrowUpRight size={14} aria-hidden="true" /></Link>
    : <Link className="text-link" to="/wealth">查看净资产<ArrowUpRight size={14} aria-hidden="true" /></Link>;
  if (!group) return <section className="research-panel finance-panel">
    {(home || !hidden) && <AmountPrivacy scope={home ? '概览' : '持仓'} />}
    <StatePanel title={`${analysis.missingPositionCount} 项持仓等待估值`} layout="compact"
      description="缺少可用行情，下一轮研究将采集已登记的标的。" actions={<>{manage}{!home && <Link className="secondary-button" to="/">更新研究行情</Link>}</>} />
  </section>;
  const { currency, sample, summary, ranked } = group;
  const covered = ranked.filter(item => item.unrealizedPnl !== null);
  const pnl = covered.length === ranked.length ? covered.reduce((total, item) => total + item.unrealizedPnl!, 0) : null;
  const cost = pnl != null ? summary.marketValue - pnl : null;
  const move = !hidden && !sample && !analysis.missingPositionCount && combinedMovement(ranked, applied);
  const quoted = ranked.filter(row => applied.has(row.instrumentId)).length;
  const first = summary.oldestPriceAt.slice(0, 10);
  const last = summary.latestPriceAt.slice(0, 10);

  return <section className="research-panel finance-panel portfolio-glance" aria-labelledby={id}>
    <header className="research-panel-heading">
      <div className="heading-line">
        <h2 id={id}>{home ? '我的持仓' : '持仓概览'}</h2>
        {(home || !hidden) && <AmountPrivacy scope={home ? '概览' : '持仓'} />}
        {sample && <FixtureBadge />}
      </div>
      <div className="finance-meta">
        {groups.length > 1 && <select className="field-control" aria-label="估值分组" value={group.id}
          onChange={event => setSelection(event.target.value)}>
          {groups.map(item => <option key={item.id} value={item.id}>{item.currency} · {item.sample ? '样例' : '实际'}</option>)}
        </select>}
        {manage}
      </div>
    </header>
    <div className="glance-content">
      <div className="glance-values">
        <span className="finance-meta">已估值市值 · {currency}</span>
        <strong className="finance-number">{hidden ? '••••••' : formatNumber(summary.marketValue)}</strong>
        {!hidden && approximate(summary.marketValue, currency, sample, rate)}
        <div className="glance-performance">
          <span>浮动损益</span>
          {hidden ? '••••••' : pnl == null ? <span>缺 {ranked.length - covered.length} 项成本</span> :
            <span className="research-delta" data-direction={pnl ? pnl > 0 ? 'up' : 'down' : undefined}>
              {pnl > 0 && '+'}{formatNumber(pnl)}{cost && cost > 0 ? `（${signed(pnl / cost * 100)}）` : null}
            </span>}
        </div>
        {move && <div className="glance-move" title={`按当前数量与 ${move.from.slice(0, 16).replace('T', ' ')} UTC 收盘价比较，不计期间交易和费用`}>
          <span>{ranked.every(row => applied.get(row.instrumentId)?.session === 'afterhours') ? '盘后变动' : '较前收变动'}</span>
          <span className="research-delta" data-direction={move.change ? move.change > 0 ? 'up' : 'down' : undefined}>
            {move.change > 0 && '+'}{formatNumber(move.change)}（{signed(move.change / move.base * 100)}）
          </span>
        </div>}
      </div>
      <Allocation group={group} hidden={hidden} />
    </div>
    <footer className="finance-meta">
      {quoted ? <span>{quoted}/{ranked.length} 项按最新报价估值 · {summary.latestPriceAt.slice(11, 19)} UTC</span>
        : <span>报价日期 {first}{last !== first && ` 至 ${last}`} UTC</span>}
      {summary.stalePositionCount > 0 && <span className="finance-warning">含 {summary.stalePositionCount} 项过期行情</span>}
      {analysis.missingPositionCount > 0 && <span className="finance-warning">{analysis.missingPositionCount} 项待估值</span>}
    </footer>
  </section>;
}

function HomePortfolio({ ledger, rate }: { ledger: Portfolio; rate?: FxReference }) {
  const { portfolio, applied } = useLivePortfolio(ledger);
  return <PortfolioGlance portfolio={portfolio} applied={applied} rate={rate} home />;
}

function HomeWealth({ archive }: { archive: WealthOverview }) {
  const data = useLiveWealth(archive);
  return <WealthSummary data={data} closing={archive.current} home />;
}

export function FinancePanels({ portfolio, applied }: { portfolio: Portfolio; applied: ReadonlyMap<string, HoldingQuote> }) {
  const fx = useExchangeRate();
  return <div className="finance-panels">
    <PortfolioGlance portfolio={portfolio} applied={applied} rate={fx.data} home={false} />
    <FxPanel fx={fx} />
  </div>;
}

function useHomeData<T>(read: (signal: AbortSignal) => Promise<T>, reportId: string, enabled = true) {
  const refresh = usePageRefresh<T | undefined>(undefined, (_, signal) => read(signal), enabled ? 60_000 : 0, reportId);
  return { ...refresh, data: refresh.data ?? (refresh.failed ? null : undefined) };
}

export function CashflowGlance({ reportId = '' }: { reportId?: string }) {
  const hidden = useHiddenAmounts();
  const refresh = useHomeData(readCashflowSummary, reportId, !hidden);
  const { data, retry } = refresh;
  const link = data ? `/cashflow?month=${data.month}&currency=${data.currency}` : '/cashflow';
  const percent = data?.budget ? data.expenses / data.budget : null;
  return <section className="research-panel finance-panel home-cashflow" aria-label="本月收支">
    <header className="research-panel-heading">
      <div className="heading-line">
        <ReceiptText size={17} aria-hidden="true" />
        <h2>本月收支{data && ` · ${data.currency}`}</h2>
        <AmountPrivacy scope="收支" />
        {data?.demo && <FixtureBadge />}
      </div>
      <Link className="text-link" to={link}>查看账本<ArrowUpRight size={14} aria-hidden="true" /></Link>
    </header>
    {!hidden && data && <RefreshNotice subject="收支汇总" refresh={refresh} />}
    {hidden ? <p className="research-muted">收支和预算已隐藏。</p>
      : data === undefined ? <p className="research-muted" role="status">正在汇总收支…</p>
      : data === null ? <StatePanel title="暂时无法读取收支" layout="compact" actions={
        <button className="secondary-button" type="button" onClick={retry}>重试</button>
      } />
      : !data.count && !data.budget ? <div className="finance-start">
        <h3>本月还没有收支</h3>
        <p>设置支出预算，或从表格导入已有的账单。</p>
        <Link className="secondary-button" to={link}>打开月度收支<ArrowUpRight size={14} aria-hidden="true" /></Link>
      </div>
      : <>
        <div className="home-cashflow-main" data-over={percent !== null && percent > 1}>
          <div>
            <span className="finance-meta">当月结余</span>
            <strong>{data.count ? formatNumber(netCashflow(data)) : '—'}</strong>
            {data.budget ? <span className="home-remaining">
              {data.expenses > data.budget ? '超出预算' : '剩余预算'} {formatNumber(Math.abs(data.budget - data.expenses))}
            </span> : <Link className="text-link" to={link}>设置支出预算</Link>}
          </div>
          {percent !== null && <div className="home-budget" title={`预算已用 ${ratio(percent)}`}
            style={{ background: `conic-gradient(var(--budget) ${Math.min(100, percent * 100)}%, var(--surface-soft) 0)` }}>
            <div><strong>{percent > 9.99 ? '>999%' : ratio(percent)}</strong>预算已用</div>
          </div>}
        </div>
        <dl className="home-flow-totals">
          <div><dt><ArrowDownLeft size={15} aria-hidden="true" />收入</dt><dd>{formatNumber(data.income)}</dd></div>
          <div><dt><ArrowUpRight size={15} aria-hidden="true" />支出</dt><dd>{formatNumber(data.expenses)}</dd></div>
        </dl>
      </>}
  </section>;
}

export function HomeFinance({ report, marks = report?.marks ?? [], wealth = false, cashflow = false, ledgerVersion = 0 }: {
  report?: Report; marks?: MarketMark[]; wealth?: boolean; cashflow?: boolean; ledgerVersion?: number;
}) {
  const fx = useExchangeRate(!cashflow);
  const refresh = useHomeData<Portfolio | WealthOverview>(wealth ? readWealth : readPortfolio, report?.id ?? '');
  const { data, retry } = refresh;
  const label = wealth ? '净资产' : '持仓';

  function summary() {
    if (data === undefined) return <div className="research-panel finance-panel">
      <p role="status" className="research-muted">正在读取{label}…</p>
    </div>;
    if (data === null) return <div className="research-panel finance-panel">
      <StatePanel title={`暂时无法读取${label}`} layout="compact" actions={<button className="secondary-button" type="button"
        onClick={retry}>重试</button>} />
    </div>;
    if ('current' in data) {
      if (data.current.items.length) return <HomeWealth archive={data} />;
      return <section className="research-panel finance-panel home-wealth-start">
        <header className="research-panel-heading">
          <div className="heading-line"><Wallet size={17} aria-hidden="true" /><h2>净资产 · {data.current.currency}</h2></div>
          <Link className="text-link" to="/wealth">资产明细<ArrowUpRight size={14} aria-hidden="true" /></Link>
        </header>
        <div className="finance-start">
          <h3>从一个账户开始</h3>
          <p>添加现金、存款或负债，持仓将按可用报价自动计入。</p>
          <div><Link className="secondary-button" to="/wealth"><Plus size={15} aria-hidden="true" />添加第一笔余额</Link>
            <Link className="text-link" to="/portfolio#position-import">导入持仓<ArrowUpRight size={14} aria-hidden="true" /></Link>
          </div>
        </div>
      </section>;
    }
    if (data.positions.length) return <HomePortfolio ledger={data} rate={fx.data} />;
    if (marks.length) return <PositionEstimate marks={marks} rate={fx.data} />;
    return <section className="research-panel finance-panel">
      <StatePanel title="记录第一项持仓" description="录入持有数量和成本，或从 CSV 导入。行情更新后会计算持仓市值。"
        layout="compact" actions={<Link className="secondary-button" to="/portfolio">录入持仓<ArrowUpRight size={14} aria-hidden="true" /></Link>} />
    </section>;
  }

  return <>
    {data && <RefreshNotice subject={label + '账本'} refresh={refresh} />}
    <div className="finance-panels">
      {summary()}
      {cashflow ? <CashflowGlance reportId={`${report?.id ?? ''}-${ledgerVersion}`} /> : <FxPanel fx={fx} />}
    </div>
  </>;
}
