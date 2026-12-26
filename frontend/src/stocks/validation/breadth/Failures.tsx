import { Link } from 'react-router';
import { safeSourceUrl } from '../../../shared/display';
import { directionLabels } from '../../EquitySignal';
import { delta, number, pct, rate, validatedChoice } from '../model';
import { useReviewFilters } from '../useReviewFilters';
import { route } from './model';
import type { Report, Short } from './model';
import { results } from './selection';

const names = { small: '本轮小盘股', large: '旧大盘股', mid: '旧中盘股' };
const bridge = {
  relative: '跑输市场的幅度', market: '反向承担 SPY 涨跌', distributions: '代付股息',
  fees: '买卖成本', borrow: '借券费',
};
const slices = {
  spyUp: '持有期 SPY 上涨', spyOther: '持有期 SPY 未涨',
  weakBusiness: '经营票看空', otherBusiness: '其他经营票',
  expensive: '历史估值偏高', notExpensive: '其他估值',
  negativeGrowth: '营收同比下降', positiveGrowth: '营收未下降', sharpDrop: '近 5 日相对急跌',
};

function Accounting({ stats: s }: { stats: Short }) {
  const max = Math.max(...Object.values(s.bridge).map(Math.abs), Math.abs(s.meanPct), .01);
  const pieces: [string, number][] = (Object.keys(bridge) as (keyof typeof bridge)[]).map(k => [bridge[k], s.bridge[k]]);
  return <div className="br-account">
    <h3>每笔模拟做空净回报拆解</h3>
    {[...pieces, ['合计', s.meanPct] as [string, number]].map(([label, value]) => {
      const width = 50 * Math.abs(value) / max;
      return <div key={label}>
        <span>{label}</span><div aria-hidden>
          <i style={{ left: (value < 0 ? 50 - width : 50) + '%', width: width + '%',
            background: value < 0 ? 'var(--down)' : 'var(--up)' }} />
        </div><b>{delta(value, '%')}</b>
      </div>;
    })}
    <p>前两项相加等于股价涨跌取反。这里用 SPY 分解损益，没有实际对冲，也没有调整市场敏感度。每笔等权均值与资金复利回报不同。</p>
  </div>;
}

function Events({ report, original }: { report: Report; original: boolean }) {
  const { query, change } = useReviewFilters('breadth');
  const requested = query.get('event');
  const side = original ? 'original' : 'candidate';
  const records = Object.values(report.events).filter(e => e[side] === 'bearish');
  const event = records.find(r => r.symbol === requested) ?? records[0];
  const t = report.timing[side];
  const source = safeSourceUrl(event.source);
  const cases = route + '&panel=cases&which=' + side;
  return <section className="oos-card">
    <div className="oos-title">
      <h2>从判断到到期，期间发生了什么</h2>
      <div className="oos-totals" role="group" aria-label="个案代码">
        {records.map(e => <button key={e.symbol} type="button" aria-pressed={event.symbol === e.symbol}
          onClick={() => change('event', e.symbol)}>{e.symbol}</button>)}
      </div>
    </div>
    <div className="br-timeline">
      <div><small>{event.signal} · 判断时</small>
        <h3>{event.symbol} 收盘 {event.signalClose.toFixed(2)} 美元</h3>
        <p>原规则{directionLabels[event.original]}，候选{directionLabels[event.candidate]}。次日开盘
          {event.open.toFixed(2)} 美元，跳空 {delta(event.entryPct, '%')}。</p>
        <Link to={cases + '&day=' + event.signal + '&q=' + event.symbol + '&exact=1'}>回看判断依据 →</Link>
      </div>
      <div><small>{event.released} · 事后披露</small>
        <h3>业绩信息更新</h3><p>{event.note}</p>
        {source && <a href={source} rel="noreferrer" target="_blank">{event.symbol} 的 SEC 原文 ↗</a>}
      </div>
      <div><small>{event.session} · 价格观察</small>
        <h3>当日较前收 {delta(event.stockPct, '%')}</h3>
        <p>当日从开盘 {event.dayOpen.toFixed(2)} 至收盘 {event.dayClose.toFixed(2)} 美元。
          持有期末 {event.close.toFixed(2)} 美元，较入场价 {delta(event.move, '%')}。</p>
      </div>
    </div>
    <p>以判断日收盘为起点会算出 {number(t.fromClose)} 次下跌。从可入场的开盘算，
      <Link to={cases + '&result=flipped&scope=complete'}>{t.lost} 次转为未跌</Link>，
      另有 {t.gained} 次转为下跌，实际命中 {t.hits} 次。以上是事后选择的极端个案，公告与价格跳动相邻不代表因果关系。</p>
  </section>;
}

function HoldingRisk({ report: r, original }: { report: Report; original: boolean }) {
  const key = original ? 'original' : 'candidate';
  const items = r.pathRisk[key];
  const link = route + '&panel=cases&which=' + key + '&scope=complete&result=';
  const types = ['jump', 'noJump', 'spike', 'noSpike', 'filing', 'noFiling'] as const;
  return <section className="oos-card">
    <div className="oos-title"><h2>急涨和定期披露期间的空头损失</h2><span>持有期事后分组 · 点击情形看明细</span></div>
    <div className="oos-split">
      <div className="oos-scroll"><table aria-label="看空持有期风险">
        <thead><tr><th>情形</th><th>笔数</th><th>方向命中</th><th>平均净回报</th><th>亏损占比</th></tr></thead>
        <tbody>{types.map(k => {
          const s = items[k];
          return <tr key={k}><th scope="row"><Link to={link + k}>{results[k]} ↗</Link></th>
            <td>{number(s.n)}</td><td>{rate(s.hits, s.n)}</td><td>{delta(s.meanPct, '%')}</td>
            <td>{pct(s.lossSharePct, 1)}</td></tr>;
        })}</tbody>
      </table></div>
      <div className="oos-change">
        <h3>到期判断正确，过程也可能亏损</h3>
        <p>盘中最高价相对入场价涨幅至少 10% 的 {items.spike.n} 笔中，有 {items.spike.hits} 笔最终下跌。
          亏损占比按每笔相同本金计算，分母为全部空头亏损的绝对金额之和。</p>
        <p>入场日按开盘至收盘，其余按前收至收盘。定期披露只计持有期交易日内的原始 10-K 和 10-Q，
          不等于首次发布业绩。三种分组可能重叠，未用于选股或调整仓位。</p>
        <Link to={route + '&panel=risk'}>判断时的波动能提前提示大额风险吗 →</Link>
      </div>
    </div>
  </section>;
}

export default function Failures({ report: r }: { report: Report }) {
  const { query, change } = useReviewFilters('breadth');
  const sample = validatedChoice(query.get('sample'), names, r.overall ? 'small' : 'large');
  const small = sample === 'small';
  const method = validatedChoice(query.get('rule'), { original: '原规则', trial: '实验' }, 'original');
  const original = method === 'original';
  const s = sample === 'small' ? r.overall?.shorts[original ? 'original' : 'candidate']
    : r.legacy[sample][original ? 'original' : 'v2'];
  function link(symbol: string, day: string) {
    const q = '&q=' + encodeURIComponent(symbol) + '&exact=1&year=' + day.slice(0, 4);
    const dir = '&which=' + (original ? 'original' : 'candidate');
    if (small) return route + '&panel=cases' + q + dir + '&day=' + day;
    if (sample === 'mid') return '?tab=external&method=' + (original ? 'original' : 'fixed') + q;
    return '?tab=bears' + q + dir;
  }
  return <>
    <section className="oos-card">
      <div className="oos-title"><h2>看空判断为什么会失败</h2>
        <div className="oos-controls">
          <select className="field-control" aria-label="错因样本" value={sample} onChange={e => change('sample', e.target.value)}>
            {Object.entries(names).map(([k, name]) => <option key={k} value={k}>{name}</option>)}
          </select>
          <select className="field-control" aria-label="错因模型" value={method} onChange={e => change('rule', e.target.value)}>
            <option value="original">原规则</option>
            <option value="trial">{small ? '等覆盖候选' : '旧实验 · 固定阈值'}</option>
          </select>
        </div>
      </div>
      <span className="oos-subtitle">{small ? '本轮 · 两组行情完整的日期' : '已查看过的历史资料 · 用于解释错误，不能充当新检验'}
        {' · '}20 交易日 · 标准成本</span>
      {!s?.n ? <p>没有完整的看空样本。</p> : <>
        <div className="oos-kpis">
          <div>未下跌<strong>{number(s.miss)} 次</strong><small>看空 {number(s.n)} 次 · {s.days} 日</small></div>
          <div>实际下跌<strong>{rate(s.hits, s.n)}</strong><small>{number(s.hits)} 次命中</small></div>
          <div>做空净盈利<strong>{rate(s.profit, s.n)}</strong><small>{s.hitButLoss} 次跌了仍未盈利</small></div>
          <div>平均净回报<strong>{delta(s.meanPct, '%')}</strong><small>中位数 {delta(s.medianPct, '%')}</small></div>
        </div>
        <div className="oos-split">
          <div className="br-readout">
            <h3>跑输大盘也可能做空亏损</h3>
            <p>未下跌的 {number(s.miss)} 笔中，<b>{number(s.missInRally)} 笔</b>遇到 SPY 上涨（{rate(s.missInRally, s.miss)}），
              其中 {number(s.missButLag)} 笔跑输 SPY 却没有下跌。SPY 上涨期看空命中 {rate(s.groups.spyUp.down, s.groups.spyUp.n)}，
              其余时期为 {rate(s.groups.spyOther.down, s.groups.spyOther.n)}。</p>
            <h3>选股与信号时间各占多少</h3>
            <p>股票池下跌率 {pct(s.context.basePct, 2)}。按每期{small && '每组'}看空次数重加权后为 {pct(s.context.matchedPct, 2)}
              （{delta(s.context.mixPp)}），实际看空命中再相差 <b>{delta(s.context.selectionPp)}</b>。后者是同日选股差额，不能解释为因果。</p>
            <h3>猜对一笔能否抵消猜错一笔</h3>
            <p>判断正确时平均 {delta(s.whenRightPct, '%')}，判断错误时平均 {delta(s.whenWrongPct, '%')}。
              按这组盈亏幅度，收支平衡需要命中 <b>{pct(s.breakevenPct, 2)}</b>。
              表现最差的 {s.context.worstDecile} 笔占全部亏损金额的 {pct(s.context.lossSharePct)}，单笔亏损至少 10% 的比例为 {pct(s.shareOver10)}。</p>
          </div>
          <Accounting stats={s} />
        </div>
      </>}
    </section>
    {!!s?.n && small && <>
      <HoldingRisk report={r} original={original} />
      <Events report={r} original={original} />
    </>}
    {!!s?.n && <section className="oos-card">
      <div className="oos-split">
        <div><h2>哪些条件下更易出错</h2>
          <div className="oos-scroll"><table aria-label="看空分组表现">
            <thead><tr><th>条件</th><th>笔数</th><th>判断日</th><th>命中率</th><th>平均净回报</th></tr></thead>
            <tbody>{Object.entries(slices).map(([k, label]) => {
              const v = s.groups[k];
              return <tr key={k}><th scope="row">{label}</th><td>{number(v.n)}</td><td>{v.dates}</td>
                <td>{rate(v.down, v.n)}</td><td>{delta(v.meanPct, '%')}</td></tr>;
            })}</tbody>
          </table></div>
          <p>前两行使用事后市场涨跌，只解释损益。其余使用判断日数据。相对急跌指 5 日相对 SPY 对数收益低于 −5%。
            条件有交集，小组结果易受个别交易影响，未用于调参。</p>
        </div>
        <div><h2>单笔亏损最大的 6 次</h2>
          <div className="oos-scroll"><table aria-label="空头最大亏损">
            <thead><tr><th>股票</th><th>判断日</th><th>股价</th><th>SPY</th><th>空头净回报</th></tr></thead>
            <tbody>{s.worst.map(w => <tr key={w.symbol + w.signal}>
              <th scope="row"><Link to={link(w.symbol, w.signal)}>{w.symbol} ↗</Link></th>
              <td>{w.signal}</td><td>{delta(w.move, '%', 1)}</td><td>{delta(w.spyMove, '%', 1)}</td><td>{delta(w.net, '%')}</td>
            </tr>)}</tbody>
          </table></div>
          <p>点股票查看当时的记录。极端样本用于复核单笔风险，不代表常态，也未从收益中剔除。</p>
        </div>
      </div>
    </section>}
  </>;
}
