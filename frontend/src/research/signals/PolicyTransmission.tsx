import { Link } from 'react-router';
import { PolicyRates } from './PolicyRates';
import { UtcTime } from '../../shared/display';
import { path } from '../claude/api';
import type { MeetingWindow } from '../claude/contract';
import { radarLink } from './api';
import { signed } from './CycleTable';
import { Original } from './Evidence';
import { selectEvent } from './themeSignals';
import type { Dashboard } from './contract';

function Reading({ window }: { window: MeetingWindow }) {
  const { sameDay: first, afterFive: total } = window;
  if (!total) return <p className="theme-focus">尚未获得完整的后续五期，暂不判断持续性。</p>;
  const ratio = total.twoYearBp / first.twoYearBp;
  const label = Math.abs(first.twoYearBp) < 3 ? '首日变化小于 3 bp，不作方向判断。' :
    ratio >= 1 ? '五期后仍保留首日全部变化。' : ratio < 0 ? '五期后累计变化已反向。' :
      ratio <= .5 ? '五期后保留的首日变化不超过一半。' : '首日变化部分回吐，持续性尚不明确。';
  return <p className="theme-focus"><b>两年期收益率　</b>声明日 {signed(first.twoYearBp)} bp，
    五期后相对原基准累计 {signed(total.twoYearBp)} bp。{label}</p>;
}

function RateColumn({ label, row, start }: { label: string; row: MeetingWindow['sameDay']; start: string }) {
  return <article>
    <h3>{label}</h3>
    <small>{start} 至 {row.through}</small>
    <dl>
      {([['两年期名义', row.twoYearBp], ['十年期名义', row.tenYearBp], ['十年期实际', row.realTenYearBp],
        ['通胀补偿代理', row.compensationBp], ['十年减两年利差', row.spreadBp]] as const).map(([name, value]) =>
        <div key={name}><dt>{name}</dt><dd>{value === null ? '—' : signed(value)}</dd></div>)}
    </dl>
  </article>;
}

export function PolicyTransmission({ data }: { data: Dashboard }) {
  const feed = data.policyPulse;
  const event = selectEvent(data.events, 'fedStatement');
  const dislocation = selectEvent(data.events, 'policySplit');
  const window = feed?.window;
  return <article className="theme-panel">
    <div className="signal-split">
      <h2>议息声明后，利率变化是否延续？</h2>
      <Link to={path + '?focus=policy'} className="signal-link">历次会议与决议 →</Link>
    </div>
    {!feed ? <p>等待 AIHOT 从美联储官方订阅中识别近期议息声明。会议纪要、经济预测和仅有更新时间的条目不作为声明。</p> :
      <>
        <div className="signal-meta">
          <Original url={feed.statementUrl}>FOMC 声明</Original> <UtcTime value={feed.publishedAt} />
          <span>AIHOT · 官方订阅</span>
          {event?.lead.sourceUrl === feed.statementUrl ?
            <Link to={radarLink(event.id)} className="signal-link">正在跟踪 →</Link> : <span>历史对照</span>}
        </div>
        {window ? <>
          <Reading window={window} />
          {dislocation?.lead.policyFunding && dislocation.lead.sourceUrl === feed.statementUrl && <>
            <PolicyRates event={dislocation} />
            <Link className="signal-link" to={radarLink(dislocation.id)}>查看融资分歧与研究记录 →</Link>
          </>}
          <div className="cycle-review balance-review">
            <div className="signal-split"><h3>收益率变动 · bp</h3>
              <small>声明日后连续配对 {feed.intervals} / 5 期</small>
            </div>
            <div className="cycle-metrics">
              <RateColumn label="声明当日" row={window.sameDay} start={window.baseDate} />
              {window.followingFive && <RateColumn label="随后五期" row={window.followingFive} start={window.statementDate} />}
              {window.afterFive && <RateColumn label="整个窗口" row={window.afterFive} start={window.baseDate} />}
            </div>
            <small>整个窗口包含声明当日和随后五期。通胀补偿代理为名义减实际，包含风险及流动性溢价。</small>
          </div>
          {window.afterFive && window.afterFive.realTenYearBp != null && <p>
            <b>观察方向　</b>{window.afterFive.realTenYearBp > 0 ?
              '全窗实际利率上行。核对远期盈利占比较高的公司能否用现金流增长抵消折现压力。' :
              window.afterFive.realTenYearBp < 0 ?
                '全窗实际利率下行。若盈利预期同时企稳，可核对利率敏感公司的现金流和估值变化。' :
                '全窗实际利率持平。核对长端名义变化是否主要来自通胀补偿代理。'}
          </p>}
        </> : <p>等待声明日和上一观测日的同日名义与实际利率。缺数时不以其他日期替代。</p>}
        <div className="signal-meta">
          <Original url={feed.treasuryUrl}>财政部名义收益率</Original>
          <Original url={feed.tipsUrl}>财政部实际收益率</Original>
        </div>
      </>}
    <small>只计纽约已结束日期的日频观测，按本机缓存回看。当天还可能有经济数据、财政融资等影响，不能据此计算政策意外或推断声明造成了市场变化。</small>
  </article>;
}
