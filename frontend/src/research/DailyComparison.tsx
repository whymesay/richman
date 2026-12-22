import type { ReactNode } from 'react';
import { Link, useLocation } from 'react-router';
import { formatPrice } from '../shared/price';
import { FixtureBadge, UtcTime } from '../shared/display';
import { Notice } from '../shared/surfaces';
import { directoryState, stockPath } from '../stocks/contract';
import type { Comparison } from './comparison';
import { ReturnPlot } from './ReturnPlot';
import { DataTable, EvidenceLinks, Panel, signed, sourceLabel } from './ui';
import './comparison.css';

function ComparisonTable({ comparison: { series, dates }, reportId }: { comparison: Comparison; reportId?: string }) {
  const state = directoryState(useLocation());
  return <Panel title="区间表现" action={<span className="research-muted">{dates[0]} 至 {dates.at(-1)}</span>}>
    <DataTable caption="区间表现" labels={['标的', '期初收盘', '期末收盘', '区间涨跌', '最大回撤', ...(reportId ? ['归档日线与来源', '收盘证据'] : ['日线与来源'])]}
      numericColumns={[1, 2, 3, 4]} stickyFirst>
      {series.map(({ row, prices, changes, drawdown }, i) => {
        const end = changes.at(-1)!;
        return <tr key={row.instrumentId} data-line={i}>
          <th scope="row"><span className="comparison-key" aria-hidden="true" />
            <Link state={state} className="text-link" to={stockPath(row.instrumentId)}>{row.symbol}</Link>
            <small className="comparison-currency">{row.currency}</small>
          </th>
          <td className="table-number">{formatPrice(prices[0])}</td>
          <td className="table-number">{formatPrice(prices.at(-1))}</td>
          <td className="table-number"><span className="research-delta"
            data-direction={end > 0 ? 'up' : end < 0 ? 'down' : undefined}>{signed(end)}</span></td>
          <td className="table-number">{signed(drawdown)}</td>
          <td><time dateTime={row.sessionDate!}>{row.sessionDate}</time>
            <small className="comparison-source">{row.source === 'demo' ? <FixtureBadge /> : row.source && (sourceLabel[row.source] ?? row.source)}
              <span data-state={row.status}>{sourceLabel[row.status]}</span></small></td>
          {reportId && <td>{row.evidenceId ? <EvidenceLinks ids={[row.evidenceId]} reportId={reportId} /> : '—'}</td>}
        </tr>;
      })}
    </DataTable>
    <details className="research-details comparison-samples"><summary>逐日收盘价与累计涨跌幅</summary>
      <DataTable caption="共同日期的收盘价与累计涨跌幅" stickyFirst
        labels={['共同日期', ...series.map(({ row }) => `${row.symbol} · ${row.currency}`)]}
        numericColumns={series.map((_, i) => i + 1)}>
        {dates.map((date, index) => <tr key={date}>
          <th scope="row"><time dateTime={date}>{date}</time></th>
          {series.map(({ row, prices, changes }) => <td className="table-number" key={row.instrumentId}>
            {formatPrice(prices[index])} <span className="research-muted">({signed(changes[index])})</span>
          </td>)}
        </tr>)}
      </DataTable>
    </details>
    <details className="research-details"><summary>{reportId ? '计算口径与证据' : '计算口径'}</summary>
      <p className="research-muted">每个标的最多读取 {reportId ? 252 : 21} 条连续完整日线，按共同日期取最近的区间。美股按交易日，加密货币按 UTC 日期，收盘时刻可能不同。1 期为相邻两个共同日期之间的区间。</p>
      <p className="research-muted">涨跌幅以期初收盘为基准，按各自计价币种计算，未做汇率换算。最大回撤取共同日期收盘价相对区间内此前最高收盘价的最大跌幅，以负值表示。{reportId && '证据对应各标的归档日线截止日，该日期可能晚于区间末日。'}</p>
    </details>
  </Panel>;
}

export function DailyComparison({ comparison, period, periods, switchPeriod, notice, reportId, reportCreatedAt }: {
  comparison: Comparison; period: number; periods: number[]; switchPeriod: (value: number) => void;
  notice?: ReactNode; reportId?: string; reportCreatedAt?: string | null;
}) {
  const selected = comparison.series.map(line => line.row);
  const stale = selected.filter(row => row.status === 'stale');
  return <div className="research-stack comparison">
    <Panel title="累计涨跌幅" action={<div className="segmented-control comparison-days" role="group" aria-label="对比区间">
      {periods.map((value) => <button className="segmented-option" key={value} type="button"
        aria-pressed={value === period} onClick={() => switchPeriod(value)}>{value === 251 ? '全部' : value + ' 期'}</button>)}
    </div>}>
      <div className="research-meta comparison-meta">
        <span>{comparison.dates[0]} 至 {comparison.dates.at(-1)} · {comparison.dates.length - 1} 期</span>
        {selected[0].source === 'demo' && <FixtureBadge />}
        {reportCreatedAt && <span>报告 <UtcTime value={reportCreatedAt} /></span>}
      </div>
      {notice ?? (period !== 251 && comparison.available < period && <Notice tone="warning" announce="polite">
        共同日线不足 {period} 期，已显示全部 {comparison.available} 期。
      </Notice>)}
      {stale.length > 0 && <Notice tone="warning">{stale.map((row) => row.symbol).join('、')} 的{reportId ? '归档' : ''}日线尚未更新。</Notice>}
      <ReturnPlot key={`${reportId}-${selected.map(row => row.instrumentId).join(',')}-${period}`} {...comparison} />
      <p className="comparison-hint">点选图例突出单条走势。左右键查看每日数据，点击图表或按回车固定读数，Esc 返回区间末点。</p>
    </Panel>
    <ComparisonTable comparison={comparison} reportId={reportId} />
  </div>;
}
