import { Link, useSearchParams } from 'react-router';
import { UtcTime } from '../shared/display';
import type { FilingFact, FinancialHistory, IndexSnapshot } from './contract';
import { downloadCsv } from './downloadCsv';
import { DataTable } from './ui';

export const indices = { sp500: '标普 500', nasdaq100: '纳斯达克 100', dowjones: '道琼斯工业平均指数' };
const spans: Record<string, string> = { I: '时点', Q: '单季', H: '半年', '9M': '九个月', FY: '全年', other: '其他' };
const sections: Record<string, Record<string, string>> = {
  利润表: {
    revenue: '营业收入', cost_of_revenue: '营业成本', gross_profit: '毛利润', rnd: '研发费用',
    sga: '销售及管理费用', operating_income: '营业利润', interest_expense: '利息费用',
    pretax_income: '税前利润', income_tax: '所得税', net_income: '净利润', net_income_common: '普通股股东净利润',
    net_interest_income: '利息净收入', noninterest_income: '非利息收入', credit_loss_provision: '信用损失准备',
    shares_basic: '基本加权平均股数', shares_diluted: '摊薄加权平均股数',
  },
  资产负债表: {
    cash: '现金及等价物', current_assets: '流动资产', total_assets: '总资产', current_liabilities: '流动负债',
    debt: '债务', total_liabilities: '总负债', stockholders_equity: '股东权益', shares_outstanding: '发行在外股数',
  },
  现金流量表: {
    operating_cash_flow: '经营现金流', capex: '资本开支', depreciation: '折旧摊销', stock_comp: '股份支付',
    buybacks: '股份回购', dividends_paid: '支付股息', stock_issuance: '发行股票',
  },
};
const items = new Map(Object.entries(sections).flatMap(([section, names]) =>
  Object.entries(names).map(([item, label]) => [item, { section, label }] as const)));
const order = [...items.keys()];
const sectionOf = (fact: FilingFact) => items.get(fact.item)?.section ?? '其他';
const labelOf = (fact: FilingFact) => items.get(fact.item)?.label ?? fact.item;
const number = new Intl.NumberFormat('zh-CN', { maximumFractionDigits: 8 });

function exportFacts(data: FinancialHistory) {
  downloadCsv(`alphapilot-${data.symbol}-financials-${data.year}-${data.asOf.slice(0, 10)}`,
    ['来源', '查询代码', '截至时间 UTC', 'CIK', '申报编号', '表格', '披露时间 UTC', '报表', '科目', '原字段', '期间起', '期间末', '口径', '数值', '单位'],
    data.filings.flatMap(filing => filing.facts.map(f => [
      data.source, data.symbol, data.asOf, filing.cik, filing.accession, filing.form, filing.availableAt,
      sectionOf(f), labelOf(f), f.item, f.start, f.end, f.span, f.value, f.unit,
    ])));
}

export function Statements({ data }: { data: FinancialHistory }) {
  const [query, setQuery] = useSearchParams();
  const filing = data.filings.find(f => f.accession === query.get('apFiling')) ?? data.filings[0];
  if (!filing) return <p className="research-note" role="status">
    {data.symbol} 在所选披露范围内没有匹配记录。早期代码映射可能缺失，可改用 10 位 CIK 查询。
  </p>;
  const section = query.get('apStatement') || '';
  function select(key: string, value: string) {
    const next = new URLSearchParams(query);
    if (key === 'apFiling') next.delete('apStatement');
    if (value) next.set(key, value);
    else next.delete(key);
    setQuery(next, { preventScrollReset: true });
  }
  const facts = filing.facts.filter(f => !section || sectionOf(f) === section)
    .sort((a, b) => order.indexOf(a.item) - order.indexOf(b.item) || b.end.localeCompare(a.end) ||
      (b.start ?? '').localeCompare(a.start ?? ''));
  return <>
    <div className="research-actions ap-filing">
      <strong>{data.symbol} · {data.year} 年披露</strong>
      <label>申报文件<select value={filing.accession} onChange={e => select('apFiling', e.target.value)}>
        {data.filings.map(f => <option key={f.accession} value={f.accession}>
          {f.availableAt.slice(0, 10)} · {f.form} · {f.accession.slice(-6)}
        </option>)}
      </select></label>
      <label>报表<select value={section} onChange={e => select('apStatement', e.target.value)}>
        <option value="">全部科目</option>
        {[...Object.keys(sections), '其他'].map(name => <option key={name}>{name}</option>)}
      </select></label>
      <button type="button" className="text-link" onClick={() => exportFacts(data)}>导出 CSV（全部 {data.filings.length} 份申报）</button>
    </div>
    <div className="research-meta" role="status">
      <span>披露于 <UtcTime value={filing.availableAt} seconds /></span>
      <span>CIK {filing.cik}</span><span>申报编号 {filing.accession}</span><span>{facts.length} 项</span>
    </div>
    {!facts.length ? <p className="research-muted">这份申报没有该类科目。</p> :
      <DataTable labels={['科目', '数值', '单位', '期间', '起始日', '截止日', '报表', '原字段']}
        caption={data.symbol + ' 财务报表'} stickyFirst numericColumns={[1]}>
        {facts.map((fact, i) => <tr key={i}>
          <td>{labelOf(fact)}</td><td className="table-number">{number.format(fact.value)}</td>
          <td>{fact.unit === 'shares' ? '股' : fact.unit}</td><td>{spans[fact.span] ?? fact.span}</td>
          <td>{fact.start ?? '—'}</td><td>{fact.end}</td><td>{sectionOf(fact)}</td><td>{fact.item}</td>
        </tr>)}
      </DataTable>}
  </>;
}

export function Members({ data }: { data: IndexSnapshot }) {
  const [query, setQuery] = useSearchParams();
  const search = query.get('apSearch') ?? '';
  function filter(value: string) {
    const next = new URLSearchParams(query);
    if (value) next.set('apSearch', value);
    else next.delete('apSearch');
    setQuery(next, { replace: true, preventScrollReset: true, flushSync: true });
  }
  const needle = search.trim().toUpperCase().replaceAll('.', '-');
  const rows = data.members.filter(row => row.symbol.includes(needle));
  const name = indices[data.index];
  if (data.asOf < data.coverageStart) return <p className="research-note" role="status">
    {name} 的历史成分从 {data.coverageStart} 开始覆盖，请选择更晚的日期。
  </p>;
  return <>
    <div className="research-actions">
      <strong>{name} · {data.asOf}</strong>
      <span role="status">共 {data.members.length} 个证券代码</span>
      <input aria-label="筛选成分代码" type="search" placeholder="筛选成分代码" value={search} onChange={e => filter(e.target.value)} />
      <button type="button" className="text-link" disabled={!rows.length}
        onClick={() => downloadCsv(`alphapilot-${data.index}-${data.asOf}`, ['来源', '指数', '日期', '证券代码', '记录起始日'],
          rows.map(row => [data.source, data.index, data.asOf, row.symbol, row.since]))}>导出 {rows.length} 条 CSV</button>
    </div>
    {!rows.length ? <p role="status" className="research-muted">没有匹配的成分代码。</p> :
      <DataTable labels={['证券代码', '记录起始日', '日期说明', '截至当日']} caption={name + ' 指数成分'} stickyFirst>
        {rows.map(row => <tr key={row.symbol}>
          <td>{row.symbol}</td><td>{row.since}</td>
          <td>{row.since === data.coverageStart ? '覆盖首日已在列' : '本轮纳入日'}</td>
          <td><Link className="text-link" aria-label={`查看 ${row.symbol} 财报`} to={'?' + new URLSearchParams({
            apView: 'financials', apSymbol: row.symbol, apYear: data.asOf.slice(0, 4), apAsOf: data.asOf,
          })}>查看财报</Link></td>
        </tr>)}
      </DataTable>}
  </>;
}
