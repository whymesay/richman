import { useEffect, useLayoutEffect, useState } from 'react';
import { ArrowUpRight, Banknote, BriefcaseBusiness, Camera, CreditCard, Download, Landmark, Layers3, Pencil, Plus,
  ShieldCheck, Trash2 } from 'lucide-react';
import { Link, useLoaderData, useNavigation, useSearchParams } from 'react-router';
import { AssetIcon } from '../../shared/AssetIcon';
import { FixtureBadge, UtcTime } from '../../shared/display';
import { PageHeading } from '../../shared/page-heading';
import { remember } from '../../shared/preferences';
import { RefreshNotice, usePageRefresh } from '../../shared/pageRefresh';
import type { Refresh } from '../../shared/pageRefresh';
import { MarketRefresh } from '../MarketRefresh';
import { Notice } from '../../shared/surfaces';
import { stockPath } from '../../stocks/contract';
import { AmountPrivacy, useHiddenAmounts } from '../AmountPrivacy';
import { CurrencyPanel } from '../FinancePanels';
import { DashboardQuotes } from '../DashboardQuote';
import { useLiveWealth } from '../useLiveValuation';
import { DataTable, Feedback, formatNumber, Panel, ratio, sourceLabel, useResearchAction } from '../ui';
import { BalanceEditor, CurrencyOptions } from './BalanceEditor';
import type { EditRequest } from './BalanceEditor';
import { WealthSummary } from './WealthSummary';
import { WealthHistory } from './WealthHistory';
import { readWealth, saveValuation, wealthCurrencyKey } from './api';
import type { loadWealth } from './api';
import { categories, exclusionReasons } from './contract';
import type { Category, WealthLine, WealthValuation } from './contract';
import { exportAssets } from './export';
import './wealth.css';
import '../finance-records.css';

const icons = { cash: Banknote, deposit: Landmark, liability: CreditCard, other: Layers3 };
const classColors: Record<Category, string> = {
  equity: 'var(--accent)', cash: 'var(--line-blue)', deposit: 'var(--chart-up)',
  crypto: '#a78bed', other: '#c49b4f', liability: 'var(--down)',
};
const mask = '••••••';

function Identity({ line }: { line: WealthLine }) {
  if (line.category === 'equity' || line.category === 'crypto') {
    const name = line.name.replace(/-(USD|USDT)$/, '/$1');
    return <Link className="wealth-identity" to={stockPath(line.id)}>
      <AssetIcon symbol={name} size={32} /><span>{name}<small>{categories[line.category]}</small></span>
    </Link>;
  }
  const Icon = icons[line.category];
  return <span className="wealth-identity">
    <i style={{ color: classColors[line.category] }}><Icon size={16} aria-hidden="true" /></i>
    <span>{line.name}<small>{categories[line.category]}</small></span>
  </span>;
}

function Allocation({ value, hidden }: { value: WealthValuation; hidden: boolean }) {
  const [selected, setSelected] = useState<Category>();
  const segments = (Object.keys(categories) as Category[]).flatMap(category => {
    if (category === 'liability') return [];
    const amount = value.items.filter(item => item.category === category).reduce((sum, item) => sum + (item.value ?? 0), 0);
    return amount > 0 ? [{ category, amount }] : [];
  }).sort((a, b) => b.amount - a.amount);
  const total = segments.reduce((sum, segment) => sum + segment.amount, 0);
  const focus = segments.find(segment => segment.category === selected);
  let start = 0;
  const stops = segments.map(({ category, amount }) => {
    const end = start + amount / total * 100;
    const color = !focus || category === selected ? classColors[category] : `color-mix(in srgb, ${classColors[category]} 28%, var(--surface))`;
    const stop = `${color} ${start}% ${end}%`;
    start = end;
    return stop;
  });
  return <section className="research-panel wealth-allocation" aria-label="资产构成">
    <header><h2>资产构成</h2><span>{value.totals ? '不含负债' : '已估值部分 · 不含负债'}</span></header>
    {!segments.length ? <p className="research-muted">可用资产金额大于零后显示分类占比。</p> :
      <div className="wealth-distribution">
        <div className="distribution-ring" aria-hidden="true" style={{ background: hidden ? 'var(--control-border)' : `conic-gradient(${stops.join(', ')})` }}>
          <div>{focus ? <><b>{hidden ? mask : ratio(focus.amount / total)}</b>{categories[focus.category]}</> :
            <><b>{segments.length}</b>类资产</>}</div>
        </div>
        <ul aria-label="资产分类占比">{segments.map(({ category, amount }) =>
          <li key={category}><button type="button" onClick={() => setSelected(selected === category ? undefined : category)}
            aria-pressed={selected === category}>
            <i style={{ background: classColors[category] }} />{categories[category]}
            <span>{hidden ? mask : selected === category ? formatNumber(amount) : ratio(amount / total)}</span>
          </button></li>)}</ul>
      </div>}
  </section>;
}

function AssetTable({ current, hidden, open }: { current: WealthValuation; hidden: boolean; open: (edit: EditRequest) => void }) {
  const { items, currency, revision } = current;
  const excluded = items.filter(item => item.excluded);
  const [query, setQuery] = useSearchParams();
  const filters = [
    ['all', '全部'], ['manual', '手动余额'], ['investments', '投资持仓'], ['liabilities', '负债'],
  ];
  const selected = filters.find(([key]) => key === query.get('show'))?.[0] ?? 'all';
  const rows = items.filter(item => {
    if (selected === 'manual') return item.source === 'manual' && item.category !== 'liability';
    if (selected === 'investments') return item.source !== 'manual';
    if (selected === 'liabilities') return item.category === 'liability';
    return true;
  });

  return <Panel title="资产与负债明细" action={<div className="segmented-control wealth-filters" role="group" aria-label="资产筛选">
    {filters.map(([key, label]) => <button type="button" className="segmented-option" key={key} aria-pressed={selected === key}
      onClick={() => {
        const next = new URLSearchParams(query);
        if (key === 'all') next.delete('show'); else next.set('show', key);
        setQuery(next, { replace: true, preventScrollReset: true });
      }}>{label}</button>)}
  </div>}>
    {excluded.length > 0 && <Notice tone="warning">
      {excluded.length} 项未计入。暂不合计当前净资产。
      {excluded.some(line => ['missing_quote', 'stale_quote'].includes(line.excluded ?? '')) &&
        <Link className="text-link" to="/?view=market">前往市场总览</Link>}
    </Notice>}
    {rows.length ? <div className="wealth-table finance-records"><DataTable caption="当前资产与负债" stickyFirst numericColumns={[1, 2]}
      labels={['名称', `折合 ${currency}`, '原币金额', '数据来源', '价格或记录时间', '操作']}>
      {rows.map(line => <tr key={line.id} data-native={line.currency === currency && !line.excluded}>
        <th scope="row"><Identity line={line} /></th>
        <td className="table-number record-value">
          {line.excluded ? <span className="finance-warning">{exclusionReasons[line.excluded]}</span> :
            <span className={line.category === 'liability' ? 'wealth-debt' : undefined}>
              {hidden ? mask : `${line.category === 'liability' ? '−' : ''}${formatNumber(line.value)}`}
              <small className="record-label" aria-hidden="true"> {currency}</small>
            </span>}
        </td>
        <td className="table-number record-original">{hidden ? mask : formatNumber(line.amount)} <small>{line.currency}</small></td>
        <td className="record-source">{line.source === 'manual' ? '手动录入' : line.source && (sourceLabel[line.source] ?? line.source) || '—'}</td>
        <td className="record-date"><UtcTime value={line.updatedAt} /></td>
        <td className="record-actions">{line.source !== 'manual' ? <Link className="text-link" to="/portfolio">持仓</Link> :
          <div className="wealth-row-actions">
            <button className="icon-control" type="button" title="编辑余额" aria-label={`编辑 ${line.name}`} disabled={hidden}
              onClick={() => open({ mode: 'edit', entry: line, revision })}><Pencil size={15} aria-hidden="true" /></button>
            <button className="icon-control" type="button" title="移除余额" aria-label={`移除 ${line.name}`} disabled={hidden}
              onClick={() => open({ mode: 'remove', entry: line, revision })}><Trash2 size={15} aria-hidden="true" /></button>
          </div>}
        </td>
      </tr>)}
    </DataTable></div> : <p className="research-muted">当前筛选下没有记录。</p>}
    <div className="wealth-table-foot">
      <span>{hidden ? '显示金额后可编辑或移除余额。' : '证券和加密货币按可用报价估算，快照使用归档收盘价。'}</span>
      <div className="wealth-links">
        {!hidden && rows.length > 0 && <button type="button" className="text-link"
          title="导出当前筛选的明细，包含账户名称和原币金额" onClick={() => exportAssets(current, rows)}>
          <Download size={14} aria-hidden="true" />导出 {rows.length} 项 CSV
        </button>}
        <Link className="text-link" to="/portfolio">管理投资持仓 <ArrowUpRight size={14} aria-hidden="true" /></Link>
      </div>
    </div>
  </Panel>;
}

export function WealthPage() {
  const initial = useLoaderData<typeof loadWealth>();
  const [editing, setEditing] = useState(false);
  const refresh = usePageRefresh(initial, async ({ current }, signal) => {
    const next = await readWealth(signal, current.currency);
    if (next.current.currency !== current.currency || next.current.revision < current.revision ||
        next.current.positionRevision < current.positionRevision) throw new Error('wrong_valuation');
    return next;
  }, editing ? 0 : 60_000);
  return <>
    <RefreshNotice subject="净资产账本" refresh={refresh} />
    <DashboardQuotes enabled={!refresh.data.current.demo}>
      <WealthView archive={refresh.data} refresh={refresh} onEditing={setEditing} />
    </DashboardQuotes>
  </>;
}

function WealthView({ archive, onEditing, refresh }: {
  refresh: Refresh;
  archive: Awaited<ReturnType<typeof loadWealth>>; onEditing: (active: boolean) => void;
}) {
  const data = useLiveWealth(archive);
  const { current } = data;
  const { currency, items, demo } = current;
  const [query, setQuery] = useSearchParams();
  const [editor, setEditor] = useState<EditRequest>();
  const hidden = useHiddenAmounts();
  const task = useResearchAction();
  const editing = !!editor || task.busy;
  useLayoutEffect(() => onEditing(editing), [editing, onEditing]);
  const switching = useNavigation().state !== 'idle';
  const empty = !items.length;
  useEffect(() => { if (hidden) setEditor(undefined); }, [hidden]);

  return <div className="wealth-page">
    <PageHeading title="净资产" description={demo ? '演示账本使用样例行情，请勿填写真实信息。' :
      '按显示币种汇总余额与投资，扣除负债。记录保存在本机。'}>
      <select className="field-control wealth-currency" aria-label="净资产显示币种" value={currency}
        disabled={switching || task.busy} onChange={event => {
          task.clearFeedback();
          const next = new URLSearchParams(query);
          next.set('currency', event.target.value);
          remember(wealthCurrencyKey, event.target.value);
          setQuery(next, { preventScrollReset: true });
        }}><CurrencyOptions /></select>
      {!empty && <>
        <MarketRefresh key={currency} refresh={refresh} action="重新获取估值" subject="账本" iconOnly disabled={switching || editing} />
        <button type="button" className="secondary-button wealth-save" disabled={!archive.current.totals || switching || task.busy || hidden}
          title={archive.current.totals ? '保存余额、归档收盘价和参考汇率' : '归档收盘价或汇率不完整，暂时无法记录快照'} onClick={() => void task.execute(async () => {
            await saveValuation(currency, archive.version);
            await task.refresh();
          }, '已保存净资产快照。当天重复保存相同估值只记一次。')}>
          <Camera size={16} aria-hidden="true" />{data !== archive ? '记录收盘快照' : '记录快照'}
        </button>
        <button type="button" className="research-primary" disabled={switching || task.busy || hidden}
          onClick={() => { task.clearFeedback(); setEditor({ mode: 'new', revision: current.revision }); }}>
          <Plus size={16} aria-hidden="true" />添加余额
        </button>
      </>}
    </PageHeading>
    <div className="research-stack">
      <Feedback {...task} />
      {empty ? <div className="research-grid wealth-start">
        <Panel title="记录第一笔余额" action={demo ? <FixtureBadge /> :
          <span className="wealth-private"><ShieldCheck size={14} aria-hidden="true" />本地账本</span>}>
          {hidden ? <div className="research-meta">显示金额后可填写余额。<AmountPrivacy scope="净资产" /></div> :
            <BalanceEditor currency={currency} request={{ mode: 'new', revision: current.revision }} />}
        </Panel>
        <div className="research-stack">
          <div className="research-panel wealth-invest">
            <div className="wealth-invest-icon"><BriefcaseBusiness size={21} aria-hidden="true" /></div>
            <div><h2>已有投资持仓？</h2><p>录入或导入持仓后，这里会自动计入已估值的投资资产。</p></div>
            <Link className="secondary-button" to="/portfolio">录入持仓 <ArrowUpRight size={15} aria-hidden="true" /></Link>
          </div>
          <CurrencyPanel />
        </div>
      </div> : <>
        <div className="wealth-overview">
          <WealthSummary data={data} closing={archive.current} />
          <Allocation value={current} hidden={hidden} />
        </div>
        <AssetTable current={current} hidden={hidden} open={request => { task.clearFeedback(); setEditor(request); }} />
      </>}
      {(!empty || data.history.length > 0) && <WealthHistory data={data} hidden={hidden} />}
    </div>
    {!hidden && editor && <BalanceEditor request={editor} currency={currency} onClose={() => setEditor(undefined)} />}
  </div>;
}
