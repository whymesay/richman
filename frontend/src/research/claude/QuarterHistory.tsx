import { useEffect, useRef, useState } from 'react';
import { useLocation, useRevalidator } from 'react-router';
import { safeSourceUrl, UtcTime } from '../../shared/display';
import { downloadCsv } from '../downloadCsv';
import { DataTable } from '../ui';
import { CashThreshold } from './CashThreshold';
import { fillQuarter, loadQuarters } from './api';
import type { Packet, QuarterCash, QuarterIncome, QuarterSeries } from './contract';

const number = new Intl.NumberFormat('zh-CN', { maximumFractionDigits: 3 });
const delta = new Intl.NumberFormat('zh-CN', { signDisplay: 'exceptZero', maximumFractionDigits: 2 });
const states = { ready: '可补入', cooldown: '冷却中', disabled: '暂不可用', quota: '额度不足', invalid: '请核对归档', unlisted: '尚未收录公告地址' };
const money = (n: number) => number.format(n / 1e6);
const growth = (n: number, prior: number) => prior > 0 ? delta.format((n / prior - 1) * 100) + '%' : '—';
const margin = (n: number, revenue: number) => (n * 100 / revenue).toFixed(2) + '%';
const cashLabels = { direct: '直接列示', nvidia: '英伟达口径', difference: '累计相减' };
const origin = ({ imported, extracted }: QuarterSeries['rows'][number]) => extracted ? '本地导入 · 公告表格摘录' :
  imported == null ? '旧归档 · 采集方式未记录' : imported ? '本地导入' : '官网采集';

function exportQuarters(series: QuarterSeries) {
  downloadCsv(series.instrument.slice(5) + '-quarters-' + series.anchor,
    ['标的', '定位日期', '对照组', '实际季末', '营业收入USD', '毛利润USD', '营业利润USD', '净利润USD',
      '现金流口径', '经营现金流USD', '购置支出USD', '单列本金偿付USD', '自由现金流USD', '基期公告', '公告',
      '公告日', '入库时间UTC', '采集方式'],
    series.rows.flatMap(row => (['current', 'prior'] as const).map(key => {
      const q = row[key];
      const cash = row.cash?.[key];
      return [series.instrument, row.period, key === 'current' ? '本期' : '上年同期', q.end, q.revenue, q.gross,
        q.operating, q.net, row.cash ? cashLabels[row.cash.basis] : null, cash?.operatingCash ?? null,
        cash?.purchases ?? null, cash?.principal ?? null, cash?.freeCash ?? null, row.cash?.baseUrl ?? null,
        row.url, row.filed, row.collectedAt, origin(row)];
    })));
}

function total(data: QuarterSeries, column: 'current' | 'prior') {
  const sum = (key: 'revenue' | 'operating' | 'gross' | 'net') => data.rows.reduce((n, r) => n + r[column][key], 0);
  return { revenue: sum('revenue'), operating: sum('operating'), gross: sum('gross'), net: sum('net'), end: data.rows[0][column].end };
}

function CashComparison({ series }: { series: QuarterSeries }) {
  const pairs = series.rows.flatMap(row => row.cash ? [{ ...row.cash, q: row }] : []);
  if (!pairs.length) return null;
  const nvidia = series.instrument === 'XNAS:NVDA';
  const complete = series.continuous && pairs.length === 4;
  function sum(column: 'current' | 'prior'): QuarterCash {
    const add = (key: keyof QuarterCash) => pairs.reduce((n, row) => n + (row[column][key] ?? 0), 0);
    return { operatingCash: add('operatingCash'), purchases: add('purchases'),
      principal: nvidia ? add('principal') : null, freeCash: add('freeCash') };
  }
  function row(label: string, a: QuarterCash, b: QuarterCash, current: QuarterIncome, prior: QuarterIncome,
    base?: string | null, rolling = false) {
    const baseUrl = base && safeSourceUrl(base);
    function values(x: string, y: string) {
      return <td className="table-number">{x}<br /><small>{y}</small></td>;
    }
    const conversion = (cash: QuarterCash, income: QuarterIncome) =>
      income.net > 0 ? margin(cash.operatingCash, income.net) : '—';
    return <tr key={label + current.end}>
      <th scope="row">{rolling && <strong>四季合计<br /></strong>}{current.end}<br /><small>
        {baseUrl ? <a className="text-link" href={baseUrl} target="_blank" rel="noreferrer">相减基期 ↗</a> : label}</small></th>
      {values(money(a.operatingCash), money(b.operatingCash))}
      {values(money(a.purchases), money(b.purchases))}
      {nvidia && values(a.principal == null ? '—' : money(a.principal), b.principal == null ? '—' : money(b.principal))}
      {values(money(a.freeCash), money(b.freeCash))}
      {values(margin(a.freeCash, current.revenue), margin(b.freeCash, prior.revenue))}
      {values(conversion(a, current), conversion(b, prior))}
    </tr>;
  }
  return <details className="research-details">
    <summary>核对经营现金流与自由现金流 · {pairs.length} / 4 季</summary>
    <p className="research-muted">百万美元 · 上行为本期，下行为上年同期。自由现金流率按自由现金流除以营业收入计算。
      {nvidia ? '英伟达口径同时扣除固定资产及无形资产购置支出和本金偿付。' :
        '自由现金流为经营现金流扣除购置固定资产支出。'}
      {series.instrument === 'XNAS:AAPL' && '苹果第一财季直接列示，其他季度由两份公告的累计值相减。'}
      {series.instrument === 'XNAS:MU' && '美光使用购置支出总额，与按净资本开支计算的公司调整后口径分开。'}
      {!complete && '缺少完整对照，暂停合计。'}
    </p>
    <DataTable caption="单季与滚动四季现金流对照"
      labels={['截至', '经营现金流', '购置支出', ...(nvidia ? ['本金偿付'] : []), '自由现金流', '自由现金流率', '经营现金流 / 净利润']}
      numericColumns={nvidia ? [1, 2, 3, 4, 5, 6] : [1, 2, 3, 4, 5]} stickyFirst>
      {complete && row('对照 ' + pairs[0].q.prior.end, sum('current'), sum('prior'),
        total(series, 'current'), total(series, 'prior'), null, true)}
      {pairs.map(p => row(cashLabels[p.basis], p.current, p.prior, p.q.current, p.q.prior, p.baseUrl))}
    </DataTable>
  </details>;
}

function Comparison({ a, b, rolling }: { a: QuarterIncome; b: QuarterIncome; rolling?: boolean }) {
  return <tr>
    <th scope="row">{rolling && <strong>四季合计<br /></strong>}{a.end}<br /><small>对照 {b.end}</small></th>
    <td className="table-number">{money(a.revenue)}<br /><small>{growth(a.revenue, b.revenue)}</small></td>
    <td className="table-number">{margin(a.gross, a.revenue)}<br /><small>{delta.format((a.gross / a.revenue - b.gross / b.revenue) * 100)} pp</small></td>
    <td className="table-number">{money(a.operating)}<br /><small>{growth(a.operating, b.operating)}</small></td>
    <td className="table-number">{margin(a.operating, a.revenue)}<br /><small>{delta.format((a.operating / a.revenue - b.operating / b.revenue) * 100)} pp</small></td>
    <td className="table-number">{money(a.net)}<br /><small>{growth(a.net, b.net)}</small></td>
  </tr>;
}

function SeriesTable({ series }: { series: QuarterSeries }) {
  return <>
    <DataTable caption="单季与滚动四季同比对照" labels={['截至', '营业收入', '毛利率', '营业利润', '营业利润率', '净利润']}
      numericColumns={[1, 2, 3, 4, 5]} stickyFirst>
      {series.continuous && <Comparison a={total(series, 'current')} b={total(series, 'prior')} rolling />}
      {series.rows.map(row => <Comparison key={row.period} a={row.current} b={row.prior} />)}
    </DataTable>
    <p className="research-muted">百万美元 · 下行为同比，pp 为百分点。四季利润率按金额合计后相除。上年金额非正时不展示增长率。
      {series.annualConflict ? '单季合计与全年公告不一致，已暂停合计。' :
        !series.continuous && '尚无两组连续四季，暂不合计。'}</p>
    <CashComparison series={series} />
    <CashThreshold series={series} />
    <details className="research-details">
      <summary>核对各期原始金额与公告</summary>
      <DataTable caption="每份公告中的本季和上年同季，百万美元" stickyFirst numericColumns={[1, 2, 3, 4]}
        labels={['季末', '营业收入', '毛利润', '营业利润', '净利润', '公告与入库时间']}>
        {series.rows.flatMap(row => {
          const url = safeSourceUrl(row.url);
          return [row.current, row.prior].map((q, i) => <tr key={row.period + q.end}>
            <th scope="row">{q.end}<br /><small>{i === 0 ? '本季' : '上年同期'}</small></th>
            {[q.revenue, q.gross, q.operating, q.net].map((n, index) => <td key={index} className="table-number">{money(n)}</td>)}
            <td>{url && <a className="text-link" href={url} target="_blank" rel="noreferrer">{row.filed ?? '发行人原文'} ↗</a>}
              <br /><small>{origin(row)} <UtcTime value={row.collectedAt} /></small></td>
          </tr>);
        })}
      </DataTable>
    </details>
  </>;
}

function matches(packet: Packet, data: QuarterSeries) {
  const row = data.rows?.[0];
  if (packet.subject !== data.instrument || !row) return false;
  const quarter = packet.facts.filter(f => f.basis.includes('单季') && !f.basis.includes('非 GAAP'));
  return [row.current, row.prior].every(terms => ([
    ['营业收入', terms.revenue], ['毛利润', terms.gross], ['营业利润', terms.operating], ['净利润', terms.net],
  ] as const).every(([label, amount]) => {
    const facts = quarter.filter(f => f.date === terms.end && f.label === label);
    return facts.length === 1 && facts[0].url === row.url && facts[0].unit === 'USD' && facts[0].value === amount;
  }));
}

export function QuarterHistory({ packet, disabled }: { packet: Packet; disabled: boolean }) {
  const [series, setSeries] = useState<QuarterSeries>();
  const [busy, setBusy] = useState('');
  const [notice, show] = useState('');
  const pending = useRef<AbortController | null>(null);
  const panel = useRef<HTMLDetailsElement>(null);
  const { hash } = useLocation();
  useEffect(() => {
    if (hash === '#quarters' && panel.current) {
      panel.current.open = true;
      panel.current.scrollIntoView({ block: 'center' });
    }
  }, [hash]);
  const revalidator = useRevalidator();
  useEffect(() => () => pending.current?.abort(), []);

  async function update(period?: string) {
    if (pending.current) return;
    const controller = new AbortController();
    pending.current = controller;
    setBusy(period || 'load');
    show('');
    try {
      const data = period && series ? await fillQuarter(series, period, controller.signal)
        : await loadQuarters(packet.subject, controller.signal);
      if (controller.signal.aborted) return;
      if (!matches(packet, data)) {
        setSeries(undefined);
        show('未能匹配本页公告，请刷新当前公开数据。');
        return;
      }
      setSeries(data);
      if (period) show(data.gaps.some(g => g.period === period) ? '未补齐该季度，已保留原数据。' : '已补入一份历史公告。');
    } catch {
      if (!controller.signal.aborted) show('暂时无法核对，请重读归档。');
    } finally {
      if (!controller.signal.aborted) {
        pending.current = null;
        setBusy('');
        if (period) void revalidator.revalidate();
      }
    }
  }

  return <details ref={panel} id="quarters" className="research-details research-panel quarter-history" onToggle={event => {
    if (event.currentTarget.open && !series) void update();
  }}>
    <summary>连续四季与上年同期 · 仅本机计算</summary>
    <div className="research-actions">
      <button type="button" className="button-quiet" disabled={!!busy || disabled} onClick={() => void update()}>重读季度归档</button>
      {series && <button type="button" className="button-quiet" disabled={!!busy} onClick={() => exportQuarters(series)}>导出单季 CSV</button>}
      {series && <span className="research-muted">本期收录 {series.rows.length} / 4 · 公开请求剩余 {series.remaining} 次</span>}
    </div>
    {busy === 'load' && <p>正在读取本机公告…</p>}
    {notice && <p role="status" className="research-note">{notice}</p>}
    {series && <>
      <SeriesTable series={series} />
      {series.gaps.length > 0 && <>
        <p className="research-note">下方月份用于定位缺少的公告，实际财季末以原文为准。每次只请求一份，计入公开数据额度。
          历史序列不进入模型输入。</p>
        <div className="research-actions">{series.gaps.map(gap =>
          <span className="research-meta" key={gap.period}>
            <button type="button" className="secondary-button" disabled={disabled || !!busy || gap.status !== 'ready'}
              onClick={() => void update(gap.period)}>
              {busy === gap.period ? '正在补入…' : gap.status === 'ready' ? '补入 ' + gap.period.slice(0, 7) + ' 公告 · 1 次' :
                gap.period.slice(0, 7) + ' · ' + states[gap.status]}
            </button>
            {gap.nextAttempt && <UtcTime value={gap.nextAttempt} />}
          </span>)}
        </div>
      </>}
    </>}
  </details>;
}
