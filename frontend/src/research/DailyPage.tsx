import { Link, useLoaderData } from 'react-router';
import { Newspaper } from 'lucide-react';
import { FixtureBadge, UtcTime } from '../shared/display';
import { PageHeading } from '../shared/page-heading';
import { StatePanel } from '../shared/states';
import { stockPath } from '../stocks/contract';
import type { loadDaily } from './boards/api';
import type { DailyDigest } from './boards/contract';
import { RefreshReport } from './boards/RefreshReport';
import type { CurrencyAnalysis } from './contract';
import { calendarStatusLabels, providerLabels } from './earningsLabels';
import { Movement } from './PriceTrend';
import { reportPath } from './researchActions';
import { Claims, DataTable, EventList, EvidenceLinks, Panel, formatNumber, labelSymbol, periodLabel, ratio, sourceLabel } from './ui';
import './boards/styles.css';

function Overnight({ data }: { data: DailyDigest }) {
  const largestMove = Math.max(...data.moves.map(move => Math.abs(move.changePct)), 0);
  return <Panel title="隔夜变化" action={<Link className="text-link" to="/watchlist">查看自选</Link>}>
    <p className="research-note">按最近两根完整日线的变动幅度排序。美股比较前收与次日开盘，加密货币比较相邻 UTC 日收盘。盘中不估算当日缺口。</p>
    {data.moves.length > 0 && <DataTable caption="最近归档的隔夜变化" stickyFirst numericColumns={[1, 2, 3]}
      labels={['标的', '变动', '前收盘', '开盘或收盘', '行情来源', '当日收盘证据']}>
      {data.moves.map(move => <tr key={move.instrumentId}>
        <th scope="row"><Link className="text-link" to={stockPath(move.instrumentId)}>{move.symbol}</Link>
          <small className="daily-label">{move.currency}</small></th>
        <td className="table-number">
          <span className="daily-move">
            {largestMove > 0 && <span className="daily-move-track" aria-hidden="true">
              <span data-negative={move.changePct < 0} style={{ width: `${Math.abs(move.changePct) / largestMove * 100}%` }} />
            </span>}
            <Movement value={move.changePct} />
          </span>
          <small className="daily-label">{move.kind === 'opening_gap' ? '开盘缺口' : 'UTC 日涨跌'}</small></td>
        <td className="table-number">{formatNumber(move.previousClose)}<small className="daily-label">{move.previousDate}</small></td>
        <td className="table-number">{formatNumber(move.price)}
          <small className="daily-label">{move.sessionDate} {move.kind === 'opening_gap' ? '开盘' : '收盘'}</small></td>
        <td>{move.source === 'demo' ? <FixtureBadge /> : sourceLabel[move.source] ?? move.source}
          {move.stale && <span className="research-tag" data-tone="warn">已过期</span>}</td>
        <td>{move.evidenceId ? <EvidenceLinks ids={[move.evidenceId]} evidence={data.evidence}
          reportId={data.reportId ?? undefined} /> : '—'}</td>
      </tr>)}
    </DataTable>}
    {data.unavailable.length > 0 && <p className="research-meta">
      缺少连续完整行情的标的 · {data.unavailable.map(labelSymbol).join('、')}</p>}
    <section className="research-subsection">
      <h3>隔夜事件</h3>
      <div className="research-meta"><UtcTime value={data.overnightFrom} /> 至 <UtcTime value={data.overnightThrough} />
        <Link className="text-link" to={`/intelligence?${new URLSearchParams({
          start: data.overnightFrom.slice(0, 10), end: data.overnightThrough.slice(0, 10),
        })}`}>{data.hasMoreEvents ? '已列最新 12 条，查看相关日期全部事件' : '查看相关日期情报'}</Link>
      </div>
      {data.events.length ? <EventList events={data.events} detailed /> : <p className="research-muted">此时段暂无已归档事件。</p>}
    </section>
  </Panel>;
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
  const missing = risk.positions.filter(row => row.status === 'missing');
  return <Panel title="持仓风险" action={<Link className="text-link" to="/portfolio">查看持仓</Link>}>
    {risk.positions.length ? <>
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

export function DailyPage() {
  const data = useLoaderData<typeof loadDaily>();
  const reportId = data.reportId ?? undefined;
  return <>
    <PageHeading title="每日研究摘要" description={`美东日期 ${data.marketDate} · 汇总关注标的、当前持仓与最近的研究判断。`}>
      <RefreshReport initial={!reportId} />
    </PageHeading>
    <div className="research-stack daily-stack">
      {reportId ? <div className="research-row-title daily-intro">
        <Newspaper size={21} aria-hidden="true" />
        <h2>{data.headline}</h2>
        <div className="research-meta">{data.reportDemo && <FixtureBadge />}
          <Link className="text-link" to={reportPath(reportId)}>{data.reportPeriod && periodLabel[data.reportPeriod]}原报告 <UtcTime value={data.reportCreatedAt} /></Link>
        </div>
      </div> : <StatePanel layout="compact" title="尚未生成研究报告" description="生成盘中研究后，这里会显示归档行情和待验证判断。" />}
      <Overnight data={data} />
      <div className="research-grid">
        <PortfolioRisk risk={data.positions} />
        <TodaysEarnings earnings={data.earnings} date={data.marketDate} />
      </div>
      <div className="research-grid">
        <Panel title="待验证判断" action={data.statusLabel && <span className="research-tag">{data.statusLabel}</span>}>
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
