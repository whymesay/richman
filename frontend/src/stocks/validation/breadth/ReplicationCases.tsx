import { Fragment, useState } from 'react';
import { ChevronDown, Download } from 'lucide-react';
import { downloadCsv } from '../../../research/downloadCsv';
import { BoardPages } from '../../BoardPages';
import { directionLabels } from '../../EquitySignal';
import { delta, filingUrl, number, pct, rate, validatedChoice } from '../model';
import { useReviewFilters } from '../useReviewFilters';
import type { PathRisk } from './model';
import { additional, includesShort, matchesResult, shortResults, shortTypes } from './replication';
import type { ReplicationFirm, ReplicationReport, ReplicationRow } from './replication';
import { cohorts, scopes } from './selection';
import raw from '../data/replication/issuers.json?raw';
import pricePaths from '../data/replication/paths.json?raw';
import '../../market-board.css';

const firms: Record<string, ReplicationFirm> = JSON.parse(raw);
const paths: Record<string, PathRisk> = JSON.parse(pricePaths);
const resultTypes = { ...shortResults, jump: '单日涨幅 ≥ 10%', spike: '盘中逆向上涨 ≥ 10%', filing: '期间有定期申报' };
const pageSize = 12;

function inventory() {
  const reasons = [...new Set(Object.values(firms).flatMap(f => Object.keys(f[4])))].sort();
  downloadCsv('iwm-issuers', ['代码', 'CIK', '公司', '组别', '数据状态', ...reasons],
    Object.entries(firms).map(([s, f]) => [s, ...f.slice(0, 4) as string[], ...reasons.map(k => f[4][k] || 0)]));
}

function save(rows: ReplicationRow[], report: ReplicationReport) {
  downloadCsv('iwm-short-cases', ['代码', '判断日', '原规则', '固定候选', '年度模型', '股价涨跌%', 'SPY涨跌%', 'IWM涨跌%', '空头净回报%',
    '入场', '退出', '申报日', '申报编号', '基金披露日', '基金申报编号', '隐含价格偏差%', '最新持仓批次', '对比批次',
    ...Object.values(additional), ...Object.values(additional).map(k => k + '贡献'), '年度偏空分', '申报前交易日', '申报后交易日',
    '持仓截至日', '缺价日', '公司', '组别', '纳入完整日期统计', '盘中最大逆向涨幅%', '最大单日涨幅%', '最大涨幅日',
    '期间首次定期申报日', '期间首次定期申报编号'],
  rows.map(t => [t[0], t[1], directionLabels[t[2]], directionLabels[t[3]], directionLabels[t[4]], ...t.slice(5),
    firms[t[0]][1], firms[t[0]][2], report.gapDates.includes(t[1]) ? '否' : '是',
    ...(paths[t[0]+t[1]] ?? [null, null, null, null, null])]));
}

function Proof({ row: t }: { row: ReplicationRow }) {
  const filing = filingUrl(firms[t[0]][0], t[12]);
  const portfolio = filingUrl('0001100663', t[14]);
  const values = [t[18], t[19], t[20], t[21]];
  const effects = [t[22], t[23], t[24], t[25]];
  const path = paths[t[0]+t[1]];
  const disclosure = path?.[4] && filingUrl(firms[t[0]][0], path[4]);
  return <div className="br-proof">
    <div className="br-cols">
      <div>
        <h3>当时能看到的资料</h3>
        <p>持仓截至 {t[29]}，{portfolio ? <a href={portfolio} target="_blank" rel="noreferrer">{t[13]} 基金披露 ↗</a> : t[13]}。
          还原后期末收盘价相对申报隐含价格偏差 {delta(t[15], '%')}。</p>
        <p>{filing ? <a href={filing} target="_blank" rel="noreferrer">{t[11]} 公司申报 ↗</a> : t[11]}。
          披露反应取 {t[27]} 至 {t[28]}。回补天数对照 {t[17]} 和 {t[16]} 两个 FINRA 批次。</p>
        <p>持有期 {t[9]} 至 {t[10]}。{t[30] && '缺价日期 ' + t[30]}</p>
        {path && <p>事后最高价比入场价高 {pct(path[0], 2)}，最大单日涨幅 {path[2]} 为 {delta(path[1], '%')}。
          {disclosure && <a href={disclosure} target="_blank" rel="noreferrer">期间申报 {path[3]} ↗</a>}</p>}
      </div>
      <div>
        <h3>年度偏空分 {delta(t[26], '', 4)}</h3>
        <p>以下为原始值与对偏空分的贡献，完整模型另含八个固定输入与原规则方向票。空值的贡献为零。</p>
        <div className="br-facts">{Object.values(additional).map((name, i) =>
          <div key={name}><span>{name}</span><b>{values[i]?.toFixed(4) ?? '缺失'} ｜ {delta(effects[i], '', 4)}</b></div>)}</div>
      </div>
    </div>
  </div>;
}

export default function ReplicationCases({ data, report: r }: { data: ReplicationRow[]; report: ReplicationReport }) {
  const { query, change, clear } = useReviewFilters('breadth');
  const [open, setOpen] = useState('');
  const side = validatedChoice(query.get('side'), shortTypes, 'yearly');
  const result = validatedChoice(query.get('result'), resultTypes, 'all');
  const group = validatedChoice(query.get('group'), cohorts, 'full');
  const scope = validatedChoice(query.get('scope'), scopes, 'all');
  const q = query.get('q') ?? '', search = q.toUpperCase().trim();
  const years = Object.keys(r.models);
  const day = [...r.periods, ...years].find(k => k === query.get('day')) ?? '';
  const selected = data.filter(t => {
    const [, company, cohort] = firms[t[0]];
    return includesShort(t, side) && (group === 'full' || group === cohort) && t[1].startsWith(day)
      && (scope === 'all' || (scope === 'gap') === r.gapDates.includes(t[1]))
      && (!search || (query.get('exact') === '1' ? t[0] === search : (t[0] + ' ' + company).toUpperCase().includes(search)));
  });
  const rows = selected.filter(t => {
    const path = paths[t[0]+t[1]];
    if (result === 'jump') return path && path[1] >= 10;
    if (result === 'spike') return path && path[0] >= 10;
    if (result === 'filing') return !!path?.[3];
    return matchesResult(t, result);
  }).sort((a, b) =>
    (a[8] ?? Infinity) - (b[8] ?? Infinity) || b[1].localeCompare(a[1]) || a[0].localeCompare(b[0]));
  const pages = Math.ceil(rows.length / pageSize);
  const page = Math.max(1, Math.min(pages, Math.floor(Number(query.get('page'))) || 1));
  const hits = selected.filter(t => t[5] != null && t[5] < 0).length;
  const gaps = selected.filter(t => t[5] == null).length;
  const picker = (label: string, key: string, choices: Record<string, string>, selectedValue: string) =>
    <select className="field-control" aria-label={label} value={selectedValue} onChange={e => change(key, e.target.value)}>
      {Object.entries(choices).map(([k, name]) => <option key={k} value={k}>{name}</option>)}
    </select>;
  return <section className="oos-card">
    <div className="oos-title"><h2>IWM 持仓子集 · 看空复盘</h2>
      <button type="button" className="text-link" onClick={inventory}>导出 {number(r.cover.candidates)} 家公司与覆盖原因</button>
    </div>
    <p>默认按空头亏损从大到小。模拟做空净回报扣除标准买卖与借券费用、代付股息。新增和撤下均与原规则比较。点代码查看对应基金和公司披露。</p>
    <div className="oos-controls">
      <input className="field-control" type="search" aria-label="查找 IWM 样本" value={q} placeholder="股票代码或公司名"
        onChange={e => change('q', e.target.value)} maxLength={90} />
      {picker('IWM 看空规则', 'side', shortTypes, side)}
      {picker('IWM 组别', 'group', cohorts, group)}
      <select className="field-control" aria-label="IWM 判断日期" value={day} onChange={e => change('day', e.target.value)}>
        <option value="">全部判断日期</option>
        {years.map(y => <optgroup label={y + ' 年'} key={y}><option value={y}>{y} 年全部</option>
          {r.periods.filter(d => d.startsWith(y)).map(d => <option key={d}>{d}</option>)}</optgroup>)}
      </select>
      {r.gapDates.length > 0 && picker('IWM 日期完整性', 'scope', scopes, scope)}
      {picker('IWM 实际结果', 'result', resultTypes, result)}
      <button className="text-link" type="button" onClick={clear}>清空筛选</button>
    </div>
    <div className="oos-title">
      <span role="status">下跌 {number(hits)} / {number(selected.length)}（{rate(hits, selected.length)}
        {gaps > 0 && ' 至 ' + pct(100*(hits+gaps)/selected.length, 1) + ' · 未知 ' + gaps}） · 结果筛选后 {number(rows.length)} 笔</span>
      <button className="secondary-button" type="button" disabled={!rows.length} onClick={() => save(rows, r)}>
        <Download size={14} aria-hidden /> 导出 {number(rows.length)} 条 CSV</button>
    </div>
    {rows.length ? <table className="oos-list br-table" aria-label="IWM 逐笔明细">
      <thead><tr><th>公司</th><th>判断日</th><th>原规则</th><th>固定候选</th><th>年度模型</th>
        <th>股价涨跌</th><th>IWM 涨跌</th><th>空头净回报</th></tr></thead>
      <tbody>{rows.slice((page-1)*pageSize, page*pageSize).map(t => {
        const key = t[0] + t[1], expanded = open === key;
        const [, name, branch] = firms[t[0]];
        return <Fragment key={key}>
          <tr><th scope="row"><button type="button" className="text-link br-icon" aria-expanded={expanded}
            aria-label={t[0] + ' ' + t[1] + ' 持仓与因子'} onClick={() => setOpen(expanded ? '' : key)}>
            {t[0]} · {branch}<ChevronDown size={14} aria-hidden /></button><span title={name}>{name}</span></th>
            <td data-label="判断日">{t[1]}{r.gapDates.includes(t[1]) && <small>当期有缺口</small>}</td>
            <td data-label="原规则"><b data-side={t[2]}>{directionLabels[t[2]]}</b></td>
            <td data-label="固定候选"><b data-side={t[3]}>{directionLabels[t[3]]}</b></td>
            <td data-label="年度模型"><b data-side={t[4]}>{directionLabels[t[4]]}</b></td>
            <td data-label="股价涨跌">{t[5] == null ? '缺价' : delta(t[5], '%')}</td>
            <td data-label="IWM 涨跌">{delta(t[7], '%')}</td>
            <td data-label="空头净回报"><b>{delta(t[8], '%')}</b></td>
          </tr>
          {expanded && <tr className="br-expanded"><td colSpan={8}><Proof row={t} /></td></tr>}
        </Fragment>;
      })}</tbody>
    </table> : <p>没有符合筛选条件的记录。公司覆盖清单包含未能验证的原因。</p>}
    <BoardPages page={page} pages={pages} change={change} />
  </section>;
}
