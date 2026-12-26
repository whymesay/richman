import { Fragment, useState } from 'react';
import { Link } from 'react-router';
import { ChevronDown, Download, ExternalLink } from 'lucide-react';
import { downloadCsv } from '../../../research/downloadCsv';
import { safeSourceUrl } from '../../../shared/display';
import { BoardPages } from '../../BoardPages';
import { directionLabels } from '../../EquitySignal';
import { coverageLabels, delta, filingUrl, number, pct, rate, validatedChoice } from '../model';
import { useReviewFilters } from '../useReviewFilters';
import { blocks, factors, route } from './model';
import type { Issuer, PathRisk, Report, Row } from './model';
import { choices, cohorts, compareRows, forwardOrder, futureChoices, hasDirection, order, outcome, readings, results, scopes } from './selection';
import directory from '../data/breadth/directory.json?raw';
import observations from '../data/volatility/readings.json?raw';
import '../../market-board.css';

const pool: Issuer[] = JSON.parse(directory);
const vol: Record<string, number | null> = JSON.parse(observations).small;
const names = new Map(pool.map(c => [c.symbol, c]));
const size = 12;
const voices = ['趋势', '相对强弱', '经营', '估值'];
const states: Record<string, string> = { absent: '未匹配', ambiguous: '记录冲突', split: '拆股批次', invalid: '数据无效' };

function inventory() {
  const code: Record<string, string> = { ...coverageLabels, outside: '已移出', available: '有行情与财报' };
  downloadCsv('breadth-universe', ['股票', '公司', 'CIK', '组别', '历史成分状态', '数据状态', '历史判断数', '最新状态'],
    pool.map(c => [c.symbol, c.name, c.cik, c.group, c.former ? '已移出' : '期末在册',
      code[c.status] ?? c.status, c.count, code[c.snapshot] ?? c.snapshot]));
}

type Paths = Record<string, PathRisk>;

function save(rows: Row[], r: Report, future: boolean, paths: Paths) {
  const outcomeColumns = ['入场日', '到期日', '股票涨跌%', 'SPY涨跌%', 'IJR涨跌%', '股息%', '入场开盘', '退出收盘',
    '模拟做空净收益%', '借券费%', '次日开盘跳空%', '相对判断日收盘涨跌%', '该判断日完整',
    '盘中最大逆向涨幅%', '最大单日涨幅%', '最大涨幅日', '期间首次定期申报日', '期间首次定期申报编号'];
  const columns = ['代码', '名称', 'CIK', '组别', '判断日', '原规则', '等覆盖候选', '偏空分', '组内顺序', '组内数量',
    '披露日', '申报', '年报披露', '年报', ...voices, '收盘价', '营收同比%', '滚动PE', 'PE分位%',
    '持仓结算', '持仓状态', '持仓代码', '空头股数', '平均日成交量', ...r.factors.map(k => factors[k] + (k === 'margin' ? '(pp)' : '')),
    ...r.blocks.map(k => blocks[k] + '贡献'), '63日特有波动%（原规则看空及前瞻）', ...(future ? ['预计入场', '预计到期'] : outcomeColumns)];
  downloadCsv('breadth-' + (future ? 'pending' : 'shorts'), columns, rows.map(row => {
    const c = names.get(row[0])!;
    return [c.symbol, c.name, c.cik, c.group, row[1], directionLabels[row[2]], directionLabels[row[3]], row[4], row[5], row[6],
      row[7], filingUrl(c.cik, row[8]), row[9], row[10] && filingUrl(c.cik, row[10]), ...row[11].map(v => directionLabels[v]),
      row[12], row[13], row[14], row[15], row[16], row[17], row[18], row[19], row[20], ...row[21], ...row[22], vol[row[0]+row[1]] ?? null,
      ...(future ? [r.forward.entry, r.forward.exit] : [row[23], row[24], row[25], row[26], row[27], row[28],
        row[29], row[30], row[31], row[32], row[33], row[34], r.gapDates.includes(row[1]) ? '否' : '是',
        ...(paths[row[0]+row[1]] ?? [null, null, null, null, null])])];
  }));
}

function Source({ cik, refId, label }: { cik: string; refId: string; label: string }) {
  const url = safeSourceUrl(filingUrl(cik, refId));
  return url ? <a target="_blank" rel="noreferrer" href={url}>{label} <ExternalLink size={12} aria-hidden /></a> : label;
}

function Proof({ row: t, issuer, report: r, path }: { row: Row; issuer: Issuer; report: Report; path?: PathRisk }) {
  return <div className="br-proof">
    <div className="oos-title"><h3>{issuer.symbol} · {issuer.name} · {t[1]}</h3>
      <span>{issuer.group} 组偏空分第 {t[5]} / {t[6]} · 同分按 CIK 升序</span>
    </div>
    <div className="br-cols">
      <div>
        <b>原规则证据</b>
        <div className="br-tags">{t[11].map((vote, i) => <span key={voices[i]}>
          {voices[i]} <b data-side={vote}>{directionLabels[vote]}</b></span>)}</div>
        <p>当日收盘 {t[12].toFixed(2)} 美元 · 营收同比 {delta(t[13], '%')} · 市盈率 {t[14].toFixed(1)} 倍 · 历史分位 {pct(t[15])}。</p>
        {vol[t[0]+t[1]] != null && <p>当时 63 日特有波动 {pct(vol[t[0]+t[1]], 2)} · <Link to={route + '&panel=risk'}>了解风险读数</Link></p>}
        <p><Source cik={issuer.cik} refId={t[8]} label={'SEC 申报 ' + t[7]} />　
          {t[9] && t[10] && <Source cik={issuer.cik} refId={t[10]} label={'年报 ' + t[9]} />}</p>
        <p>FINRA 结算 {t[16]} · {t[19] != null && t[20] != null ? t[18] + ' 空头持仓 ' + number(t[19]) +
          ' 股，日均成交 ' + number(t[20]) + ' 股。' : (states[t[17]] ?? '未取得') + '，该项贡献为零。'}</p>
      </div>
      <div><b>候选偏空分构成</b>
        <div className="br-tags">{r.blocks.map((k, i) => <span key={k}>{blocks[k]} <b>{delta(t[22][i], '', 3)}</b></span>)}</div>
        <div className="br-facts">{r.factors.map((k, i) => <div key={k}>
          <span>{factors[k]}</span><b>{readings(k, t[21][i])}</b>
        </div>)}</div>
      </div>
    </div>
    {t[24] && <p><b>结算</b>　{t[23]} 开盘至 {t[24]} 收盘。
      {t[25] == null ? '窗口内行情缺失，未计算回报。' :
        '从 ' + t[29]?.toFixed(2) + ' 至 ' + t[30]?.toFixed(2) + ' 美元，期间 IJR ' + delta(t[27], '%') +
        '。做空需付股息 ' + pct(t[28], 2) + '、交易费 0.20% 和借券费 ' + pct(t[32], 2) + '。'}
      {r.gapDates.includes(t[1]) && '当期存在缺价，整期未计入组合诊断。'}</p>}
    {t[33] !== null && <p><b>入场影响</b>　次日开盘跳空 {delta(t[33], '%')}。
      到期相对判断日收盘 {delta(t[34], '%')}，相对可入场的开盘价 {delta(t[25], '%')}。仅后者用于计分。</p>}
    {path && <p><b>事后复盘</b>　期间最高价较入场价 {delta(path[0], '%')}，最大单日涨跌为 {path[2]} 的 {delta(path[1], '%')}。
      {path[3] && path[4] ? <Source cik={issuer.cik} refId={path[4]} label={'期间定期申报 ' + path[3]} /> :
        '持有期交易日未见 10-K 或 10-Q 原始申报。'}</p>}
    <Link to={route + '&panel=' + (t[24] ? 'forward' : 'cases&which=any') + '&exact=1&q=' + encodeURIComponent(t[0])}>
      {t[24] ? '查看该股的待验证判断' : '复核该股的过往看空'} →
    </Link>
  </div>;
}

function Table({ rows, report, future, paths }: { rows: Row[]; report: Report; future: boolean; paths: Paths }) {
  const [open, setOpen] = useState('');
  return <table className="oos-list br-table" aria-label={future ? '待验证明细' : '看空复盘明细'}>
    <thead><tr><th>公司 / 组别</th><th>判断日</th><th>原规则</th><th>候选</th><th>偏空分</th>
      {future ? <><th>回补天数</th><th>收盘价</th><th>财报披露</th></> : <><th>股价涨跌</th><th>SPY 涨跌</th><th>空头净回报</th></>}
    </tr></thead>
    <tbody>{rows.map(t => {
      const key = t[0] + t[1], company = names.get(t[0])!, visible = key === open;
      return <Fragment key={key}>
        <tr>
          <th scope="row"><button type="button" className="text-link br-icon" aria-expanded={visible}
            aria-label={t[0] + ' ' + t[1] + ' 判断依据'} onClick={() => setOpen(visible ? '' : key)}>
            {t[0]} · {company.group}<ChevronDown size={14} aria-hidden /></button>
            <span title={company.name}>{company.name}</span></th>
          <td data-label="判断日">{t[1]}{!future && report.gapDates.includes(t[1]) && <small>当期有缺口</small>}</td>
          <td data-label="原规则"><b data-side={t[2]}>{directionLabels[t[2]]}</b></td>
          <td data-label="候选"><b data-side={t[3]}>{directionLabels[t[3]]}</b></td>
          <td data-label="偏空分">{delta(t[4], '', 3)}<small>第 {t[5]} / {t[6]}</small></td>
          {future ? <>
            <td data-label="回补天数">{readings('cover', t[21][0])}</td>
            <td data-label="收盘价">{t[12].toFixed(2)}<small>特有波动 {pct(vol[key], 2)}</small></td>
            <td data-label="财报披露"><Source cik={company.cik} refId={t[8]} label={t[7]} /></td>
          </> : <>
            <td data-label="股价涨跌">{t[25] == null ? '缺价' : delta(t[25], '%')}
              {outcome(t, 'flipped') && <small>入场后未跌</small>}</td>
            <td data-label="SPY 涨跌">{delta(t[26], '%')}</td>
            <td data-label="空头净回报"><b>{delta(t[31], '%')}</b></td>
          </>}
        </tr>
        {visible && <tr className="br-expanded"><td colSpan={8}>
          <Proof row={t} issuer={company} report={report} path={paths[key]} />
        </td></tr>}
      </Fragment>;
    })}</tbody>
  </table>;
}

export default function Cases({ data, report: r, future, paths = {} }: { data: Row[]; report: Report; future: boolean; paths?: Paths }) {
  const { query, change, clear } = useReviewFilters('breadth');
  const key = future ? 'side' : 'which';
  const which = future ? validatedChoice(query.get(key), futureChoices, 'all') : validatedChoice(query.get(key), choices, 'candidate');
  const sort = future ? validatedChoice(query.get('sort'), forwardOrder, 'bearish') : validatedChoice(query.get('sort'), order, 'worst');
  const result = future ? 'all' : validatedChoice(query.get('result'), results, 'all');
  const group = validatedChoice(query.get('group'), cohorts, 'full');
  const scope = future ? 'all' : validatedChoice(query.get('scope'), scopes, 'all');
  const dates = [...new Set(r.cover.quotas.map(q => q.day))];
  const years = [...new Set(dates.map(day => day.slice(0, 4)))];
  const day = future ? '' : [...dates, ...years].find(d => d === (query.get('day') ?? query.get('year'))) ?? '';
  const q = query.get('q') ?? '';
  const search = q.trim().toUpperCase();
  const exact = query.get('exact') === '1' && !!search;
  const chosen = data.filter(t => {
    const c = names.get(t[0])!;
    if (search && (exact ? c.symbol !== search : !(c.symbol + ' ' + c.name).toUpperCase().includes(search))) return false;
    return hasDirection(t, which) && (!day || t[1].startsWith(day)) && (group === 'full' || c.group === group)
      && (scope === 'all' || (scope === 'gap') === r.gapDates.includes(t[1]));
  });
  const rows = chosen.filter(t => outcome(t, result, paths[t[0]+t[1]])).sort((a, b) => compareRows(a, b, sort));
  const pages = Math.ceil(rows.length / size);
  const page = Math.max(1, Math.min(pages, Math.floor(Number(query.get('page'))) || 1));
  const unknown = chosen.filter(t => t[25] == null).length;
  const hits = chosen.filter(t => outcome(t, 'hit')).length;
  const down = chosen.filter(t => t[3] === 'bearish').length, up = chosen.filter(t => t[3] === 'bullish').length;
  const select = (label: string, param: string, values: Record<string, string>, value: string) =>
    <select className="field-control" aria-label={label} value={value} onChange={e => change(param, e.target.value)}>
      {Object.entries(values).map(([k, v]) => <option key={k} value={k}>{v}</option>)}
    </select>;
  return <section className="oos-card">
    <div className="oos-title"><h2>{future ? '已封存 · 等待实际结果' : '逐笔核对看空判断'}</h2>
      <button type="button" className="text-link" onClick={inventory}>导出 {pool.length} 家公司覆盖清单</button>
    </div>
    {future ? <div className="oos-takeaway">
      <b>{r.through} 收盘判断</b>，预计 {r.forward.entry} 开盘至 {r.forward.exit} 收盘。未计入命中或收益。
      名额由原规则决定，候选分数只用于组内排序，不能当作下跌概率或交易指令。
      <details><summary>查看独立预测文件摘要</summary><code>{r.snapshotSha}</code></details></div>
      : <p>收录任一规则看空的股票及全部缺价记录。股价和 SPY 涨跌不含股息。每笔空头净回报扣除股息、开平仓和借券费。
        先按判断筛选，再按实际结果筛选。点股票代码查看申报与因子。</p>}
    {future && <p><Link to={route + '&panel=replication&view=waiting'}>另看 IWM 持仓三种规则的待验证判断 →</Link></p>}
    <div className="oos-controls">
      <input className="field-control" type="search" aria-label="查找小盘股" placeholder="股票代码或公司名" value={q} maxLength={90}
        onChange={e => change('q', e.target.value)} />
      {select('小盘股判断', key, future ? futureChoices : choices, which)}
      {select('小盘股组别', 'group', cohorts, group)}
      {!future && <>
        <select className="field-control" aria-label="小盘股判断日期" value={day} onChange={e => change('day', e.target.value)}>
          <option value="">全部日期</option>
          {years.map(y => <optgroup key={y} label={y + ' 年'}><option value={y}>{y} 年全部</option>
            {dates.filter(d => d.startsWith(y)).map(d => <option key={d}>{d}</option>)}</optgroup>)}
        </select>
        {r.gapDates.length > 0 && select('完整性', 'scope', scopes, scope)}
        {select('小盘股后续结果', 'result', results, result)}
      </>}
      {select('小盘股排序', 'sort', future ? forwardOrder : order, sort)}
      <button type="button" className="text-link" onClick={clear}>清空筛选</button>
    </div>
    <div className="oos-title">
      <span role="status">{future ? number(rows.length) + ' 家 · 候选看空 ' + down + ' · 看多 ' + up + ' · 中性 ' + (rows.length - up - down) :
        '下跌 ' + number(hits) + ' / ' + number(chosen.length) + (unknown ?
          ' · 未知 ' + number(unknown) + ' · 下跌率 ' + rate(hits, chosen.length) + ' 至 ' + rate(hits+unknown, chosen.length)
          : '（' + rate(hits, chosen.length) + '）') + ' · 结果筛选后 ' + number(rows.length) + ' 笔'}</span>
      <button type="button" className="secondary-button" disabled={!rows.length} onClick={() => save(rows, r, future, paths)}>
        <Download size={14} aria-hidden /> 导出 {number(rows.length)} 条 CSV
      </button>
    </div>
    {rows.length ? <Table rows={rows.slice((page-1)*size, page*size)} report={r} future={future} paths={paths} /> :
      <p>没有符合筛选条件的记录。覆盖清单可查看该公司是否在样本中、能否取得可比财报和有效估值。</p>}
    <BoardPages change={change} page={page} pages={pages} />
  </section>;
}
