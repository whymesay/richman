import { useState } from 'react';
import { Link, useSearchParams } from 'react-router';
import { RefreshCw } from 'lucide-react';
import { DisclosureList } from './DisclosureList';
import { RollingHistory } from './RollingHistory';
import { statementCash } from './statementCash';
import { UtcTime } from '../../shared/display';
import { Panel } from '../ui';
import { calendarStatusLabels, providerLabels } from '../earningsLabels';
import { Add, amounts, days, delta, entries, fmt, growth, margin, periods, series, Source, sources, useBook } from './common';
import { sync } from './api';
import type { Filing } from './contract';
import { RecordBody } from './RecordBody';

const measures = {
  revenue: { name: '营业收入', read: (r: Filing) => r.revenue, unit: '百万美元' },
  operating: { name: '营业利润率', read: (r: Filing) => margin(r, 'operating'), unit: '%' },
  net: { name: '净利润', read: (r: Filing) => r.net, unit: '百万美元' },
  free: { name: '自由现金流', read: (r: Filing) => statementCash(r).amount, unit: '百万美元' },
};

export function Trend({ rows }: { rows: Filing[] }) {
  const [metric, setMetric] = useState<keyof typeof measures>('revenue');
  const [point, setPoint] = useState<string>();
  const { name, unit } = measures[metric];
  const recent = rows.slice(0, 8).reverse();
  const basis = rows.slice(0, 8).map(statementCash).find(c => c.amount != null)?.productive ?? false;
  const read = (r: Filing) => {
    if (metric !== 'free') return measures[metric].read(r);
    const value = statementCash(r);
    return value.productive === basis ? value.amount : null;
  };
  const selected = recent.find(r => r.end === point) ?? rows[0];
  const values = recent.map(r => read(r) ?? 0);
  const max = Math.max(0, ...values);
  const min = Math.min(0, ...values);
  const range = max - min || 1;
  const y = (value: number) => (value - min) / range * 100;
  if (!selected) return <p className="co-blank">暂无可用报表。可同步 SEC 或手动录入原始财报。</p>;
  return <div className="co-trend">
    <div className="co-flex">{Object.entries(measures).map(([key, m]) =>
      <button className="co-chip" key={key} aria-pressed={key === metric} onClick={() => setMetric(key as keyof typeof measures)}>{m.name}</button>)}</div>
    <div className="co-readout"><strong>{fmt(read(selected))}</strong><span>{unit} · {selected.end} · {sources[selected.source]}
      {metric === 'free' && read(selected) != null && statementCash(selected).derived && ' · 推算'}</span></div>
    <div className="co-bars" aria-label={name + '趋势'} role="group">
      <div className="co-baseline" style={{ bottom: y(0) + '%' }} />
      {recent.map(row => {
        const value = read(row);
        return <button key={row.end} aria-label={row.end + ' ' + name + ' ' + fmt(value, unit)}
          aria-pressed={selected.end === row.end} onClick={() => setPoint(row.end)} onFocus={() => setPoint(row.end)}
          onPointerEnter={() => setPoint(row.end)}>
          {value == null ? <span>—</span> : <i data-negative={value < 0}
            style={{ bottom: y(Math.min(0, value)) + '%', height: Math.abs(value) / range * 100 + '%' }} />}
          <small>{row.period === 'annual' ? row.end.slice(0, 4) : row.end.slice(2, 7).replace('-', '/')}</small>
        </button>;
      })}
    </div>
    <small>按报告期末排列，缺季不补值。自由现金流按经营现金流减{basis ? '生产性资产' : '固定资产'}购置支出计算。
      {basis && '可能包括无形资产。'}不同购置口径的现金流在图中留空。
      {new Set(recent.map(r => r.source)).size > 1 && '包含不同来源，建议切换到单一报表来源核对。'}</small>
  </div>;
}

export function Highlights({ rows }: { rows: Filing[] }) {
  const row = rows[0];
  if (!row) return null;
  const values = [
    ['营业收入', fmt(row.revenue / 100, ' 亿美元')], ['收入同比', delta(growth(rows, row))],
    ['营业利润率', fmt(margin(row, 'operating'), '%')], ['净利率', fmt(margin(row, 'net'), '%')],
  ];
  return <div className="co-highlights">{values.map(([key, value]) => <div key={key}><small>{key}</small><strong>{value}</strong></div>)}</div>;
}

function Statements({ rows }: { rows: Filing[] }) {
  const { page } = useBook();
  const [limit, setLimit] = useState(12);
  const displayed = rows.slice(0, limit);
  if (!rows.length) return <p className="co-blank">没有符合条件的报表。请检查数据来源或切换报告口径。</p>;
  const metrics: [string, (r: Filing) => string][] = [
    ['营业收入', r => fmt(r.revenue)], ['收入同比', r => delta(growth(rows, r))],
    ['毛利率', r => fmt(margin(r, 'gross'), '%')], ['营业利润率', r => fmt(margin(r, 'operating'), '%')],
    ['净利率', r => fmt(margin(r, 'net'), '%')], ['自由现金流', r => {
      const item = statementCash(r);
      return item.productive || item.amount == null ? '—' : fmt(item.amount) + (item.derived ? ' *' : '');
    }],
    ...Object.entries(amounts).slice(1).map(([key, name]): [string, (r: Filing) => string] =>
      [name, row => fmt(row[key as keyof typeof amounts])]),
    ['负债 / 资产', r => r.assets && r.liabilities != null ? fmt(r.liabilities / r.assets * 100, '%') : '—'],
  ];
  const productive = displayed.some(r => statementCash(r).productive);
  const inferred = displayed.some(r => statementCash(r).derived);
  if (productive) metrics.push(['购置生产性资产', r => fmt(r.productivePurchases)],
    ['自由现金流 · 生产性资产', r => {
      const item = statementCash(r);
      return !item.productive || item.amount == null ? '—' : fmt(item.amount) + (item.derived ? ' *' : '');
    }]);
  if (displayed.some(r => r.secCash)) metrics.push(
    ['经营现金流 · 推算', r => fmt(r.secCash?.cash)], ['购置支出 · 推算', r => fmt(r.secCash?.capex)],
  );
  return <>
    <Trend rows={rows} />
    <p>金额为百万美元 · EPS 为美元/股。同比仅比较同来源、期末相隔 350 至 380 天的同类报告。缺失或不可比显示「—」。</p>
    {inferred && <p>* 表示按累计值差额推算。下方「披露与修订」可核对原始金额和基期。</p>}
    {productive && <p>生产性资产购置支出可能包含无形资产，相关现金流单独列示。</p>}
    {days(page.today, rows[0].end) > (rows[0].period === 'annual' ? 460 : 150) &&
      <p className="co-warn">最近一期距今较久，请核对是否有更新披露。</p>}
    <div className="co-scroll" tabIndex={0} role="region" aria-label="各期财报指标">
      <table><thead><tr><th>报告期末</th>{displayed.map(r => <th key={r.end}>{r.end}</th>)}</tr></thead>
        <tbody>{metrics.map(([name, read]) => <tr key={name}><th scope="row">{name}</th>
          {displayed.map(row => <td key={row.end}>{read(row)}</td>)}</tr>)}
          <tr><th>收入口径</th>{displayed.map(r => <td key={r.end}>{{ total: '总收入', operating: '营业收入', reported: '报表收入' }[r.revenueBasis]}</td>)}</tr>
          <tr><th>披露日</th>{displayed.map(row => <td key={row.end}>{row.filedKnown ? row.filed : '未提供'}</td>)}</tr>
          <tr><th>来源</th>{displayed.map(r => <td key={r.end}>{r.url ? <Source url={r.url} label={sources[r.source]} /> : sources[r.source]}</td>)}</tr>
        </tbody></table>
    </div>
    {rows.length > limit && <button type="button" className="text-link" onClick={() => setLimit(n => n + 12)}>
      显示更早期末 · 已列出 {limit} / {rows.length} 期</button>}
  </>;
}

function Earnings() {
  const { page: { earnings, instrument } } = useBook();
  const rows = [...earnings.rows].sort((a, b) => b.date.localeCompare(a.date));
  return <Panel title="财报前后对比" action={<Link className="text-link" to={'/earnings?' + new URLSearchParams({ instrument: instrument.id })}>财报日历与同步 ↗</Link>}>
    <ForecastTable />
    <p>最近三年及未来 180 天 · {calendarStatusLabels[earnings.status]}。只用发布日前归档的预期，口径不匹配时不计算预期差。</p>
    {rows.length ? <div className="co-scroll"><table><thead><tr>
      {['披露日', '财季 / 口径', '发布前 EPS', '实际 EPS', 'EPS 预期差', '预期收入（百万）', '实际收入（百万）', '收入预期差', '预期采集日', '来源'].map(label => <th key={label}>{label}</th>)}
    </tr></thead><tbody>{rows.map(row => <tr key={row.id}>
      <th>{row.date}{!row.confirmed && ' 待定'}</th><td>{row.fiscalYear} {row.fiscalPeriod} · {row.epsMethod ?? '口径未明'} {row.currency}</td>
      <td>{fmt(row.estimate?.eps)}</td><td>{fmt(row.actualAvailableAt ? row.actualEps : null)}</td><td>{delta(row.comparison.epsSurprisePct)}</td>
      <td>{row.estimate?.revenue == null ? '—' : fmt(row.estimate.revenue / 1e6)}</td>
      <td>{row.actualRevenue == null ? '—' : fmt(row.actualRevenue / 1e6)}</td><td>{delta(row.comparison.revenueSurprisePct)}</td>
      <td>{row.estimate?.capturedAt.slice(0, 10) ?? '—'}</td><td>{row.source === 'demo' ? '样例' : providerLabels[row.source]} <Source url={row.sourceUrl} /></td>
    </tr>)}</tbody></table></div> : <p className="co-blank">独立财报日历暂无该公司记录。自动研究会另行锁定可获取的事前收入预期。</p>}
  </Panel>;
}

export function Financials() {
  const { page, busy, run } = useBook();
  const [params, setParams] = useSearchParams();
  const period = params.get('period') === 'annual' ? 'annual' : 'quarter';
  const rolling = params.get('period') === 'ttm';
  const choices = Object.entries(sources).filter(([key]) => key === 'manual' ? !rolling || !page.demo : (key === 'demo') === page.demo);
  const source = choices.find(([key]) => key === params.get('source'))?.[0] as Filing['source'] | undefined;
  const update = (key: string, value: string) => {
    const next = new URLSearchParams(params);
    next.delete('end');
    if (key === 'period' && value === 'ttm' && page.demo && source === 'manual') next.delete('source');
    next.set(key, value);
    setParams(next, { preventScrollReset: true });
  };
  const all = page.filings.filter(r => r.period === period && (!source || r.source === source));
  const rows = series(all, period);
  const manual = entries(page, 'statement');
  return <div className="research-stack">
    <Panel title="历史财报与经营指标" action={<div className="co-flex">
      {page.cik && <button className="secondary-button" disabled={busy} onClick={() => run(async signal => {
        const result = await sync(page, signal);
        return '同步完成，新增 ' + result.added + ' 份报表版本';
      })}><RefreshCw size={14} />同步 SEC</button>}
      <Add kind="statement" label="录入财报" />
    </div>}>
      {!page.demo && <p>{page.cik ? 'SEC · CIK ' + page.cik : <>如需同步 SEC，请在<Link className="text-link" to="/settings?section=news">新闻与披露</Link>中配置 SEC 联系信息和公司 CIK，并核对<Link className="text-link" to="/settings?section=sources">申报来源</Link>。</>}
        {page.syncedAt && <> · 上次同步 <UtcTime value={page.syncedAt} /></>} · <Link className="text-link" to="/workspace/claude/board">发行方公告归档 ↗</Link></p>}
      <div className="co-flex co-toolbar">
        {Object.entries(periods).map(([key, name]) => <button className="co-chip" key={key} aria-pressed={!rolling && period === key}
          onClick={() => update('period', key)}>{name}</button>)}
        <button type="button" className="co-chip" aria-pressed={rolling}
          onClick={() => update('period', 'ttm')}>近 12 个月</button>
        <select aria-label="报表来源" className="field-control" value={source ?? 'all'} onChange={e => update('source', e.target.value)}>
          <option value="all">{rolling ? '自动选定单一来源' : '全部来源'}</option>
          {choices
            .map(([key, name]) => <option key={key} value={key}>{name}</option>)}</select>
      </div>
      {rolling ? <RollingHistory source={source ?? null}
        key={[page.instrument.id, page.demo, source, page.syncedAt, page.revision, page.filings.length, page.filings[0]?.observed].join(':')} />
        : <>
          <Statements rows={rows} key={period + source} />
          <DisclosureList rows={all} key={period + source + '-versions'} />
        </>}
    </Panel>
    <Earnings />
    {!!manual.length && <Panel title="个人录入">{manual.map(entry => <RecordBody key={entry.id} entry={entry} />)}</Panel>}
  </div>;
}

export function ForecastTable({ management = false }: { management?: boolean }) {
  const { page } = useBook();
  const rows = page.forecasts.filter(r => management ? r.source !== 'yahoo' : r.source === 'yahoo');
  if (!rows.length) return null;
  return <>
    <h3>{management ? '管理层收入指引核对' : '季度收入预期跟踪'}</h3>
    <p>{management ? '按公司首次收录的公告区间，比较同一发行方的下一季度收入。' :
      '固定首次采集的分析师收入均值，与 Yahoo Finance 同期总收入比较。'}金额为百万美元。名义期末与实际期末最多相差 7 天。</p>
    <div className="co-scroll"><table><thead><tr>
      <th>名义期末</th><th>{management ? '指引区间' : '市场预期'}</th><th>实际收入</th><th>核对结果</th>
      <th>较{management ? '中值' : '预期'}</th><th>{management ? '公告日' : '采集日'}</th><th>实际期末</th>
    </tr></thead><tbody>{rows.map(r => <tr key={r.period}>
      <th>{r.period}</th><td>{fmt(r.low)}{management && ' – ' + fmt(r.high)}</td><td>{fmt(r.actual)}</td>
      <td>{{ pending: '待核对', above: '高于', below: '低于', within: management ? '区间内' : '符合' }[r.outcome]}</td>
      <td>{delta(r.differencePct)}</td><td>{r.dated} <Source url={r.url} /></td>
      <td>{r.actualEnd ?? '—'} <Source url={r.actualUrl} /></td>
    </tr>)}</tbody></table></div>
  </>;
}
