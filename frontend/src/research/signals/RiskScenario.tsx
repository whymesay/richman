import { useState } from 'react';
import { Link } from 'react-router';
import { LockKeyhole } from 'lucide-react';
import { UtcTime } from '../../shared/display';
import { radarLink } from './api';
import type { Dashboard, LocalShares } from './contract';
import { names } from './Evidence';
import { signed } from './CycleTable';
import { useLocalImpact } from './LocalImpact';
import { connections, shockScenario } from './scenario';
import type { Changes } from './scenario';
import './scenario.css';

const directions = { risk: '风险', mixed: '双向', opportunity: '机会' };
const pct = (value: number) => (value * 100).toFixed(2) + '%';
type Groups = ReturnType<typeof connections>;

function Summary({ portfolio, changes }: { portfolio: LocalShares; changes: Changes }) {
  if (!portfolio.matched.length) return <p>没有直接匹配的持仓。未计基金穿透、供应链及其他间接敞口。</p>;
  const currencies = [...new Set(portfolio.shares.map(s => s.currency))].sort();
  const unpriced = portfolio.matched.filter(name => !portfolio.shares.some(row => row.symbol === name));
  return <div className="scenario-impact">
    {currencies.map(currency => {
      const rows = portfolio.shares.filter(s => s.currency === currency);
      const dates = rows.map(s => s.priceDate).sort();
      const scenario = shockScenario(rows, changes);
      if (!scenario) return <p key={currency}>{currency} 权重或假设不完整，未计算。</p>;
      const { weight, exposure, losses, gains, total, ranked } = scenario;
      return <div key={currency}>
        <div className="signal-split">
          <h3>{currency} · 关联市值 {pct(weight)} · 杠杆调整后敞口 {pct(exposure)}</h3>
          {dates.length > 0 && <small>收盘日 {dates[0]}{dates[0] !== dates.at(-1) && ' 至 ' + dates.at(-1)}</small>}
        </div>
        <div className="theme-scenario">
          <div>组合估算变化<strong>{signed(total, 2)}%</strong></div>
          <div>负贡献合计<strong>{signed(losses, 2)} 个百分点</strong></div>
          <div>正贡献合计<strong>{signed(gains, 2)} 个百分点</strong></div>
        </div>
        <div className="scenario-chart">
          {ranked.map(([ticker, impact]) => {
            const max = Math.max(...ranked.map(([, n]) => Math.abs(n)), .01);
            return <div key={ticker}>
              <b>{ticker}</b>
              <span aria-hidden="true"><i data-fall={impact < 0} style={{ width: Math.abs(impact / max) * 50 + '%' }} /></span>
              <span>{signed(impact, 2)} 个百分点</span>
            </div>;
          })}
        </div>
      </div>;
    })}
    {unpriced.length > 0 && <p>{unpriced.join('、')} 已匹配，缺少可用市值，未计入。</p>}
    {portfolio.unavailable > 0 && <small>全组合有 {portfolio.unavailable} 项缺价、报价过期或口径不可用。分母只含各币种可用持仓市值。</small>}
  </div>;
}

function Scenario({ groups, portfolio }: { groups: Groups; portfolio?: LocalShares }) {
  const [weights, setWeights] = useState(new Map<string, number>());
  const [edits, setEdits] = useState(new Map<string, number>());
  const [base, setBase] = useState(-5);
  const [onlyMatched, setOnly] = useState(false);
  const shifts = new Map(groups.map(g => [g.name, edits.get(g.name) ?? base]));
  const entered = groups.filter(g => (weights.get(g.name) ?? 0) > 0);
  const total = entered.reduce((sum, g) => sum + weights.get(g.name)!, 0);
  const sample: LocalShares = {
    checkedAt: '', unavailable: 0, matched: entered.map(g => g.name),
    shares: entered.map(g => ({
      symbol: g.name, priceDate: '', currency: '假设组合',
      weight: weights.get(g.name)! / 100, leverageAdjusted: weights.get(g.name)! / 100,
    })),
  };
  const selected = portfolio ?? sample;
  const shown = groups.filter(g => !onlyMatched || !portfolio || portfolio.matched.includes(g.name));
  return <>
    <div className="scenario-controls">
      <label>统一变动假设
        <select value={base} onChange={e => { setBase(Number(e.target.value)); setEdits(new Map()); }}>
          {[-20, -10, -5, -2, 0, 2, 5, 10, 20].map(n => <option key={n} value={n}>{signed(n, 0)}%</option>)}
        </select>
      </label>
      <button type="button" className="signal-link" disabled={!edits.size} onClick={() => setEdits(new Map())}>清除单项变动</button>
      {portfolio ? <label><input type="checkbox" checked={onlyMatched} onChange={e => setOnly(e.target.checked)} />只看直接持仓</label> :
        <button type="button" className="signal-link" disabled={!weights.size} onClick={() => setWeights(new Map())}>清空假设权重</button>}
    </div>
    {!portfolio && <small>仅供假设试算。自行填入 0–100 的整数权重，按无杠杆计算，剩余部分假定不变，离开页面后清除。</small>}
    {!portfolio && !entered.length ? <p className="theme-focus">在下方为关联标的填入假设权重，即可比较每项对组合的影响。</p> :
      !portfolio && total > 100 ? <p role="alert" className="theme-focus">已填 {total}%，合计不能超过 100%。</p> :
        <Summary portfolio={selected} changes={shifts} />}
    <div className="scenario-table">
      {shown.map(({ name, related, conflict }) => <div key={name}>
        <div>
          <b>{name}</b>　<small>{related.length} 条预警{conflict && ' · 机会和风险并存'}</small>
          <details>
            <summary>查看传导线索</summary>
            {related.map(e => <Link key={e.id} to={radarLink(e.id)} className="signal-link">
              {names[e.lead.category]} · {directions[e.lead.direction]}　{e.lead.title} →
            </Link>)}
          </details>
        </div>
        {!portfolio ? <label>假设权重 %
          <input type="text" inputMode="numeric" autoComplete="off" aria-label={name + ' 假设权重百分比'}
            placeholder="0" value={weights.get(name) ?? ''}
            onChange={e => {
              const value = e.target.value;
              if (!/^(?:[0-9]{0,2}|100)$/.test(value)) return;
              const next = new Map(weights);
              if (value) next.set(name, Number(value));
              else next.delete(name);
              setWeights(next);
            }} />
        </label> : <span>
          {portfolio.shares.filter(s => s.symbol === name).map((r, i) =>
            <span key={i}>{r.currency} {pct(r.weight)} </span>)}
          {!portfolio.shares.some(r => r.symbol === name) && (portfolio.matched.includes(name) ? '无有效报价' : '未持有')}
        </span>}
        <label>变动 {signed(shifts.get(name)!, 0)}%
          <input type="range" min="-25" max="25" step="1" aria-label={name + ' 变动百分比'}
            aria-valuetext={shifts.get(name) + '%'} value={shifts.get(name)}
            onChange={e => setEdits(new Map(edits).set(name, Number(e.target.value)))} />
        </label>
      </div>)}
    </div>
    <small>同一标的被多条预警提及，按其实际份额只计一次。使用杠杆调整敞口乘假设变幅，分币种汇总。未考虑再平衡、融资、流动性和对冲。统一变动会覆盖单项变动。情景幅度不代表收益预测。</small>
  </>;
}

export function RiskScenario({ data }: { data: Dashboard }) {
  const groups = connections(data.events);
  const impact = useLocalImpact(data.events, data.localImpactAvailable);
  const portfolio = impact.data?.snapshot;
  const repeated = groups.filter(g => g.related.length > 1);
  return <article className="theme-panel">
    <div className="signal-split">
      <h2>多条预警影响了哪些标的？</h2>
      <small><LockKeyhole size={13} aria-hidden /> 仅本机试算</small>
    </div>
    <p>正在跟踪的线索关联 {groups.length} 个标的。{repeated.length ?
      repeated.map(g => g.name).join('、') + ' 同时涉及多条预警，已合并。' : '暂无重叠标的。'}
      多次出现不代表证据更强，也不会放大持仓权重。</p>
    {impact.hidden ? <p>金额已隐藏。已停止读取持仓，不展示权重或情景结果。</p> :
      !groups.length ? <p>暂无关联标的。</p> :
        impact.paired && !portfolio ? <p>{impact.failed ? '本机持仓暂不可用。' : '正在核对本机持仓…'}</p> : <>
          {portfolio ? <div className="signal-meta">本机持仓 · 比例快照 <UtcTime value={portfolio.checkedAt} /></div> :
            <div className="signal-meta">假设组合 · 未连接个人账本</div>}
          <Scenario key={groups.map(g => g.name).sort().join(',')} groups={groups} portfolio={portfolio} />
        </>}
  </article>;
}
