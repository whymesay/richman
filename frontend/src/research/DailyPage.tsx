import { formatPrice } from '../shared/price';
import { reminders } from './company/api';
import { companyPath } from './company/contract';
import type { Choice } from './company/contract';
import { useEffect, useState } from 'react';
import { Link, useLoaderData } from 'react-router';
import { ArrowUpRight, CalendarDays, FileText } from 'lucide-react';
import { AssetIcon } from '../shared/AssetIcon';
import { FixtureBadge, UtcTime, safeSourceUrl } from '../shared/display';
import { PageHeading } from '../shared/page-heading';
import { StatePanel } from '../shared/states';
import { RefreshNotice, usePageRefresh } from '../shared/pageRefresh';
import { stockPath } from '../stocks/contract';
import { AmountPrivacy, useHiddenAmounts } from './AmountPrivacy';
import { readDaily, type loadDaily } from './boards/api';
import type { DailyDigest } from './boards/contract';
import { RefreshReport } from './boards/RefreshReport';
import type { CurrencyAnalysis } from './contract';
import { calendarStatusLabels, providerLabels } from './earningsLabels';
import { EventFeed } from './EventFeed';
import { releaseTitles } from './macroSources';
import { Movement } from './PriceTrend';
import { reportPath } from './researchActions';
import { Claims, DataTable, EvidenceLinks, Panel, formatNumber, labelSymbol, periodLabel, ratio, sourceLabel } from './ui';
import './boards/daily.css';

type Move = DailyDigest['moves'][number];

function MoveSummary({ moves, equity }: { moves: Move[]; equity?: boolean }) {
  const fresh = moves.filter(row => !row.stale);
  const best = fresh[0];
  const up = fresh.filter(row => row.changePct > 0).length;
  const down = fresh.filter(row => row.changePct < 0).length;
  const flat = fresh.length - up - down;
  return <div className="daily-summary-move">
    <div className="daily-summary-title">
      <h2>{equity ? '美股开盘缺口' : '加密货币日涨跌'}</h2>
      {best && <time dateTime={best.sessionDate}>{best.sessionDate}{!equity && ' UTC'}</time>}
    </div>
    {best ? <>
      <div className="daily-counts">
        <span data-up><b>{up}</b> {equity ? '高开' : '上涨'}</span>
        {flat > 0 && <span><b>{flat}</b> 持平</span>}
        <span data-down><b>{down}</b> {equity ? '低开' : '下跌'}</span>
      </div>
      <div className="daily-band" aria-hidden="true">
        {up > 0 && <i data-up style={{ flex: up }} />}{flat > 0 && <i style={{ flex: flat }} />}
        {down > 0 && <i data-down style={{ flex: down }} />}
      </div>
      <div className="daily-extreme">
        <span>变动最大</span>
        <Link to={stockPath(best.instrumentId)}><AssetIcon symbol={best.symbol} size={20} />{best.symbol}</Link>
        <Movement value={best.changePct} />
      </div>
    </> : <p className="research-muted">{moves.length ? '行情已过期，暂不统计。' : '还没有连续的日线记录。'}</p>}
  </div>;
}

function DayOverview({ data }: { data: DailyDigest }) {
  return <section aria-label="隔夜概览" className="daily-summary research-panel">
    <MoveSummary equity moves={data.moves.filter(move => move.kind === 'opening_gap')} />
    <MoveSummary moves={data.moves.filter(move => move.kind === 'utc_day')} />
    <div className="daily-calendar">
      <div className="daily-summary-title"><h2><CalendarDays size={16} aria-hidden="true" />宏观日历</h2>
        <Link className="text-link" to="/macro">全部 <ArrowUpRight size={14} aria-hidden="true" /></Link>
      </div>
      {data.upcomingMacro.length > 0 ? <ul>{data.upcomingMacro.map(release => {
        const href = safeSourceUrl(release.url);
        const title = releaseTitles[release.title] ?? release.title;
        return <li key={release.id}>
          <time dateTime={release.date} title={release.date}>{release.date.slice(5).replace('-', '/')}</time>
          {href ? <a href={href} target="_blank" rel="noreferrer" title={release.title}>{title}</a> : title}
        </li>;
      })}</ul> : <p className="research-muted">这份报告暂未收录后续发布日期。</p>}
    </div>
  </section>;
}

function Overnight({ data }: { data: DailyDigest }) {
  const [all, setAll] = useState(false);
  const largestMove = Math.max(...data.moves.map(move => Math.abs(move.changePct)), 0);
  const rows = all ? data.moves : data.moves.slice(0, 10);
  return <div className="daily-table"><Panel title="隔夜变化" action={<Link className="text-link" to="/watchlist">查看自选 <ArrowUpRight size={14} aria-hidden="true" /></Link>}>
    <p className="daily-explainer">按变动幅度排序。美股对比前收与次日开盘，加密货币对比相邻 UTC 日收盘。</p>
    {rows.length > 0 && <DataTable caption="最近归档的隔夜变化" numericColumns={[1, 2, 3]}
      labels={['标的', '变动', '前收盘', '开盘或收盘', '证据']}>
      {rows.map(move => <tr key={move.instrumentId}>
        <th scope="row"><div className="daily-instrument">
          <AssetIcon symbol={move.symbol} size={29} />
          <div><Link to={stockPath(move.instrumentId)}>{move.symbol}</Link>
            <small className="daily-label">{move.source === 'demo' ? '本地样例' : sourceLabel[move.source] ?? move.source}</small></div>
        </div></th>
        <td className="table-number">
          <span className="daily-move">
            {largestMove > 0 && <span className="daily-move-track" aria-hidden="true">
              <span data-negative={move.changePct < 0} style={{ width: `${Math.abs(move.changePct) / largestMove * 100}%` }} />
            </span>}
            <Movement value={move.changePct} />
          </span>
          <small className="daily-label">{move.stale ? '已过期 · ' : ''}{move.kind === 'opening_gap' ? '开盘缺口' : 'UTC 日涨跌'}</small></td>
        <td className="table-number"><span className="daily-only-phone">前收盘 </span>{formatPrice(move.previousClose)}
          <small className="daily-label">{move.previousDate}</small></td>
        <td className="table-number"><span className="daily-only-phone">{move.kind === 'opening_gap' ? '开盘' : '收盘'} </span>{formatPrice(move.price)}
          <small className="daily-label">{move.sessionDate} · {move.currency}</small></td>
        <td>{move.evidenceId ? <EvidenceLinks ids={[move.evidenceId]} evidence={data.evidence}
          reportId={data.reportId ?? undefined} iconOnly /> : '—'}</td>
      </tr>)}
    </DataTable>}
    {data.moves.length > 10 && <button type="button" className="button-quiet daily-expand" aria-expanded={all}
      onClick={() => setAll(!all)}>{all ? '只看前 10 项' : `查看全部 ${data.moves.length} 项`}</button>}
    {data.unavailable.length > 0 && <p className="research-meta">
      缺少连续完整行情的标的 · {data.unavailable.map(labelSymbol).join('、')}</p>}
  </Panel></div>;
}

function OvernightEvents({ data }: { data: DailyDigest }) {
  const range = new URLSearchParams({ start: data.overnightFrom.slice(0, 10), end: data.overnightThrough.slice(0, 10) });
  const stamp = (value: string) => value.slice(5, 16).replace('T', ' ').replace('-', '/');
  return <div className="daily-events"><Panel title="隔夜事件" action={<Link className="text-link" to={`/intelligence?${range}`}>
    查看情报 <ArrowUpRight size={14} aria-hidden="true" /></Link>}>
    <p className="daily-explainer">{stamp(data.overnightFrom)} – {stamp(data.overnightThrough)} UTC</p>
    {data.events.length ? <>
      <EventFeed events={data.events} key={data.reportId} compact />
      {data.hasMoreEvents && <p className="daily-explainer">仅列最近 12 条，更多内容请查看情报中心。</p>}
    </> : <p className="research-muted">此时段暂无已归档事件。</p>}
  </Panel></div>;
}

function CurrencyRisk({ currency, analysis, demo }: { currency: string; analysis: CurrencyAnalysis; demo: boolean }) {
  const largest = Object.entries(analysis.sectorExposures).sort((a, b) => b[1].weightRatio - a[1].weightRatio)[0];
  return <li className="research-list-item">
    <div className="research-row-title"><h3>{currency} · {analysis.pricedPositionCount} 项可估值</h3>
      {demo && <FixtureBadge />}
      {analysis.stalePositionCount > 0 && <span className="research-tag" data-tone="warn">{analysis.stalePositionCount} 项过期</span>}
    </div>
    {largest && <p>最高行业占比 · {largest[0]} {ratio(largest[1].weightRatio)}</p>}
    <p>科技股下跌 10% 时 <Movement value={analysis.scenarioImpacts.technologyDown.returnRatio * 100} />{' '}
      · 利率上升 100 基点时 <Movement value={analysis.scenarioImpacts.ratesUp.returnRatio * 100} /></p>
    <div className="research-meta">最近估值 <UtcTime value={analysis.latestPriceAt} /></div>
  </li>;
}

function PortfolioRisk({ risk }: { risk: DailyDigest['positions'] }) {
  const hidden = useHiddenAmounts();
  const missing = risk.positions.filter(row => row.status === 'missing');
  return <Panel title="持仓风险" action={<div className="research-actions">
    <AmountPrivacy scope="摘要" /><Link className="text-link" to="/portfolio">查看持仓</Link>
  </div>}>
    {hidden ? <p className="research-muted">已隐藏持仓分布和风险估算。</p> : risk.positions.length ? <>
      <p className="research-note">{risk.positions.length} 项持仓 · {risk.leveragedPositionCount} 项设置了杠杆 · {risk.missingPositionCount} 项缺少估值</p>
      {missing.length > 0 && <p className="research-note">未计入估值 · {missing.map(row => labelSymbol(row.instrumentId)).join('、')}</p>}
      <ul className="research-list">
        {Object.entries(risk.byCurrency).map(([currency, analysis]) => <CurrencyRisk key={currency} currency={currency} analysis={analysis} demo={false} />)}
        {Object.entries(risk.demoByCurrency).map(([currency, analysis]) => <CurrencyRisk key={`demo-${currency}`} currency={currency} analysis={analysis} demo />)}
      </ul>
      <p className="research-meta">按当前持仓与最近归档行情分币种估算。压力情景使用预设价格冲击。</p>
    </> : <StatePanel layout="compact" title="暂无持仓" description="录入持仓后可查看集中度、缺失估值和压力情景。" />}
  </Panel>;
}

function TodaysEarnings({ earnings, date }: { earnings: DailyDigest['earnings']; date: string }) {
  const calendar = `/earnings?${new URLSearchParams({ start: date, end: date })}`;
  const covered = earnings.status === 'demo' || earnings.status === 'ok';
  return <Panel title="今日财报" action={<Link className="text-link" to={calendar}>查看财报日历</Link>}>
    <div className="research-meta">
      {earnings.status === 'demo' ? <FixtureBadge /> :
        <span className="research-tag" data-tone={covered ? 'quiet' : 'warn'}>{calendarStatusLabels[earnings.status]}</span>}
      <span>美东 {date}</span>
      {earnings.checkedAt && <span>上次核对 <UtcTime value={earnings.checkedAt} /></span>}
    </div>
    {earnings.rows.length ? <ul className="research-list">{earnings.rows.map(row => <li className="research-list-item" key={row.id}>
      <div className="research-row-title">
        <Link className="text-link" to={`${calendar}&instrument=${encodeURIComponent(row.instrumentId)}`}>{row.symbol}</Link>
        <span>{row.actualAvailableAt ? '已披露' : row.confirmed ? '已确认' : '预计'} · {row.scheduledTime ?? '时间待确认'}</span>
      </div>
      <div className="research-meta">
        {row.source === 'demo' ? <FixtureBadge /> : providerLabels[row.source]}
        <span>预期 EPS {formatNumber(row.estimatedEps)} · 实际 EPS {formatNumber(row.actualEps)} {row.currency}</span>
      </div>
    </li>)}</ul> : <p className="research-note">{covered ? '已归档日历中暂无今日财报。' : '日程数据不完整，今日财报安排待核对。'}</p>}
  </Panel>;
}

function ReviewDates({ today }: { today: string }) {
  const [rows, setRows] = useState<Choice[] | null>([]);
  useEffect(() => {
    const ctrl = new AbortController();
    reminders(ctrl.signal).then(setRows).catch(() => { if (!ctrl.signal.aborted) setRows(null); });
    return () => ctrl.abort();
  }, [today]);
  if (rows?.length === 0) return null;
  return <Panel title="公司核验日程" action={<Link className="text-link" to="/companies">公司研究 ↗</Link>}>
    {rows === null ? <p className="research-muted">暂时无法加载公司核验日程。</p> : <div className="research-actions">
      {rows.map(({ instrument, due }) => <Link key={instrument.id} className="research-ghost-link" to={companyPath(instrument.id)}>
        {instrument.symbol} · {due}{due && due <= today && <span className="research-tag" data-tone="warn">已到期</span>}
      </Link>)}
    </div>}
    {rows?.map(({ instrument, update }) => update && <p key={instrument.id}>
      <Link className="text-link" to={companyPath(instrument.id)}>{instrument.symbol}</Link>
      {' · '}{update.at.slice(0, 10)} · {update.method === 'rules' ? '规则整理' : 'AI 复盘'}
      {update.view === 'challenge' && <span className="research-tag" data-tone="warn">假设受到挑战</span>}
      {' · '}{update.text}
    </p>)}
  </Panel>;
}

export function DailyPage() {
  const initial = useLoaderData<typeof loadDaily>();
  const refresh = usePageRefresh(initial, (_, signal) => readDaily(signal), 5 * 60_000);
  const data = refresh.data;
  const reportId = data.reportId ?? undefined;
  return <>
    <PageHeading title="每日研究摘要" description={`美东 ${data.marketDate} · 关注标的与持仓的最近完整日线${data.reportDemo ? ' · 本地样例' : ''}`}>
      {reportId && <Link className="secondary-button" to={reportPath(reportId)}>
        <FileText size={15} aria-hidden="true" />{data.reportPeriod && periodLabel[data.reportPeriod]}原报告
      </Link>}
      <RefreshReport initial={!reportId} />
    </PageHeading>
    <RefreshNotice subject="每日摘要" refresh={refresh} />
    <div className="research-stack daily-stack">
      <ReviewDates today={data.checkedAt.slice(0, 10)} />
      {reportId ? <DayOverview data={data} /> : <StatePanel layout="compact" title="尚未生成研究报告" description="生成盘中研究后，这里会显示归档行情和待验证判断。" />}
      <div className="research-grid daily-lead">
        <Overnight data={data} />
        <OvernightEvents data={data} />
      </div>
      <div className="research-grid">
        <PortfolioRisk risk={data.positions} />
        <TodaysEarnings earnings={data.earnings} date={data.marketDate} />
      </div>
      <div className="research-grid">
        <Panel title="待验证判断" action={data.statusLabel && <span className="research-tag">{data.statusLabel}</span>}>
          {data.headline && <div className="daily-report-title">{data.reportDemo && <FixtureBadge />}
            <strong>{data.headline}</strong> <UtcTime value={data.reportCreatedAt} />
          </div>}
          {data.pendingJudgments.length > 0 && <Claims items={data.pendingJudgments} evidence={data.evidence} reportId={reportId} />}
          {data.risks.length > 0 && <section className={data.pendingJudgments.length ? 'research-subsection' : undefined}>
            <h3 className="research-muted">原报告提示的风险</h3>
            <Claims items={data.risks} evidence={data.evidence} reportId={reportId} />
          </section>}
          {!data.pendingJudgments.length && !data.risks.length && <p className="research-muted">暂无可核对的判断或风险。</p>}
        </Panel>
        <Panel title="下一步核对"><Claims items={data.nextChecks} evidence={data.evidence} reportId={reportId} section="nextChecks" /></Panel>
      </div>
    </div>
  </>;
}
