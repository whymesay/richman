import { useState } from 'react';
import { Link } from 'react-router';
import { rollingChange } from '../holdingFundamentals';
import { DataTable, labelSymbol, signed } from '../ui';
import { statementPath } from './api';
import type { BoardTopic, RollingStatement } from './contract';

const money = new Intl.NumberFormat('zh-CN', { maximumFractionDigits: 3 });
const amount = (n: number) => money.format(n / 1e6);
const delta = (n: number) => (n > 0 ? '+' : n < 0 ? '−' : '') + amount(Math.abs(n));

function CashBridge({ period }: { period: RollingStatement }) {
  if (!period.cash) return null;
  const { current, prior, basis } = period.cash;
  const cash = current.operatingCash - prior.operatingCash;
  const purchases = prior.purchases - current.purchases;
  const principal = (prior.principal ?? 0) - (current.principal ?? 0);
  const changes = [
    { label: '经营现金流变化', value: cash },
    { label: '购置支出影响', value: purchases },
    ...(basis === 'nvidia' ? [{ label: '本金偿付影响', value: principal }] : []),
  ];
  let balance = prior.freeCash;
  const bars = [
    { label: '上年四季合计', start: 0, end: prior.freeCash, total: true },
    ...changes.map(({ label, value }) => {
      const start = balance;
      balance += value;
      return { label, start, end: balance, total: false };
    }),
    { label: '本期四季合计', start: 0, end: current.freeCash, total: true },
  ];
  if (balance !== current.freeCash) return null;
  const limits = bars.flatMap(bar => [bar.start, bar.end]);
  const lo = Math.min(...limits);
  const span = Math.max(...limits) - lo || 1;
  const scale = (n: number) => 100 * (n - lo) / span + '%';
  return <figure className="rolling-bridge">
    <figcaption>自由现金流同比增减 · 百万美元 <strong>{delta(current.freeCash - prior.freeCash)}</strong></figcaption>
    {bars.map(({ label, start, end, total }) => <div key={label}>
      <span>{label}</span>
      <div className="rolling-track" aria-hidden="true">
        <i style={{ left: scale(0) }} />
        <span style={{ left: scale(Math.min(start, end)), width: 100 * Math.abs(end - start) / span + '%',
          backgroundColor: total ? 'var(--accent-ink)' : end > start ? 'var(--up)' : 'var(--down)' }} />
        {!total && <b style={{ left: scale(end) }} />}
      </div>
      <span className="table-number">{total ? amount(end) : delta(end - start)}</span>
    </div>)}
    <p className="research-muted">经营现金流按本期减上年同期计算，支出增加会降低自由现金流。
      {basis === 'nvidia' && '英伟达同时扣除固定资产及无形资产购置支出和相关本金偿付。'}
      {basis === 'difference' && '苹果使用首季原数及相邻公告累计差额。'}</p>
  </figure>;
}

export function RollingBoard({ rows, asOf }: { rows: BoardTopic[]; asOf: string }) {
  const [chosen, setChosen] = useState('');
  const items = rows.flatMap(row => {
    const trend = rollingChange(row, asOf.slice(0, 10), true);
    return trend && row.rolling ? [{ trend, period: row.rolling, topic: row }] : [];
  });
  if (!items.length) return null;
  const cash = items.filter(item => item.trend.freeMargin != null);
  const selected = cash.find(item => item.topic.id === chosen) ?? cash[0];
  return <details className="research-details board-plan">
    <summary>四季财报与现金流变化 · {items.length} 家 · 本机计算</summary>
    <p className="research-muted">按筛选展示有两组连续四季的公司。每行对照各自的上年同期，财季和购置支出口径可能不同。
      选择股票代码核对每季公告和金额。</p>
    <DataTable caption="四季财报同比与现金流变化" stickyFirst numericColumns={[1, 2, 3, 4]}
      labels={['公司 · 截至', '营业收入同比', '营业利润率变化', '自由现金流率变化', '经营现金流 / 净利润变化']}>
      {items.map(({ topic, period, trend }) => <tr key={topic.id}>
        <th scope="row"><Link className="text-link" to={statementPath(topic.packet.subject) + '#quarters'}>
          {labelSymbol(topic.packet.subject)}</Link><br /><small>{period.current.end}</small>
          {(trend.old || topic.feedState !== 'ok') && <div className="research-muted">历史归档</div>}
          {period.imported + period.unknownOrigins > 0 && <div className="research-muted">含导入或旧档</div>}</th>
        <td className="table-number">{signed(trend.growth)}</td>
        <td className="table-number">{signed(trend.margin, 'pp')}</td>
        <td className="table-number">{signed(trend.freeMargin, 'pp')}</td>
        <td className="table-number">{signed(trend.conversion, 'pp')}</td>
      </tr>)}
    </DataTable>
    {selected && <>
      <div role="group" aria-label="分解四季自由现金流" className="research-actions claude-topics">
        {cash.map(item => <button key={item.topic.id} type="button" className="secondary-button"
          aria-pressed={selected === item} onClick={() => setChosen(item.topic.id)}>
          {labelSymbol(item.topic.packet.subject)}</button>)}
      </div>
      <CashBridge period={selected.period} />
    </>}
  </details>;
}
