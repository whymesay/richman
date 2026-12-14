import { useEffect, useState } from 'react';
import { ChevronRight, Download, History } from 'lucide-react';
import { FixtureBadge, UtcTime } from '../../shared/display';
import { AmountPrivacy } from '../AmountPrivacy';
import { SeriesPlot } from '../SeriesPlot';
import { DataTable, formatNumber, Panel, sourceLabel } from '../ui';
import { WealthDialog } from './BalanceEditor';
import { WealthChange } from './WealthChange';
import { readValuation } from './api';
import { categories } from './contract';
import { exportAssets, exportHistory } from './export';
import type { WealthOverview, WealthSnapshot, WealthValuation } from './contract';

function References({ rates }: { rates: WealthValuation['rates'] }) {
  return rates.length ? <ul className="research-list wealth-rates" aria-label="估值使用的汇率">
    {rates.map(rate => <li className="research-list-item" key={rate.quote}>
      <span>1 USD ≈ <b>{rate.rate.toLocaleString('zh-CN', { maximumSignificantDigits: 7 })} {rate.quote}</b></span>
      <small>{sourceLabel[rate.source] ?? rate.source} · {rate.day}</small>
    </li>)}
  </ul> : null;
}

function SnapshotDetail({ id, close }: { id: string; close: () => void }) {
  const [record, setRecord] = useState<WealthSnapshot | null>();
  useEffect(() => {
    const request = new AbortController();
    readValuation(id, request.signal).then(data => {
      if (!request.signal.aborted) setRecord(data.id === id ? data : null);
    }).catch(() => {
      if (!request.signal.aborted) setRecord(null);
    });
    return () => request.abort();
  }, [id]);
  const value = record?.valuation;
  return <WealthDialog title="已记录的净资产" onClose={close}>
    {record && value ? <>
      <div className="research-meta">
        <UtcTime value={record.recordedAt} />{value.demo && <FixtureBadge />}
      </div>
      <p className="wealth-current-value">{formatNumber(value.totals?.netWorth)} {value.currency}</p>
      <DataTable caption="快照资产明细" labels={['名称', '原币金额', `折合 ${value.currency}`]} numericColumns={[1, 2]}>
        {value.items.map(item => <tr key={item.id}>
          <th scope="row">{item.name}<small>{categories[item.category]}</small></th>
          <td className="table-number">{formatNumber(item.amount)} {item.currency}</td>
          <td className="table-number">{item.category === 'liability' && '−'}{formatNumber(item.value)}</td>
        </tr>)}
      </DataTable>
      <References rates={value.rates} />
      <div className="wealth-table-foot">
        <button type="button" className="text-link" onClick={() => exportAssets(value, value.items, record.recordedAt)}>
          <Download size={14} aria-hidden="true" />导出快照明细 CSV
        </button>
      </div>
    </> : <p className="research-muted" role="status">{record === null ? '暂时无法打开这份快照。' : '正在读取快照…'}</p>}
  </WealthDialog>;
}

export function WealthHistory({ data, hidden }: { data: WealthOverview; hidden: boolean }) {
  const { history, current } = data;
  const [active, setActive] = useState<string>();
  const [limit, setLimit] = useState(7);
  useEffect(() => { if (hidden) setActive(undefined); }, [hidden]);
  const bars = history.map(row => ({ sessionDate: row.recordedAt.slice(0, 10), close: row.netWorth }));
  return <div className="wealth-history" id="wealth-history" tabIndex={-1}>
    <Panel title="净资产记录" action={<span className="finance-meta">
      {current.currency} · {history.length} 个记录日{!current.items.length && <AmountPrivacy scope="历史记录" />}</span>}>
      {!hidden && bars.length > 1 && <div className="wealth-chart">
        <SeriesPlot key={`${current.currency}-${history.length}`} metric={{ kind: 'balance', currency: current.currency }} bars={bars} />
      </div>}
      <p className="research-muted">
        {hidden ? '显示金额后可查看历史曲线与快照。' : history.length < 2
          ? '在不同日期记录两次快照后，这里会显示净资产变化。'
          : '净资产变化包含出入金、余额调整与汇率变动。'}
        每个 UTC 日显示最后一份记录。
      </p>
      {!hidden && history.length > 0 && <ul className="research-list wealth-history-list">
        {history.slice(-limit).reverse().map(row => <li key={row.id}>
          <button type="button" onClick={() => setActive(row.id)}>
            <History size={15} aria-hidden="true" /><UtcTime value={row.recordedAt} />
            <b>{formatNumber(row.netWorth)} {current.currency}</b>
            <ChevronRight size={15} aria-hidden="true" />
          </button>
        </li>)}
      </ul>}
      {!hidden && history.length > 0 && <div className="wealth-table-foot">
        {history.length > limit && <button type="button" className="text-link" onClick={() => setLimit(limit + 14)}>显示更早记录</button>}
        <button type="button" className="text-link" onClick={() => exportHistory(data)}>
          <Download size={14} aria-hidden="true" />导出全部 {history.length} 个记录日 CSV
        </button>
      </div>}
    </Panel>
    <div className="research-stack">
      {!hidden && <WealthChange data={data} />}
      <Panel title="计价依据">
        <References rates={current.rates} />
        <p className="research-note">手动余额按录入的原币金额计算，负债扣减一次。不同币种通过美元参考汇率折算，每项保留两位小数。</p>
        <p className="research-muted">USDT 单独计价。缺少报价、汇率过期或数据模式不一致时，无法记录完整净资产。历史快照保留记录时的折算值。</p>
      </Panel>
    </div>
    {active && !hidden && <SnapshotDetail id={active} close={() => setActive(undefined)} />}
  </div>;
}
