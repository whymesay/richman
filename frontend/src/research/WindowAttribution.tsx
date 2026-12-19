import { useState } from 'react';
import { Link } from 'react-router';
import type { RiskGroup } from './contract';
import { attributeWindow, attributionWindows, rateWindow } from './riskReplay';
import { DataTable, formatNumber, labelSymbol, signed } from './ui';

const bp = (value: number) => (value > 0 ? '+' : '') + formatNumber(value) + ' bp';

function WindowRates({ group, start, end, label }: { group: RiskGroup; start: number; end: number; label: string }) {
  if (group.demo || !group.rateCheckpoints?.length) return null;
  const window = rateWindow(group, start, end);
  if (!window) return <p className="research-muted">未能核对所选区间两端同日的名义与实际利率，暂停利率对照。</p>;
  const { before, after, parts, issue } = window;
  const reasons = {
    gap: '区间内有缺失或不连续的利率观测，仅列端点变化。',
    flat: '收益或利率变动过小，无法估计敏感度。',
    collinear: '两种利率变化高度相关，无法可靠区分。',
    short_history: '基准日以前及当日不足 20 个可配对收益区间，可扩大回看范围。',
    invalid: '基准日估计无法核对。',
  };
  return <section className="risk-window-rates">
    <h3>同期十年期美债变化</h3>
    <p className="research-note">{before.sessionDate} 至 {after.sessionDate} · 名义 {bp(window.nominal)}，
      其中实际利率 {bp(window.real)}，通胀补偿代理 {bp(window.compensation)}。</p>
    {label.startsWith('FOMC ') && <p className="research-note">
      <Link className="text-link" to="/workspace/claude?focus=policyPath">打开公开议息分解</Link>
      {' '}· 此处按美股交易日，公开页按美债观测日。链接不携带持仓。
    </p>}
    {issue ? <p className="research-muted">{reasons[issue]}</p> : <>
      <p className="research-note">只用基准日及以前的 {before.paired} 期估计，{parts.fit.start} 至 {parts.fit.through}。
        样本内 R² {formatNumber(parts.fit.rSquared * 100)}%。</p>
      <DataTable caption="按区间前的利率敏感度拆分组内涨跌" stickyFirst numericColumns={[1, 2]}
        labels={['回归项', '每上行 10 bp', '区间贡献']}>
        <tr><th scope="row">实际利率</th><td className="table-number">{signed(parts.fit.realPer10Bp, 'pp')}</td>
          <td className="table-number">{signed(parts.actualRate, 'pp')}</td></tr>
        <tr><th scope="row">通胀补偿</th><td className="table-number">{signed(parts.fit.compensationPer10Bp, 'pp')}</td>
          <td className="table-number">{signed(parts.spread, 'pp')}</td></tr>
        <tr><th scope="row">截距</th><td>—</td><td className="table-number">{signed(parts.trend, 'pp')}</td></tr>
        <tr><th scope="row">未解释部分</th><td>—</td><td className="table-number">{signed(parts.remainder, 'pp')}</td></tr>
      </DataTable>
      {parts.outside > 0 && <p className="research-note">有 {parts.outside} 期的利率或补偿变动超出估计样本范围，涉及外推。</p>}
      <p className="research-muted">按基准日固定两项敏感度，逐日按前一日净值折算。四项合计为组内涨跌，与标的贡献不可相加。
        使用当前权重及归档利率，报价和收盘时刻可能不同。只作历史对照，不能据此归因于政策。</p>
    </>}
  </section>;
}

export function WindowAttribution({ group }: { group: RiskGroup }) {
  const [choice, choose] = useState<{ start: number; end: number; label: string }>();
  const path = group.path;
  if (!path || path.length < 3 || group.issue || !group.members.every(row => row.dailyReturnsPct)) return null;
  const windows = attributionWindows(group);
  const { start, end, label } = choice ?? windows[0];
  const result = attributeWindow(group, start, end);
  if (!result) return <p className="research-note">逐日收益与持仓无法核对，已暂停区间归因。</p>;
  const first = result.rows[0];
  const last = result.rows[result.rows.length - 1];
  return <details className="research-details risk-replay">
    <summary>回撤与事件窗口归因 · 仅本机</summary>
    <div className="research-actions">
      <label className="research-field">归因窗口
        <select value={label} onChange={event => {
          const next = windows.find(item => item.label === event.currentTarget.value);
          choose(next ?? { start, end, label: '' });
        }}>
          {windows.map(item => <option key={item.label}>{item.label}</option>)}
          <option value="">自选区间</option>
        </select>
      </label>
      <label className="research-field">基准收盘
        <select value={start} onChange={event => choose({ start: Number(event.currentTarget.value), end, label: '' })}>
          {path.slice(0, end).map((p, i) => <option value={i} key={p.sessionDate}>{p.sessionDate}</option>)}
        </select>
      </label>
      <label className="research-field">截止收盘
        <select value={end} onChange={event => choose({ start, end: Number(event.currentTarget.value), label: '' })}>
          {path.slice(start + 1).map((p, i) => <option value={i + start + 1} key={p.sessionDate}>{p.sessionDate}</option>)}
        </select>
      </label>
    </div>
    <p role="status" className="research-note">{end - start} 期组内涨跌 <strong>{signed(result.changePct)}</strong>
      {first.contributionPp < 0 && <> · 拖累最大 {labelSymbol(first.instrumentId)} {signed(first.contributionPp, 'pp')}</>}
      {last.contributionPp > 0 && <> · 拉动最大 {labelSymbol(last.instrumentId)} {signed(last.contributionPp, 'pp')}</>}
    </p>
    <DataTable caption="区间涨跌贡献" labels={['标的', '当前权重', '标的涨跌', '组内贡献']} numericColumns={[1, 2, 3]} stickyFirst>
      {result.rows.map(row => <tr key={row.instrumentId}>
        <th scope="row">{labelSymbol(row.instrumentId)}</th>
        <td className="table-number">{formatNumber(row.weightPct)}%</td>
        <td className="table-number">{signed(row.changePct)}</td>
        <td className="table-number">{signed(row.contributionPp, 'pp')}</td>
      </tr>)}
    </DataTable>
    <p className="research-note">
      {group.demo && '使用样例数据。'}{group.members.some(m => m.stale) && '含过期行情，仅回看所列历史区间。'}
      每日恢复当前权重，用前一日组合净值折算各标的当日贡献，按期累加。显示值有舍入。未计实际调仓和费用。
      事件当日从前收盘算起，随后五日从事件日收盘算起。同期涨跌不能证明因果。
    </p>
    <WindowRates group={group} start={start} end={end} label={label} />
  </details>;
}
