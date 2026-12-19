import { useEffect, useState } from 'react';
import { Link } from 'react-router';
import { LockKeyhole } from 'lucide-react';
import { UtcTime } from '../../shared/display';
import { readLocalImpact } from './api';
import { useHiddenAmounts } from '../AmountPrivacy';
import { exposure } from './exposure';
import type { LocalShares, RadarEvent } from './contract';

interface ExposureSummary {
  events: RadarEvent[];
  asOf: string;
  snapshot: LocalShares;
  byEvent: Map<string, ReturnType<typeof exposure>>;
}

export function useLocalImpact(events: RadarEvent[], demo: boolean) {
  const hidden = useHiddenAmounts();
  const paired = import.meta.env.VITE_RICHMAN_LOCAL_WORKSPACE === 'paired' && !demo;
  const [data, setData] = useState<ExposureSummary>();
  const [failed, setFailed] = useState(false);
  useEffect(() => {
    const symbols = [...new Set(events.flatMap(event => event.lead.symbols))].sort().join(',');
    if (!paired || hidden || !symbols) {
      setData(undefined);
      return;
    }
    const request = new AbortController();
    setFailed(false);
    readLocalImpact(symbols, request.signal).then(portfolio => {
      if (!request.signal.aborted) setData({
        events, asOf: portfolio.checkedAt, snapshot: portfolio,
        byEvent: new Map(events.map(e => [e.id, exposure(portfolio, e.lead.symbols)])),
      });
    }).catch(() => {
      if (!request.signal.aborted) {
        setFailed(true);
        setData(undefined);
      }
    });
    return () => request.abort();
  }, [paired, hidden, events]);
  return { paired, hidden, failed, data: !paired || hidden || data?.events !== events ? undefined : data };
}

export function LocalImpact({ event, impact }: { event: RadarEvent; impact: ReturnType<typeof useLocalImpact> }) {
  const [shock, setShock] = useState(-5);
  const summary = impact.data?.byEvent.get(event.id);
  if (!impact.paired || impact.hidden || !event.lead.symbols.length) return null;
  return <section className="signal-local">
    <h3><LockKeyhole size={15} aria-hidden />当前持仓影响 · 仅本机</h3>
    {impact.failed ? <p>持仓暂不可用。</p> : !summary ? <p>正在核对本地持仓…</p> : !summary.matched.length ?
      <p>当前持仓未直接匹配关联标的。行业和基金穿透敞口未计入。</p> : <>
        <p>直接关联 {summary.matched.join('、')}。按币种使用有最新收盘价的持仓市值作为分母。</p>
        {!!summary.weights.length && <label>关联标的同步变动
          <select value={shock} onChange={e => setShock(Number(e.target.value))}>
            {[-10, -5, -2, 2, 5, 10].map(value => <option key={value} value={value}>{value > 0 ? '+' : ''}{value}%</option>)}
          </select>
        </label>}
        {summary.weights.map(w => <div key={w.currency}>
          <strong>{w.currency} · {w.tickers.join(' / ')}</strong>
          <p>市值占比 {(w.weight * 100).toFixed(2)}%，含杠杆敞口 {(w.exposure * 100).toFixed(2)}%。
            若其余资产不变，该币种组合估算变化 <b>{(w.exposure * shock).toFixed(2)}%</b>。</p>
          <span>关联收盘日 {w.firstDate}{w.firstDate !== w.lastDate && ' 至 ' + w.lastDate}</span>
        </div>)}
        {summary.unavailable > 0 && <p>有 {summary.unavailable} 项因缺价、过期或样例数据被排除。比例仅覆盖有效报价。</p>}
        <p>假设冲击仅用于敏感度测试，未考虑对冲、融资成本、间接敞口或历史仓位。</p>
      </>}
    <div className="signal-meta"><Link className="signal-link" to="/risk">组合风险 ↗</Link>
      {impact.data && <>核对时间 <UtcTime value={impact.data.asOf} /></>}</div>
  </section>;
}
