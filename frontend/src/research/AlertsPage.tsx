import { MarketPush } from './alerts/MarketPush';
import { useState } from 'react';
import type { FormEvent } from 'react';
import { Link, useLoaderData, useSearchParams } from 'react-router';
import { FixtureBadge, UtcTime } from '../shared/display';
import { PageHeading } from '../shared/page-heading';
import { StatePanel } from '../shared/states';
import { Notice } from '../shared/surfaces';
import { RefreshNotice, usePageRefresh } from '../shared/pageRefresh';
import { quoteSources } from '../stocks/latestQuote';
import { stockPath } from '../stocks/contract';
import { DashboardQuotes } from './DashboardQuote';
import { useSeenAlert } from './alerts/AlertActivity';
import { PriceReference } from './alerts/PriceReference';
import { useQuoteMode } from './useQuoteMode';
import type { Instrument } from '../stocks/contract';
import { refreshEarnings } from './api';
import { marketDetailPath } from '../prediction-markets/contract';
import { checkMarkets, checkQuotes, createAlert, deleteAlert, readAlerts, runAlertCheck, setAlertEnabled } from './alerts/api';
import type { loadAlerts } from './alerts/api';
import type { AlertDraft, AlertHit, AlertKind, AlertRule, AlertStatus } from './alerts/contract';
import { MarketFields } from './alerts/MarketFields';
import { EvidenceLinks, Feedback, InstrumentOptions, Panel, sourceLabel, useResearchAction } from './ui';
import './alerts/alerts.css';

const kinds: Record<AlertKind, string> = {
  price: '收盘价', quote: '最新价', volume: '成交量', earnings: '财报', macro: '宏观数据', probability: '预测市场', probability_move: '价格异动', large_trade: '大额交易', wallet_consensus: '聪明钱共识',
};
const statuses: Record<AlertStatus, string> = {
  closed: '美股休市', pending: '等待首次检查', waiting: '未满足条件', matched: '已满足条件', unavailable: '暂无有效数据', stale: '数据已过期',
};
const guidance: Record<AlertKind, string> = {
  quote: '每轮间隔 60 秒，按采样时的有效报价检查。美股仅限常规交易时段，加密资产全天。两次检查之间的短暂穿越可能不会触发。',
  price: '按最新完整日线的收盘价检查。美股按交易日，加密货币按 UTC 自然日。',
  volume: '用最新完整日线的成交量除以前 20 期平均成交量。缺少连续数据时跳过。',
  earnings: '按美东日期核对已确认的财报日。填 0 表示当天提醒，每个日期只提醒一次。',
  macro: '按最新归档观测值检查。数据源不可用或仅有过期缓存时跳过。',
  wallet_consensus: '追踪多个钱包，并为同一合约结果的集中买入设置共识提醒。',
  large_trade: '在市场监控设置大额交易提醒。每笔符合条件的新成交单独提醒。',
  probability_move: '请在开放的 Polymarket 市场详情页设置价格异动提醒。',
  probability: '仅检查未到期合约的有效盘口中点。输入 60 表示 60% 的隐含概率。',
};

function Source({ source }: { source: string | null }) {
  if (!source) return null;
  return source === 'demo' ? <FixtureBadge /> : <span>{sourceLabel[source] ?? quoteSources[source] ?? source}</span>;
}

function AlertForm({ instruments, initial, series, busy, live, quotes, onCreate }: {
  instruments: Instrument[]; initial: string | null; series: Record<string, string>; busy: boolean;
  live: boolean; quotes: boolean;
  onCreate: (draft: AlertDraft, reset: () => void) => void;
}) {
  const [kind, setKind] = useState<AlertKind>('price');
  const [instrument, setInstrument] = useState(initial ?? '');
  const [seriesId, setSeriesId] = useState(Object.keys(series)[0] ?? '');
  const options = kind === 'earnings' ? instruments.filter((item) => item.assetClass !== 'crypto') : instruments;
  const selected = options.find((item) => item.id === instrument);
  const priceRule = kind === 'quote' || kind === 'price';
  const usesInstrument = priceRule || kind === 'volume' || kind === 'earnings';
  const macroUnit = seriesId === 'T10Y2Y' ? '个百分点' : ['DTWEXBGS', 'CPIAUCSL'].includes(seriesId) ? '指数点' : '%';
  const unit = kind === 'volume' ? '倍' : kind === 'macro' ? macroUnit : kind === 'probability' ? '%' :
    selected?.quote ?? selected?.currency ?? '计价货币';

  function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (kind === 'probability_move' || kind === 'large_trade' || kind === 'wallet_consensus' || (kind === 'quote' && !quotes)) return;
    const form = event.currentTarget;
    const fields = new FormData(form);
    const value = (name: string) => String(fields.get(name) ?? '').trim();
    const threshold = Number(value('threshold'));
    const subject = selected && usesInstrument ? selected.symbol : kind === 'macro' ? series[seriesId] : value('outcome');
    const draft: AlertDraft = {
      kind, name: value('name') || `${subject} · ${kinds[kind]}提醒`,
      instrumentId: usesInstrument ? value('instrument') : null,
      seriesId: kind === 'macro' ? seriesId : null,
      conditionId: kind === 'probability' ? value('market') : null,
      outcome: kind === 'probability' ? value('outcome') : null,
      comparison: kind === 'earnings' ? null : value('comparison') === 'lte' ? 'lte' : 'gte',
      threshold: kind === 'earnings' ? null : kind === 'probability' ? threshold / 100 : threshold,
      daysBefore: kind === 'earnings' ? Number(value('days')) : null,
    };
    onCreate(draft, () => form.reset());
  }

  return <form className="research-form" aria-label="创建提醒" onSubmit={submit}>
    <label className="research-field"><span>提醒类型</span>
      <select value={kind} onChange={(event) => setKind(event.currentTarget.value as AlertKind)}>
        {Object.entries(kinds).map(([id, title]) => id === 'quote' && !quotes
          ? (live || kind === 'quote') && <option key={id} value={id} disabled>最新价（未开启）</option>
          : <option key={id} value={id}>{title}</option>)}
      </select>
    </label>
    {kind === 'probability_move' || kind === 'large_trade' || kind === 'wallet_consensus' ? <>
      <p className="research-muted">{guidance[kind]}</p>
      {kind === 'wallet_consensus' ? <Link className="text-link" to="/prediction-markets/activity?tab=consensus">设置共识提醒</Link>
        : kind === 'large_trade' ? <Link className="text-link" to="/prediction-markets/activity?tab=trades">设置大额交易提醒</Link>
        : <Link className="text-link" to="/prediction-markets">选择预测市场</Link>}
    </> : <>
      {priceRule && !quotes && live && <Link className="text-link" to="/settings?section=features">
        在系统设置开启最新价提醒
      </Link>}
      {usesInstrument && <label className="research-field"><span>提醒标的</span>
        <select name="instrument" required value={selected?.id ?? ''} onChange={(event) => setInstrument(event.currentTarget.value)}>
          <option value="">选择标的</option><InstrumentOptions items={options} />
        </select>
      </label>}
      {kind === 'macro' && <label className="research-field"><span>宏观指标</span>
        <select required value={seriesId} onChange={(event) => setSeriesId(event.currentTarget.value)}>
          {Object.entries(series).map(([id, title]) => <option key={id} value={id}>{title}</option>)}
        </select>
      </label>}
      {kind === 'probability' && <MarketFields />}
      {kind === 'earnings' ? <label className="research-field"><span>提前天数（0–30）</span>
        <input name="days" type="number" required min="0" max="30" step="1" defaultValue="7" />
      </label> : <div className="research-fields" key={kind}>
        <label className="research-field"><span>触发条件</span>
          <select name="comparison"><option value="gte">大于等于 ≥</option><option value="lte">小于等于 ≤</option></select>
        </label>
        <label className="research-field"><span>阈值（{unit}）</span>
          <input key={priceRule ? `${kind}:${selected?.id}` : kind} name="threshold" type="number" required step="any" inputMode="decimal"
            min={kind === 'macro' ? undefined : kind === 'probability' ? 0 : '0.000000000001'}
            max={kind === 'probability' ? 100 : undefined} placeholder={kind === 'volume' ? '如 1.5' : '输入数值'} />
        </label>
      </div>}
      {priceRule && selected && <PriceReference instrument={selected} />}
      <p className="research-muted">{guidance[kind]}</p>
      <label className="research-field"><span>提醒名称（选填）</span>
        <input name="name" type="text" maxLength={240} placeholder="留空自动命名" />
      </label>
      <button type="submit" className="research-primary" disabled={busy || (kind === 'quote' && !quotes)}>创建提醒</button>
    </>}
  </form>;
}

function Rule({ rule, instrument, busy, blocked, apply }: {
  instrument?: Instrument;
  rule: AlertRule; busy: boolean; blocked: boolean; apply: (operation: () => Promise<unknown>, success: string) => void;
}) {
  const [confirming, setConfirming] = useState(false);
  return <li className="research-list-item alert-rule">
    <div className="research-row-title">
      <h3>{rule.name}</h3>
      <span className="research-tag" data-state={rule.lastStatus}>{rule.kind === 'probability_move' && rule.lastStatus === 'closed' ? '合约已结束' :
        !rule.enabled ? '已暂停' : blocked ? '系统已关闭' : statuses[rule.lastStatus]}</span>
    </div>
    <p>{rule.conditionLabel}</p>
    {rule.enabled && !blocked && (rule.kind === 'price' || rule.kind === 'quote') && instrument && <PriceReference instrument={instrument} rule={rule} />}
    {rule.lastCheckedAt && <p className="research-meta">
      <Source source={rule.lastSource} />
      {rule.lastObservation && <span>{rule.lastObservation}</span>}
      <span>上次检查 <UtcTime value={rule.lastCheckedAt} /></span>
    </p>}
    {confirming ? <div className="research-actions research-row-actions">
      <span>删除这条规则？历史记录会保留。</span>
      <button className="button-quiet" type="button" disabled={busy} onClick={() => setConfirming(false)}>取消</button>
      <button className="secondary-button alert-delete" type="button" disabled={busy}
        onClick={() => apply(() => deleteAlert(rule.id), '提醒已删除，历史记录已保留。')}>确认删除</button>
    </div> : <div className="research-actions research-row-actions">
      {rule.conditionId && <Link className="text-link" to={marketDetailPath(rule.conditionId)}>查看市场</Link>}
      {rule.instrumentId && <Link className="text-link" to={stockPath(rule.instrumentId)}>查看行情</Link>}
      {rule.kind === 'probability_move' && rule.lastStatus === 'closed' ? null : blocked && !rule.enabled ? <Link className="text-link" to="/settings?section=features">前往功能开关</Link>
        : <button className="secondary-button" type="button" disabled={busy}
        onClick={() => apply(() => setAlertEnabled(rule.id, !rule.enabled), rule.enabled ? '已暂停提醒。' : '已启用提醒。')}>
        {rule.enabled ? '暂停' : '启用'}
      </button>}
      <button className="button-quiet" type="button" disabled={busy} onClick={() => setConfirming(true)}>删除</button>
    </div>}
  </li>;
}

function Hit({ hit, latest }: { hit: AlertHit; latest: boolean }) {
  return <li className="research-list-item" id={latest ? 'latest-alert-hit' : undefined}>
    <div className="research-row-title"><h3>{hit.name}</h3><UtcTime value={hit.triggeredAt} /></div>
    <p>{hit.conditionLabel}</p>
    <div className="research-meta">
      <Source source={hit.source} /><strong>{hit.observation}</strong>
      {hit.conditionId && <Link className="text-link" to={marketDetailPath(hit.conditionId)}>查看市场</Link>}
      {hit.kind === 'quote' && hit.instrumentId && <Link className="text-link" to={stockPath(hit.instrumentId)}>查看行情</Link>}
      {hit.reportId && <Link className="text-link" to={`/history/${encodeURIComponent(hit.reportId)}`}>查看报告</Link>}
      {hit.evidenceId && hit.reportId && <EvidenceLinks ids={[hit.evidenceId]} reportId={hit.reportId} />}
      {hit.earningsDate && hit.instrumentId && <Link className="text-link" to={`/earnings?${new URLSearchParams({
        instrument: hit.instrumentId, start: hit.earningsDate, end: hit.earningsDate,
      })}`}>查看财报日历</Link>}
    </div>
  </li>;
}

export function AlertsPage() {
  const { data: [loaded, instruments], mode: initialMode } = useLoaderData<typeof loadAlerts>();
  const mode = useQuoteMode(initialMode);
  const [query] = useSearchParams();
  const initial = query.get('instrument');
  const action = useResearchAction();
  const cursor = query.get('cursor');
  const refresh = usePageRefresh(loaded, (_, signal) => readAlerts({ signal, cache: 'no-store' }, cursor),
    () => action.busy ? 0 : cursor ? null : 60_000);
  const center = refresh.data;
  useSeenAlert(!cursor ? center.history[0]?.id : undefined);
  const byId = new Map(instruments.map(item => [item.id, item]));
  const quotes = center.quoteAlertsEnabled;
  const active = center.rules.filter(item => item.enabled && (item.kind !== 'quote' || quotes));
  const hasQuotes = active.some(rule => rule.kind === 'quote');
  const hasMarkets = active.some(rule => rule.kind === 'probability_move' || rule.kind === 'large_trade' || rule.kind === 'wallet_consensus');
  const hasReports = active.some(rule => rule.kind !== 'quote' && rule.kind !== 'probability_move' && rule.kind !== 'large_trade' && rule.kind !== 'wallet_consensus');
  function checkLatest(markets: boolean) {
    void action.execute(async () => {
      const result = await (markets ? checkMarkets() : checkQuotes());
      await action.refresh();
      return [`已核对 ${result.checked} 条，新增提醒 ${result.triggered} 条`,
        result.unchanged && `${result.unchanged} 条暂无新${markets ? '报价' : '成交'}`, result.closed && `${result.closed} 条${markets ? '合约已结束' : '休市'}`,
        result.unavailable && `${result.unavailable} 条缺少有效报价`].filter(Boolean).join(' · ');
    });
  }
  const hasEarnings = active.some((rule) => rule.kind === 'earnings');
  function apply(operation: () => Promise<unknown>, success: string) {
    void action.execute(async () => {
      await operation();
      await action.refresh();
    }, success);
  }
  function page(cursor: string | null) {
    const next = new URLSearchParams(query);
    if (cursor) next.set('cursor', cursor);
    else next.delete('cursor');
    return `/alerts?${next}#alerts-history`;
  }
  return <>
    <PageHeading title="提醒中心" description="提醒保存在本机。大额交易逐笔提醒，价格类提醒需先退出触发区间才会再次提醒。">
      <Link className="research-ghost-link" to="/workspace/radar">主动预警</Link>
      <button type="button" className="button-quiet" disabled={refresh.retrying || refresh.paused} onClick={refresh.retry}>
        {refresh.retrying ? '正在刷新…' : '刷新记录'}
      </button>
      {hasEarnings && <button type="button" className="secondary-button" disabled={action.busy}
        onClick={() => apply(refreshEarnings, '已核对财报日历。')}>刷新财报日历</button>}
      {hasMarkets && <button type="button" className="secondary-button" disabled={action.busy} onClick={() => checkLatest(true)}>
        核对市场异动
      </button>}
      {hasQuotes && <button type="button" className="secondary-button" disabled={action.busy} onClick={() => checkLatest(false)}>
        核对最新价
      </button>}
      {hasReports && <button type="button" className="secondary-button" disabled={action.busy}
        onClick={() => apply(runAlertCheck, '已生成研究报告并检查报告类提醒。')}>生成报告并检查</button>}
    </PageHeading>
    <div className="research-stack alerts-page">
      <MarketPush />
      {hasReports && <Notice>{center.automatic ? '定时报告已开启，生成报告时会检查收盘价等报告类提醒。'
        : '定时报告未开启，点击“生成报告并检查”可手动运行报告类提醒。'}
        {hasEarnings && '刷新财报日历时也会检查财报提醒。'}</Notice>}
      {hasMarkets && <Notice>Polymarket 后台每轮间隔 60 秒采样，按窗口内最早的有效盘口中点计算涨跌。合约结束后自动暂停。</Notice>}
      {hasQuotes && <Notice>最新价由后台每轮间隔 60 秒检查，关闭网页后仍运行。手动核对不会生成报告。</Notice>}
      {!quotes && center.rules.some(rule => rule.enabled && rule.kind === 'quote') && <Notice>
        最新价提醒已停用，原规则已保留。<Link className="text-link" to="/settings?section=features">前往功能开关</Link>
      </Notice>}
      <Feedback message={action.message} problem={action.problem} />
      <RefreshNotice subject="提醒记录" refresh={refresh} />
      {mode.notice}
      <DashboardQuotes enabled={mode.live}>
      <div className="research-grid alerts-layout">
        <Panel title="新建提醒">
          <AlertForm key={initial} quotes={quotes} live={mode.live} instruments={instruments} initial={initial} busy={action.busy} series={center.macroSeries}
            onCreate={(draft, reset) => apply(async () => { await createAlert(draft); reset(); }, '提醒已创建，下次检查时生效。')} />
        </Panel>
        <div className="research-stack">
          <Panel title="提醒规则" action={<span className="research-muted">已启用 {active.length} / {center.rules.length}</span>}>
            {center.rules.length ? <ul className="research-list" aria-label="提醒规则">
              {center.rules.map((rule) => <Rule key={rule.id} rule={rule} instrument={byId.get(rule.instrumentId ?? '')}
                blocked={rule.kind === 'quote' && !quotes} busy={action.busy} apply={apply} />)}
            </ul> : <StatePanel layout="compact" title="还没有提醒规则" description="选择标的和条件，创建第一条提醒。" />}
          </Panel>
          <Panel title="触发历史" headingId="alerts-history" action={<div className="research-actions">
            {query.has('cursor') && <Link className="text-link" to={page(null)}>回到最新</Link>}
            {center.nextCursor && <Link className="text-link" to={page(center.nextCursor)}>更早记录</Link>}
          </div>}>
            {center.history.length ? <ul className="research-list" aria-label="触发历史">
              {center.history.map((hit, index) => <Hit key={hit.id} hit={hit} latest={!cursor && index === 0} />)}
            </ul> : <StatePanel layout="compact" title="暂无触发记录" description="条件满足后，这里会保留当时的数值与来源。" />}
          </Panel>
        </div>
      </div>
      </DashboardQuotes>
    </div>
  </>;
}
