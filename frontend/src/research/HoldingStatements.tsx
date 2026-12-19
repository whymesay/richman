import { useEffect, useState } from 'react';
import { Link } from 'react-router';
import { UtcTime } from '../shared/display';
import { boardPath, historyPath, path, readBoard, statementPath } from './claude/api';
import type { ResearchBoard } from './claude/contract';
import type { RiskGroup, RiskReview } from './contract';
import { CoverageControls } from './claude/CoverageControls';
import { holdingCoverage, holdingFundamentals } from './holdingFundamentals';
import { DataTable, formatNumber, labelSymbol, signed } from './ui';

const names = { growth: '营业收入', margin: '营业利润率', conversion: '利润现金转化率', freeMargin: '自由现金流率' };
const pct = (value: number | null) => value == null ? '—' : formatNumber(value) + '%';

function CapitalExposure({ group, board, asOf }: { group: RiskGroup; board: ResearchBoard; asOf: string }) {
  const [delay, setDelay] = useState(0);
  const [inventory, setInventory] = useState(0);
  const exposure = holdingCoverage(group, board, asOf, delay, inventory);
  if (!exposure || !exposure.covered) return null;
  return <details className="research-details">
    <summary>持仓公司的流动负债覆盖 · 可核对权重 {pct(exposure.covered)}</summary>
    <p className="research-note">调整每家公司流动资产中暂时不计入的金额。以下为本组市值权重，流动资产和负债不跨公司加总。</p>
    <CoverageControls delay={delay} inventory={inventory} setDelay={setDelay} setInventory={setInventory} />
    <p className="research-note" role="status">原已低于一倍 {pct(exposure.before)} · 情景新增低于一倍 {pct(exposure.newBelow)}
      {' · '}未覆盖 {pct(exposure.unknown)}</p>
    <DataTable caption={group.currency + ' 持仓公司流动负债覆盖试算'} stickyFirst numericColumns={[1, 2, 4]}
      labels={['标的', '权重', '情景倍数', '与一倍比较', '流动比率', '报表日']}>
      {exposure.rows.map(r => <tr key={r.symbol}>
        <th scope="row">{r.symbol}</th>
        <td className="table-number">{pct(r.weight)}</td>
        <td className="table-number">{r.coverage.toFixed(4)}</td>
        <td>{r.state}</td>
        <td className="table-number">{r.ratio.toFixed(4)}</td>
        <td>{r.date}</td>
      </tr>)}
    </DataTable>
    <p className="research-muted">只计最近 120 天内、发行人同步正常且原数匹配的报表。按未取整差额划分，不代表违约概率或组合损失。
      <Link className="text-link" to={path + '?focus=workingCapital'}>核对公开报表与公式</Link></p>
  </details>;
}

function Exposure({ group, board, asOf }: { group: RiskGroup; board: ResearchBoard; asOf: string }) {
  const [derived, setDerived] = useState(false);
  const [rolling, setRolling] = useState(false);
  const result = holdingFundamentals(group, board, asOf, derived, rolling);
  const periodLabel = rolling ? '四季' : '单季';
  if (!result) return null;
  return <div className="risk-trades">
    <h3>美股 · {group.currency} · 持仓财报对照</h3>
    <div className="research-actions">
      <button type="button" className="secondary-button" aria-pressed={!rolling} onClick={() => setRolling(false)}>单季同比</button>
      <button type="button" className="secondary-button" aria-pressed={rolling} onClick={() => setRolling(true)}>连续四季同比</button>
    </div>
    {rolling && <p className="research-muted">仅计有两组连续四季的直接持仓。按四季合计金额计算利润率与现金转化率。
      自由现金流率为扣除购置支出后的现金流除以营收。英伟达还扣除无形资产相关购置和本金偿付。</p>}
    {result.rows.some(row => rolling ? row.topic?.rolling?.cash?.basis === 'difference' : row.topic?.appleCash) &&
      <label className="risk-derived"><input type="checkbox" checked={derived}
        onChange={e => setDerived(e.currentTarget.checked)} />纳入苹果相邻公告推算的{rolling ? '季度现金流' : '单季经营现金流'}</label>}
    {result.weighted ? <DataTable caption={group.currency + ' 业绩下降持仓权重'} stickyFirst
      labels={[periodLabel + '指标', '可比权重', '同比下降权重']} numericColumns={[1, 2]}>
      {result.metrics.map(({ metric, coverage, decline }) => <tr key={metric}>
        <th scope="row">{names[metric]}</th>
        <td className="table-number">{pct(coverage)}</td>
        <td className="table-number">{pct(decline)}</td>
      </tr>)}
    </DataTable> : <p className="research-note">日线过期、日期不同或权重不完整，暂停合计。</p>}
    <DataTable caption={group.currency + ' 持仓' + periodLabel + '财报同比'} stickyFirst numericColumns={rolling ? [1, 3, 4, 5, 6] : [1, 3, 4, 5]}
      labels={['标的', '市值权重', '上年与本期季末', '营收同比', '营业利润率变化', '现金转化率变化',
        ...(rolling ? ['自由现金流率变化'] : []), rolling ? '单季研判留档' : '研判留档']}>
      {result.rows.map(({ member, topic, values, current }) => <tr key={member.instrumentId}>
        <th scope="row">{topic ? <Link className="text-link" to={statementPath(member.instrumentId) + (rolling && topic.rolling ? '#quarters' : '')}>
          {labelSymbol(member.instrumentId)}</Link> : labelSymbol(member.instrumentId)}</th>
        <td className="table-number">{pct(member.weightPct)}</td>
        <td>{values ? <>
          <time dateTime={values.prior}>{values.prior}</time> 至 <time dateTime={values.current}>{values.current}</time>
          {!current && <div className="research-muted">{values.old ? '距季末超过 120 天' : '同步状态待核对'} · 不计入合计</div>}
          {rolling && topic?.rolling && (topic.rolling.imported + topic.rolling.unknownOrigins > 0) &&
            <div className="research-muted">含导入或旧版公告</div>}
        </> : '无可比' + periodLabel}</td>
        <td className="table-number">{signed(values?.growth ?? null)}</td>
        <td className="table-number">{signed(values?.margin ?? null, 'pp')}</td>
        <td className="table-number">{signed(values?.conversion ?? null, 'pp')}
          {values?.derived && <div className="research-muted">本机推算</div>}</td>
        {rolling && <td className="table-number">{signed(values?.freeMargin ?? null, 'pp')}</td>}
        <td>{topic?.reference ? <Link className="text-link" to={historyPath(topic.reference.id)}>
          {rolling ? '单季留档' : topic.state === 'reusable' ? '同版研判' : '历史研判'}</Link> : '—'}</td>
      </tr>)}
    </DataTable>
    <CapitalExposure group={group} board={board} asOf={asOf} />
  </div>;
}

export function HoldingStatements({ review }: { review: RiskReview }) {
  const [open, setOpen] = useState(false);
  const [attempt, setAttempt] = useState(0);
  const [board, setBoard] = useState<ResearchBoard | null>();
  const groups = review.groups.filter(g => g.assetClass === 'equity' && !g.demo);
  useEffect(() => {
    if (!open || !groups.length) return;
    const controller = new AbortController();
    setBoard(undefined);
    readBoard(controller.signal).then(next => {
      if (!controller.signal.aborted) setBoard(next.demo || !next.consistent ? null : next);
    }).catch(() => {
      if (!controller.signal.aborted) setBoard(null);
    });
    return () => controller.abort();
  }, [open, groups.length, review, attempt]);
  if (!groups.length) return null;
  return <details className="research-panel research-details holding-statements" onToggle={event => setOpen(event.currentTarget.open)}>
    <summary>持仓财报对照 · 仅在浏览器匹配</summary>
    <p className="research-note">展开时只读取本机公开总览，请求不带持仓代码、权重或金额。不会同步数据或调用模型。</p>
    {open && (board === undefined ? <p>读取本机公开财报…</p> : !board ?
      <p role="alert">暂时无法读取一致的公开总览。
        <button className="secondary-button" type="button" onClick={() => setAttempt(n => n + 1)}>重试读取</button></p> : <>
        <div className="research-meta">公开总览读取于 <UtcTime value={board.asOf} />
          <Link className="text-link" to={boardPath}>核对公开总览</Link></div>
        {groups.map(group => <Exposure key={group.currency} group={group} board={board} asOf={review.asOf} />)}
        <p className="research-note">业绩同比表中的两列权重均以本组已估值市值为分母。下降权重只计入可比且下降的标的，各行可能重叠。
          没有可比数据时显示横线。仅匹配直接持仓，不穿透 ETF。不同公司的财季可能不同。</p>
        <p className="research-muted">营业利润率为营业利润除以营收。现金转化率用经营现金流除以正净利润，
          分母非正时不计入现金转化率。当前持仓与已知业绩并列展示，不能用作当时可交易的历史信号。</p>
      </>)}
  </details>;
}
