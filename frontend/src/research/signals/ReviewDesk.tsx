import { DemandComparison } from './DemandComparison';
import { LoadContributions } from './LoadContributions';
import { Link, useSearchParams } from 'react-router';
import { ReportLinks } from './ReportLinks';
import { UtcTime } from '../../shared/display';
import { radarLink, radarPath } from './api';
import type { Dashboard, Verification } from './contract';
import { Original } from './Evidence';
import './review.css';

const filters = { all: '全部问题', waiting: '待核对', challenge: '出现反证', support: '符合假设', mixed: '未确认', missing: '缺少数据' };

function Step({ step, data }: { step: Verification; data: Dashboard }) {
  const feed = data.feeds.find(f => f.key === step.feed);
  const check = step.check;
  const target = step.targetAt && Date.parse(step.targetAt);
  const before = target && target > Date.parse(data.now);
  const label = check && ['chips1', 'chips5', 'chipRates5', 'chipStrength2'].includes(step.kind) ? '市场对照' :
    check && step.kind.startsWith('rotationMonth') ? '月度背景' : filters[step.state];
  return <li>
    <span data-status={step.state}>{label}</span>
    <div>
      <b>{step.question}</b>
      {check ? <>
        <p>{check.text}</p>
        <ReportLinks pair={check.reportPair} />
        {check.demandWindows && <DemandComparison windows={check.demandWindows} />}
        {check.pairedLoad && <LoadContributions data={check.pairedLoad} />}
        <div className="signal-meta">
          <Original url={check.sourceUrl}>{check.source}</Original>
          <span>对应 {['grid', 'weather', 'dom'].includes(step.feed) || !step.feed ?
            <UtcTime value={check.through} /> : check.through.slice(0, 10)}</span>
          <span>归档 <UtcTime value={check.recordedAt} /></span>
        </div>
      </> : step.state === 'missing' ? <p>观测已超出本地保留窗口，无法确认。没有按反证计入。</p> :
        <div className="signal-meta">
          {step.targetAt && <span>{before ? '目标时点' : '待补齐目标观测'} · {step.feed === 'grid' ?
            <UtcTime value={step.targetAt} /> : step.targetAt.slice(0, 10)}</span>}
          {feed && <Link className="signal-link" to={radarPath + '?view=feeds'}>{feed.name} ↗</Link>}
          {feed?.checkedAt && <span>最近检查 <UtcTime value={feed.checkedAt} /></span>}
          {!data.demo && (!data.enabled || data.policy.paused) && <span>自动复核已暂停</span>}
        </div>}
    </div>
  </li>;
}

export function ReviewDesk({ data }: { data: Dashboard }) {
  const [params, setParams] = useSearchParams();
  const chosen = params.get('state');
  const filter = chosen && Object.hasOwn(filters, chosen) ? chosen : 'all';
  const target = params.get('track');
  const tracking = data.tracking;
  if (!tracking) return <p className="signal-note">复核清单暂不可用，请核对本机服务版本。</p>;
  const items = tracking.items.filter(item => !target || item.id === target);
  const steps = items.flatMap(item => item.steps);
  const visible = items.map(item => ({
    ...item, steps: item.steps.filter(s => filter === 'all' || s.state === filter),
  })).filter(item => item.steps.length);
  return <div className="review-desk">
    <div className="signal-split">
      <h2>{target ? '原预警的复核进度' : '事件发生后，哪些判断经受住了核对？'}</h2>
      {target && <Link className="signal-link" to={radarPath + '?view=review'}>查看全部预警 →</Link>}
    </div>
    <p>近 180 天内登记的预警按问题跟踪。原预警到期后仍可复核。按原观测时间核对，部分结果可能在系统发现前已公开。问题可能共享同一证据，数量不代表独立样本或投资胜率。</p>
    {(tracking.truncated || tracking.excluded > 0) && <p className="signal-note">
      {tracking.truncated && '只跟踪最近 400 条符合条件的预警。'}
      {tracking.excluded > 0 && <>有 {tracking.excluded} 条归档异常，已排除。</>}
    </p>}
    <nav aria-label="复核结果筛选">
      {Object.entries(filters).map(([key, name]) => <button type="button" key={key} aria-pressed={filter === key}
        onClick={() => setParams({ view: 'review', state: key, ...(target ? { track: target } : {}) }, { preventScrollReset: true })}>
        {name} <strong>{key === 'all' ? steps.length : steps.filter(s => s.state === key).length}</strong>
      </button>)}
    </nav>
    {!visible.length && <div className="signal-note">{target && !items.length ?
      '该预警已超出跟踪范围、被撤回或没有预设核对条件。' : '目前没有符合筛选条件的问题。'}</div>}
    {visible.map(item => <article key={item.id}>
      <header>
        <div className="signal-split">
          <h3>{item.title}</h3>
          <Link className="signal-link" to={radarLink(item.id)}>原预警与证据 →</Link>
        </div>
        <div className="signal-meta">
          <span>{item.symbols.join(' · ')}</span>
          <span>发现于 <UtcTime value={item.openedAt} /></span>
          {item.closed && <span>原预警已结束</span>}
        </div>
      </header>
      <ul>{item.steps.map(step => <Step data={data} key={step.kind} step={step} />)}</ul>
    </article>)}
    <small>目标时点表示需要核对的观测期。来源发布、额度和采集节奏会影响到达时间。这里只核对预先定义的指标，未自动判定整篇模型报告的对错。</small>
  </div>;
}
