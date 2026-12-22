import { Link } from 'react-router';
import { ReleaseChecks } from './ReleaseChecks';
import { path as researchPath } from '../claude/api';
import { Activity } from 'lucide-react';
import { UtcTime } from '../../shared/display';
import { FundingCheck, Original } from './Evidence';
import { MatchedForecast } from './MatchedForecast';
import { WeekSensitivity } from './WeekSensitivity';
import { RegionPanel } from './RegionPanel';
import { GridReadings } from './GridReadings';
import { EarlyStudy } from './EarlyStudy';
import { leadHours } from './cadence';
import type { Dashboard, GridReplay, LoadSignal, Outlook, Policy, RateWatch, WeatherCheck } from './contract';

export const loadStates = { stale: '观测滞后', incomplete: '缺少对照', normal: '在阈值内', watch: '早期偏离', persistent: '持续偏离' };

export function pct(n: number | null) {
  return n === null ? '—' : (n > 0 ? '+' : '') + n.toFixed(2) + '%';
}

function WeatherPeriods({ check }: { check: WeatherCheck }) {
  const c = check.context;
  if (!c) return null;
  const refs = c.weeks.filter(r => r.demandMWh !== null);
  const conflict = c.dailyPct !== null && c.weeklyPct !== null && c.dailyPct * c.weeklyPct < 0;
  const degrees = (value: number) => (value > 0 ? '+' : '') + value.toFixed(2) + '°C';
  const periods = [c.current, c.yesterday, ...c.weeks];
  return <section aria-label="同一时段的负荷与气温" className="weather-periods">
    <strong>{conflict ? '前日与同星期对照方向相反' : '负荷与气温 · 同一时段对照'}</strong>
    <table>
      <thead><tr><th scope="col">对照</th><th scope="col">用电变化</th><th scope="col">气温偏离变化</th></tr></thead>
      <tbody>
        <tr><th scope="row">前日同期</th><td>{pct(c.dailyPct)}</td><td>{degrees(check.medianC)}</td></tr>
        <tr><th scope="row">同星期 · {refs.length} 周</th><td>{pct(c.weeklyPct)}</td>
          <td>{c.weeklyDepartureC == null ? '同期气温不足' : degrees(c.weeklyDepartureC)}</td></tr>
      </tbody>
    </table>
    {c.weeklyDepartureC == null ? <p>同星期用电对照中有 {c.pairedWeeks} 周具备至少三站气温。前日气温变化不能解释与历史周的差异。</p> :
      <p>用电与气温均取纽约当地同一时段。气温先按站点比较各周偏离程度的中位数，再取 {c.commonStations.length} 站变化中位数。</p>}
    {periods.some(row => row.repeated) && <p>部分时段有相邻用电读数相同，变化仅供核对。</p>}
    <details>
      <summary>查看各时段电量与测站覆盖</summary>
      <table>
        <thead><tr><th scope="col">截止时点 UTC</th><th scope="col">电量 MWh</th><th scope="col">完整站点</th></tr></thead>
        <tbody>{periods.map(row => <tr key={row.through}>
          <th scope="row">{row.through.slice(0, 16).replace('T', ' ')}</th>
          <td>{row.demandMWh?.toLocaleString('zh-CN') ?? '缺数据'}{row.repeated && ' *'}</td>
          <td>{row.stationCount}</td>
        </tr>)}</tbody>
      </table>
      <p>星号标记相邻读数相同的窗口。至少需要三个有效历史周，且本期及所有有效历史周须有相同的三个或以上测站。只用已经采集的记录。</p>
      {c.archivedFrom && <small>本机气温记录起点 <UtcTime value={c.archivedFrom} /></small>}
    </details>
  </section>;
}

function TemperaturePanel({ check, demo }: { check: WeatherCheck; demo: boolean }) {
  const title = { milder: '至少三站更温和', stronger: '至少三站偏离温和基准更远', mixed: '未见一致变化' }[check.state];
  return <section className="signal-weather" aria-label="气温核对">
    <div className="signal-split">
      <h3>气温核对 · {title}</h3>
      {demo ? <span>模拟气温</span> : <Original url={check.sourceUrl}>NOAA · METAR</Original>}
    </div>
    <WeatherPeriods check={check} />
    <p>截至 <UtcTime value={check.through} /> 的 {check.hours} 小时，与前一天当地同一时段相比，
      气温距 18.3°C 的平均绝对偏差变化中位数为 {check.medianC > 0 ? '+' : ''}{check.medianC.toFixed(1)}°C。</p>
    <table>
      <thead><tr><th>站点</th><th>前日同期</th><th>本期均温</th><th>偏差变化</th></tr></thead>
      <tbody>{check.stations.map(s => <tr key={s.station}>
        <th scope="row">{s.name} <small>{s.station}</small></th>
        <td>{s.previousC.toFixed(1)}°C</td><td>{s.currentC.toFixed(1)}°C</td>
        <td>{s.departureChangeC > 0 ? '+' : ''}{s.departureChangeC.toFixed(1)}°C</td>
      </tr>)}</tbody>
    </table>
    <p>负值表示更接近温和基准。至少三站同向变化达到 2°C 才提示。机场观测未按用电量加权，不能衡量日前气温预测误差，也不能据此判断算力需求。</p>
  </section>;
}

export function GridMonitor({ quality, pairs, sensitivity, grid, demo, replay, weather, cadence, outlook, regional, demand }: {
  quality?: Dashboard['gridQuality'];
  pairs?: Dashboard['events'][number]['partialForecast'];
  sensitivity?: Dashboard['events'][number]['sensitivity'];
  demand: Dashboard['demand'];
  regional: Dashboard['regional'];
  outlook: Outlook[]; cadence: Policy['gridHours']; grid: LoadSignal | null; demo: boolean; replay: GridReplay | null; weather: WeatherCheck | null;
}) {
  if (!grid) return <p className="signal-empty">尚无 PJM 用电观测。完成首轮 EIA 采集后将显示预测偏差。</p>;
  return <section className="signal-grid">
    <div className="signal-split">
      <h2><Activity size={18} aria-hidden />PJM 区域用电 · {loadStates[grid.state]}</h2>
      <div className="signal-meta">
        {!demo && <Original url={grid.sourceUrl}>EIA-930</Original>}
        截至 <UtcTime value={grid.through} />
      </div>
    </div>
    <p className="signal-caption">对比日前预测和过去四周相同星期、当地时段的用电量。区域总量无法单独证明 AI 算力变化。</p>
    {quality && <GridReadings quality={quality} />}
    {demand && <div className="signal-demand">
      <h3>实测用电与历史同期 · {demand.direction === 'flat' ? '未见持续偏离' : demand.direction === 'high' ? '偏高' : '偏低'}</h3>
      <p>近六小时有 {demand.missingForecast.length} 个时段缺少日前预测。无法判断整段是否超出预期。</p>
      {demand.previousDayPct != null && <p><strong>六小时实测较前一天 {pct(demand.previousDayPct)} ·
        较历史同期 {pct(demand.windows[1].changePct)}</strong>　前一天的窗口与气温对照一致。历史同期仅比较同一星期和当地时段。</p>}
      <div className="signal-windows">{demand.windows.map(w => <article key={w.hours} data-direction={w.direction}>
        <div className="signal-split"><b>{w.hours} 小时</b><strong>{pct(w.changePct)}</strong></div>
        <dl>
          <div><dt>实测电量</dt><dd>{w.actualMWh.toLocaleString()} MWh</dd></div>
          <div><dt>同期中位数</dt><dd>{w.usualMWh.toLocaleString()} MWh</dd></div>
          <div><dt>同向偏离</dt><dd>{w.aligned} / {w.hours} 小时</dd></div>
          <div><dt>筛选门槛</dt><dd>{w.thresholdPct.toFixed(2)}%</dd></div>
          <div><dt>有效对照</dt><dd>{w.weeks} / 4 周</dd></div>
        </dl>
      </article>)}</div>
      {pairs && <MatchedForecast data={pairs} />}
      {sensitivity && <WeekSensitivity study={sensitivity} />}
      <details><summary>核对缺失时段与实测规则</summary>
        <p>缺少预测的截止时间</p>
        <ul>{demand.missingForecast.map(t => <li key={t}><UtcTime value={t} /></li>)}</ul>
        <p>3 和 6 小时实测须同向偏离同期中位数至少 10%，历史波动较大时提高门槛。
          至少四分之三的小时分别同向偏离 5%。预测补齐后复核原窗口，不用早一小时的预测填补缺口。</p>
      </details>
    </div>}
    <div className="signal-windows">
      {grid.windows.map(w => <article key={w.hours} data-direction={w.direction}>
        <div className="signal-split"><b>{w.hours} 小时</b><strong>{pct(w.surprisePct)}</strong></div>
        <div className="signal-gauge" aria-hidden="true"><i style={{
          width: Math.min(50, Math.abs(w.surprisePct) * 5) + '%',
          left: (w.surprisePct >= 0 ? 50 : Math.max(0, 50 + w.surprisePct * 5)) + '%',
        }} /></div>
        <dl>
          <div><dt>实际电量</dt><dd>{w.demandMWh.toLocaleString()} MWh</dd></div>
          <div><dt>日前预测</dt><dd>{w.forecastMWh.toLocaleString()} MWh</dd></div>
          <div><dt>较同期中位数</dt><dd>{pct(w.sameWeekdayPct)}</dd></div>
          <div><dt>历史预测偏差</dt><dd>{pct(w.baselinePct)}</dd></div>
          <div><dt>偏差变化门槛</dt><dd>{w.thresholdPp?.toFixed(2) ?? '—'} 个百分点</dd></div>
          <div><dt>有效对照</dt><dd>{w.weeks} / 4 周</dd></div>
        </dl>
      </article>)}
    </div>
    <details><summary>什么时候会触发预警？</summary>
      <p>实际与预测的偏差至少为 3%，且至少四分之三的时段向同一方向偏离 2% 或以上。再扣除往常的预测偏差，核对是否越过波动门槛。</p>
      <p>3 小时和 6 小时的基础门槛分别为 5 和 4 个百分点。历史误差波动更大时，门槛提高到中位绝对偏差的 4.4478 倍。3 小时先预警，两个窗口同向且有 24 小时对照时升级。每个窗口需要至少 3 周有效对照，超过 5 小时未更新暂停研判。</p>
      <p>连续两个独立的 3 小时窗口回到阈值内后，标记为恢复。相邻两次采集相隔不超过 12 小时时，可补录期间已经结束的异常。补录只进入历史记录和未读列表。</p>
      <p>这些是筛选规则。短期负荷还受气温、节假日、工业错峰和故障影响。偏差条以零为中心，左右各显示至 10%。</p>
    </details>
    <RegionPanel row={regional} />
    <UpcomingLoad outlook={outlook} demo={demo} />
    {weather ? <TemperaturePanel check={weather} demo={demo} /> : !demo && <p className="signal-caption">
      气温核对仅在负荷异常且有可用额度时采集。当前窗口暂无三个站点的完整配对记录。
    </p>}
    {replay && <History replay={replay} cadence={cadence} />}
  </section>;
}

const states: Record<string, string> = {
  conditional: '按异常触发', ok: '正常', unchanged: '未变化', disabled: '已关闭', regressed: '时间倒退',
  empty: '待首采', unavailable: '暂不可用', failed: '采集失败', stale: '数据滞后',
  limited: '限流中', refreshing: '采集中', incomplete: '缺少对照', superseded: '已替换',
};

function SubscriptionStatus({ data }: { data: Dashboard }) {
  const { enabled, aihotEnabled, demo, usage, policy } = data;
  if (demo) return null;
  if (!enabled || !aihotEnabled) return <p>当前未采集官方订阅，历史记录仍可查看。请在
    <Link className="signal-link" to="/settings?section=features">系统设置 → 功能开关</Link>开启主动预警和 AIHOT 官方订阅。</p>;
  const feeds = data.feeds.filter(feed => feed.group === 'aihot');
  const checked = feeds.filter(feed => feed.checkedAt).length;
  const failures = feeds.filter(feed => feed.state === 'failed' || feed.state === 'limited').length;
  const pending = feeds.length - checked;
  const blocked = policy.paused ? '主动预警已暂停，暂不采集新标题。' :
    !policy.dailyRequests ? '当前仅使用本机缓存，自动请求上限为零。' :
    usage?.remainingRequests === 0 ? '今日自动采集可用额度已用完，UTC 零点后重新分配。' :
    usage?.plan?.released === 0 && usage.plan.nextRelease ?
      <>等待下一批额度，预计 <UtcTime value={usage.plan.nextRelease} /> 开放。</> : null;
  return <div className="signal-subscriptions" role="group" aria-label="AIHOT 采集进度">
    <div className="signal-meta">
      <b>已检查 {checked}/{feeds.length} 个来源</b>
      {usage && <span>今日剩余自动请求 {usage.remainingRequests} 次</span>}
    </div>
    {pending > 0 && <p>{pending} 个来源待首次检查。官方订阅与市场数据共用主动预警的采集额度。</p>}
    {failures > 0 && <p>{failures} 个来源检查失败或被限流，可在采集状态中核对下次检查时间。</p>}
    {blocked && <p>{blocked}</p>}
    <div className="signal-meta">
      <Link className="signal-link" to="?view=controls">查看采集预算</Link>
      <Link className="signal-link" to="/intelligence/news?source=aihot">查看 AIHOT 新闻档案</Link>
    </div>
  </div>;
}

export function FeedStatus({ data }: { data: Dashboard }) {
  const sources = Object.fromEntries(data.feeds.map(f => [f.key, f.name]));
  return <div className="signal-feeds">
    <section>
      <ReleaseChecks rows={data.releases} />
      <h2 id="aihot-feeds">AIHOT · 官方订阅</h2>
      <SubscriptionStatus data={data} />
      <p className="signal-caption">标题仅用于本地筛选。英伟达季报若附完整表格，可在本机核对后提取数值。只有达到重点条件的公开数据才会进入模型队列。</p>
      {!data.headlines.length && (data.demo || data.aihotEnabled) && <p className="signal-caption">暂无已验证标题</p>}
      {data.headlines.map(item => <article key={item.source + item.url}>
        <Original url={item.url}>{item.title}</Original>
        <div className="signal-meta">{sources[item.source]} · {item.updatedOnly ? '更新' : '发布'} <UtcTime value={item.at} /></div>
      </article>)}
    </section>
    <section>
      {data.rateWatch && <YieldMonitor rates={data.rateWatch} />}
      {data.funding && <FundingCheck funding={data.funding} />}
      <h2>采集状态</h2>
      {data.grid && <Link className="signal-link" to="?view=grid">查看 PJM 区域用电原始对照 →</Link>}
      <p className="signal-caption">利率、准备金与期货持仓按纽约时间安排检查。实际获取时间受发布延迟、限流和可用额度影响。</p>
      {[...data.feeds].sort((a, b) => Number(b.group === 'public') - Number(a.group === 'public')
        || Number(a.group === 'grid') - Number(b.group === 'grid')).map(f => <article key={f.key}>
        <div className="signal-split"><b>{f.name}</b><span>{states[f.state] ?? f.state}{f.items === null ? '' : ' · ' + f.items + ' 条'}</span></div>
        <div className="signal-meta">上次检查 <UtcTime value={f.checkedAt} /></div>
        {f.release && <div className="signal-meta">
          {f.release.series && f.release.series + ' · '}{f.release.periodEnd} 期末 · {Date.parse(f.release.plannedAt) <= Date.parse(data.now) ? '计划时间已到，待核对新数据' : '预计公布'}
          <UtcTime value={f.release.plannedAt} />
          <Original url={f.key === 'fred' ? (f.release.series === '就业报告'
            ? 'https://www.bls.gov/schedule/news_release/empsit.htm'
            : 'https://www.bls.gov/schedule/news_release/cpi.htm') : f.key === 'tic'
            ? 'https://home.treasury.gov/data/treasury-international-capital-tic-system/release-dates-of-tic-data'
            : 'https://www.federalreserve.gov/releases/z1/'}>官方日历</Original>
        </div>}
        {f.dueAt && <div className="signal-meta">最早下次 <UtcTime value={f.dueAt} /></div>}
      </article>)}
    </section>
  </div>;
}

function History({ replay, cadence }: { replay: GridReplay; cadence: Policy['gridHours'] }) {
  const next = { normal: '恢复正常', continued: '同向偏离', reversed: '反向偏离', pending: '待观察', missing: '缺数' };
  const region = { concentrated: '分区更突出', broad: '多地同向', opposite: '分区反向', unclear: '差异不明显' };
  const range = (Date.parse(replay.through) - Date.parse(replay.fromAt)) / 3_600_000 + 1;
  return <section className="signal-replay">
    <div className="signal-split">
      <h2>历史偏差复盘</h2>
      <div className="signal-meta">{replay.fromAt.slice(0, 10)} 至 {replay.through.slice(0, 10)} · UTC</div>
    </div>
    <p>{replay.validHours} 个有效小时中，{replay.triggeredHours} 个小时越过门槛，合并为 {replay.episodes.length} 段。
      {replay.missingHours > 0 && '另有 ' + replay.missingHours + ' 小时缺少对照。'}</p>
    <EarlyStudy key={cadence} replay={replay} cadence={cadence} />
    <div className="signal-rail" aria-hidden>
      {replay.episodes.map(e => <span key={e.startAt} data-side={e.direction}
        style={{ left: (Date.parse(e.startAt) - Date.parse(replay.fromAt)) / 36_000 / range + '%', width: e.hours * 100 / range + '%' }} />)}
    </div>
    <div className="signal-split signal-meta"><span>蓝色低于预测 · 橙色高于预测</span>
      <span>Dominion 分区截至 <UtcTime value={replay.regionalThrough} /></span></div>
    {[...replay.episodes].reverse().map(e => <article key={e.startAt}>
      <div className="signal-split">
        <strong><UtcTime value={e.startAt} /> · {e.hours} 个触发小时</strong>
        <span>次日同刻 · {next[e.nextDay]}</span>
      </div>
      <p>3 小时偏差峰值 {pct(e.peakPct)}，{e.sustainedAt ? leadHours(e) === 0 ? '首次触发时已经达到重点门槛。' :
        <>{leadHours(e)} 小时后升级为重点 · <UtcTime value={e.sustainedAt} />。</> : '段内未见升级。'}</p>
      {e.regional ? <div className="signal-comparison">
        <b>{region[e.regional.state]}</b>
        <span>首次触发时，Dominion 用电较前 {e.regional.weeks} 周同期中位数 {pct(e.regional.domPct)}，
          PJM 其余地区 {pct(e.regional.restPct)}，相差 {e.regional.spreadPp.toFixed(2)} 个百分点。</span>
      </div> : <div className="signal-meta">分区数据未到齐或同期对照不足。</div>}
    </article>)}
    <details><summary>分区能说明什么？</summary>
      <p>用 PJM 总量减去 Dominion，比较两地在首个触发窗口相对自身历史的变化。与负荷信号同向变化至少 3%，且超出其余地区至少 3 个百分点，标为分区更突出。两地同向超过 3% 时优先排查天气等共同因素。</p>
      <p>分区比较的是各自历史中位数，主信号比较的是日前预测，两者可能方向不同。Dominion 也包含住宅和工业负荷，分区变化无法识别数据中心客户。</p>
      <p>根据目前可得的修订数据逐小时回放，未模拟当时的发布延迟和实际采集频率。仅统计连续偏离与次日状态，不能据此估算交易胜率。<Original url="https://www.eia.gov/electricity/930-content/about.html">EIA 统计说明</Original></p>
    </details>
  </section>;
}

function UpcomingLoad({ outlook, demo }: { outlook: Outlook[]; demo: boolean }) {
  if (!outlook.length) return <p className="signal-caption">
    暂无可比的未来三小时日前预测。只用同次 EIA 采集内已发布的数据，缺失时不推断用电方向。
  </p>;
  return <section className="signal-outlook" aria-label="日前用电预测">
    <div className="signal-split">
      <h3>未来用电 · 日前预测</h3>
      <span className="signal-meta">{demo ? '模拟预测' : '采集于'} <UtcTime value={outlook[0].capturedAt} /></span>
    </div>
    <p>以下时段尚未开始，预测偏离仅作观察。实际用电到齐后，单独复核已触发的预警。</p>
    {outlook.map(row => {
      const start = new Date(Date.parse(row.endAt) - 3 * 3_600_000).toISOString();
      const label = { low: '预测偏低', high: '预测偏高', flat: '未触发' }[row.direction];
      return <div className="outlook-row" key={row.endAt}>
        <div>
          <strong>{start.slice(5, 10)} {start.slice(11, 16)}–{row.endAt.slice(11, 16) === '00:00' ? '24:00' : row.endAt.slice(11, 16)} UTC</strong>
          <span>{row.forecastMWh.toLocaleString()} MWh</span>
        </div>
        <div>
          <strong data-side={row.direction}>{label} · {pct(row.changePct)}</strong>
          <span>前 {row.weeks} 周同期预测中位数 {row.usualForecastMWh.toLocaleString()} MWh</span>
        </div>
      </div>;
    })}
    <details>
      <summary>预测异常怎么核对？</summary>
      <p>按 UTC 每三小时分段，对照前四周相同纽约当地时段。至少三周同时有预测和实测才纳入。总量偏差至少 10%，且不低于同期预测偏差中位绝对离差的 4.4478 倍，三个小时也都要同向偏离至少 5%。</p>
      <p>按时段起点的纽约日期，每天只登记第一条达到门槛的预测。届时用实际总量对照历史实测中位数，核对原方向与总量门槛。天气、假期和停工都可能改变预计用电。单靠预测无法判断算力需求。</p>
    </details>
  </section>;
}

function YieldMonitor({ rates }: { rates: RateWatch }) {
  const signals = { nominal: '名义利率达到重点门槛', offsetWatch: '实际利率出现抵消变化', offsetPriority: '实际利率达到重点门槛' };
  const quality = {
    unavailable: '等待有效的名义曲线',
    incomplete: '对照窗口不完整或尚未通过校验',
    unpaired: '等待同日配对，暂停分解',
    paired: '当前未触发利率预警',
  };
  const changes = [
    ['名义利率', rates.nominalBp], ['实际利率', rates.realBp], ['通胀补偿代理', rates.compensationBp],
  ] as const;
  return <section className="signal-yields" aria-label="美债观测对照">
    <h3>10 年期美债 · {rates.trigger ? signals[rates.trigger] : quality[rates.state]}</h3>
    <p>最新观测　名义 {rates.nominalDate ?? '暂无'} · 实际 {rates.realDate ?? '暂无'}</p>
    {rates.start && <>
      <p>{rates.start} 至 {rates.nominalDate} · 5 个观测间隔</p>
      <dl>{changes.map(([label, value]) => <div key={label}>
        <dt>{label}</dt><dd>{value == null ? '—' : (value > 0 ? '+' : '') + value.toFixed(1) + ' bp'}</dd>
      </div>)}</dl>
      {rates.trigger && rates.state !== 'paired' && <p>{quality[rates.state]}，名义曲线仍单独检查。</p>}
    </>}
    <details>
      <summary>利率变化何时提醒？</summary>
      <p>名义变动绝对值达到 15 bp，进入重点筛选。若名义变动不足 15 bp，实际变动达到 15 bp，且通胀补偿代理反向变化至少 10 bp，先提示观察。实际变动达到 20 bp 升为重点。仅核对跨度不超过 12 天的合格窗口。</p>
      <p>同日名义减实际得到的通胀补偿代理也包含风险与流动性溢价。采集成功只表示信源可读，最新观测日期可能早于采集日期。</p>
      <Link className="signal-link" to={researchPath + '?focus=curve'}>核对名义曲线 →</Link>
      {'　'}<Link className="signal-link" to={researchPath + '?focus=realRates'}>核对配对观测 →</Link>
    </details>
  </section>;
}
