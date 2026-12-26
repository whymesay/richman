import { lazy, Suspense } from 'react';
import type { ReactNode } from 'react';
import { Link, useSearchParams } from 'react-router';
import { Download, Equal, FileCheck2 } from 'lucide-react';
import { downloadCsv } from '../../../research/downloadCsv';
import { ReturnChart } from '../EquityCurve';
import { coverageLabels, delta, number, pct, rate, validatedChoice } from '../model';
import { useReviewFilters } from '../useReviewFilters';
import { boundText, costs, range, route } from './model';
import type { Interval } from './model';
import { additional, directionPairs, methodKeys, replicationBooks, replicationMethods, stableYears, terms, trialKeys } from './replication';
import type { Fund, ReplicationReport, ReplicationRow, Trial } from './replication';
import raw from '../data/replication/overview.json?raw';
import diagnostics from '../data/volatility/exposure.json?raw';

const r: ReplicationReport = JSON.parse(raw);
const limit: {
  symbol: string; signal: string; missingDays: string; names: number; maxPeriodPct: number; maxNetPct: number;
  funds: Record<string, { netPct: number; grossRequiredPct: number }>;
} = JSON.parse(diagnostics).limit;
const base = route + '&panel=replication';
const labels = { bear: '看空', bull: '看多', all: '多空合计' };
const methods = replicationMethods;
const palette = ['var(--accent-ink)', 'var(--muted)', 'var(--down)', 'var(--line-blue)', 'var(--warn)', 'var(--up)'];
const scenarios = {
  base: '买卖各 10 基点，借券年费 3%', zero: '不计买卖和借券成本，计入股息', stress: '买卖各 20 基点，借券年费 6%',
};
const industryReasons = { ...coverageLabels, missingAnchor: '缺少期末可比价', mismatchedAnchor: '申报隐含价与日线偏差超过 2%' };
const Cases = lazy(async () => {
  const archives = import.meta.glob<string>('../data/replication/shorts-*.json', { query: '?raw', import: 'default' });
  const [{ default: Table }, files] = await Promise.all([
    import('./ReplicationCases'), Promise.all(Object.values(archives).map(load => load())),
  ]);
  const rows = files.flatMap(contents => JSON.parse(contents) as ReplicationRow[]);
  return { default: () => <Table data={rows} report={r} /> };
});
const Waiting = lazy(() => import('./ReplicationWaiting'));

function quotas() {
  downloadCsv('iwm-quotas', ['判断日', '样本组', '合格数',
    ...methodKeys.flatMap(k => ['看空', '看多', '中性'].map(s => methods[k] + s))],
  r.cover.quotas.map(q => [q.day, q.group, q.n, ...methodKeys.flatMap(k => q[k])]));
}

function Coverage() {
  const { cover: c, bounds: b } = r;
  return <section className="oos-card">
    <div className="oos-title">
      <h2>三种规则在相同股票上比较</h2>
      <button type="button" className="text-link br-icon" onClick={quotas}><Download size={14} aria-hidden />
        导出 {c.quotas.length} 组数量对照</button>
    </div>
    <div className="br-check">
      <Equal size={22} aria-hidden />
      <div><b>各 {number(b.original.bear.n)} 次看空</b>
        <span>覆盖 {pct(100 * b.original.bear.n / c.eligible, 2)} · {r.allDays} 期 × 2 组逐组一致</span></div>
      <div><b>各 {number(b.original.bull.n)} 次看多</b>
        <span>其余 {number(c.eligible - b.original.all.n)} 条中性</span></div>
      <div><b>{number(c.eligible)} 个合格窗口</b>
        <span>占 {number(c.planned)} 个已披露持仓窗口的 {rate(c.eligible, c.planned)}</span></div>
    </div>
    <div className="oos-split">
      <div className="oos-scroll"><table aria-label="IWM 样本全部命中率">
        <thead><tr><th>全部日期</th>{methodKeys.map(k => <th key={k}>{methods[k]}</th>)}</tr></thead>
        <tbody>{(Object.keys(labels) as (keyof typeof labels)[]).map(side =>
          <tr key={side}><th scope="row">{labels[side]}</th>{methodKeys.map(k => {
            const v = b[k][side];
            return <td key={k}><b>{boundText(v)}</b><small>{number(v.hits)} / {number(v.n)}
              {v.unknown > 0 && ' · 未知 ' + v.unknown}</small></td>;
          })}</tr>)}
          <tr><th scope="row">看空公司数</th>{methodKeys.map(k => <td key={k}>{r.breadth[k]}</td>)}</tr>
        </tbody>
      </table></div>
      <div className="oos-change">
        <h3>本轮复核回答什么</h3>
        <p>固定候选沿用小盘股主检验的 8 项因子。年度模型增加 4 项因子与原规则方向票，只在旧大盘股中逐年估计权重。两者都保留每期的多空名额。</p>
        <div><Link to={base + '&view=cases'}>核对三种看空判断与持仓原文 →</Link></div>
        <div><Link to={base + '&view=waiting'}>另看 {r.forward.n} 家待验证判断 →</Link></div>
      </div>
    </div>
    <p>从 2020-01-02 起，每 20 个交易日判断一次。按次日开盘至第 20 日收盘的严格涨跌计分，平盘不算命中。
      同等次数仍可能集中在更少的公司。按原规则比较，不根据检验结果选择赢家。</p>
    {r.diagnosticOnly && <div className="br-warning" role="note">
      <b>有 {c.missing} 笔缺价，整轮不通过。</b> 上表给出把未知全部判错与全部判对的界限。
      以下指标仅供诊断，排除了有缺口的 {r.gapDates.length} 个日期和对应基准，两组共同保留 {c.completeDates} 期。
      <Link to={base + '&view=cases&side=any&result=missing'}>核对缺价记录</Link>
      <details>
        <summary>缺口能否逆转结论 · {limit.symbol} 空头收益上界</summary>
        <p>{limit.signal} 判断后，{limit.symbol} 在 {limit.missingDays} 的成交量为零，日线无效。固定候选当期有 {limit.names} 笔多空判断。
          即使假设该股归零且不支付股息，单笔毛收益达到 100%，其他判断和标准成本照计，该期最多
          {delta(limit.maxPeriodPct, '%')}，全 {r.allDays} 期复利上限 {delta(limit.maxNetPct, '%')}。这只能说明上界，原结果仍缺价。</p>
        <div className="oos-scroll"><table aria-label="整期恢复后的理论上界">
          <thead><tr><th>同窗 ETF</th><th>完整同期累计</th><th>追平所需单笔毛收益</th></tr></thead>
          <tbody>{Object.entries(limit.funds).map(([k, v]) => <tr key={k}><th scope="row">{k.toUpperCase()}</th>
            <td>{delta(v.netPct, '%')}</td><td>{pct(v.grossRequiredPct, 2)}</td></tr>)}</tbody>
        </table></div>
      </details>
    </div>}
  </section>;
}

function cell(value?: Interval) {
  return value ? <><b>{delta(value.point)}</b><small>{range(value)}</small></> : '—';
}

function Paired() {
  const { all, intervals } = r;
  return <section className="oos-card">
    <div className="oos-title"><h2>能否稳定提高命中率</h2><span>{all.dates} 个完整日期 · 共 {number(all.down)} 次实际下跌</span></div>
    <div className="oos-split">
      <div className="oos-scroll"><table aria-label="IWM 方向配对区间">
        <thead><tr><th>差值及 97.5% 区间</th><th>固定候选</th><th>年度模型</th></tr></thead>
        <tbody>{(Object.keys(directionPairs) as (keyof typeof directionPairs)[]).map(key =>
          <tr key={key}><th scope="row">{directionPairs[key]}</th>
            {trialKeys.map(k => <td key={k}>{cell(intervals[k].direction[key])}</td>)}</tr>)}</tbody>
      </table></div>
      <div className="oos-change">
        <h3>所有下跌中有多少被识别</h3>
        {methodKeys.map(k => <div className="oos-mark" key={k}>
          <div><span>{methods[k]}</span><span>{number(all[k].bearHits)} 次</span><b>{pct(all[k].bearRecallPct, 2)}</b></div>
          <div className="oos-track br-recall"><i style={{ width: pct(all[k].bearRecallPct ?? 0, 2) }} /></div>
        </div>)}
        {trialKeys.map(k => {
          const p = all.replaced[k], diff = p.added.hits - p.removed.hits;
          return <p key={k}>{methods[k]}更换 {number(p.added.calls)} 个看空名额。换入命中 {number(p.added.hits)} 次，
            撤下命中 {number(p.removed.hits)} 次，相差 <b>{delta(diff, ' 次', 0)}</b>。</p>;
        })}
      </div>
    </div>
    <p>同一判断日的股票一起抽取，每 3 期为一区块，循环重采样 10,000 次。两项候选经多重检验校正。跨过零的区间不能确认有改善。
      同股全多以各自有方向的股票为准，按相同入场时点计算。</p>
  </section>;
}

function Returns() {
  const { query, change } = useReviewFilters('breadth');
  const cost = validatedChoice(query.get('cost'), costs, 'base');
  const points = r.curves[cost];
  const omitted = r.periods.flatMap((day, i) => r.gapDates.includes(day) ? [i+1] : []);
  const targets = (Object.keys(replicationBooks) as Fund[]).filter(k => trialKeys.some(m => r.intervals[m].returns[k]));
  return <section className="oos-card">
    <div className="oos-title">
      <h2>模拟净回报与三只 ETF</h2>
      <div className="oos-totals" role="group" aria-label="IWM 成本假设">
        {(Object.keys(costs) as (keyof typeof costs)[]).map(k =>
          <button type="button" key={k} aria-pressed={cost === k} onClick={() => change('cost', k === 'base' ? '' : k)}>{costs[k]}</button>)}
      </div>
    </div>
    <div className="oos-takeaway"><b>{scenarios[cost]}。</b> {r.diagnosticOnly && '阴影区内同窗组合均持现金。'}
      {cost !== 'base' && '仅此图表切换成本，其他检验按标准成本。'} {r.start} 至 {r.end}，累计回报没有年化。</div>
    <div className="oos-returns">
      <ReturnChart dates={[r.start, ...points.map(p => p[0])]} omitted={omitted} labels={r.curvesOrder.map(k => replicationBooks[k])}
        colors={palette} series={r.curvesOrder.map((_, i) => [0, ...points.map(p => Number(p[i+1]))])} />
      <table aria-label="IWM 净收益与基准">
        <thead><tr><th>组合</th><th>累计净回报</th><th>期末最大回撤</th></tr></thead>
        <tbody>{(Object.keys(replicationBooks) as Fund[]).map(k =>
          <tr key={k}><th scope="row">{replicationBooks[k]}</th>
            <td><b>{delta(r.costs[cost][k], '%')}</b></td><td>{pct(r.risk[cost][k] ?? null, 2)}</td></tr>)}</tbody>
      </table>
    </div>
    <p>每期对有方向的股票等权多空，合计名义本金 100%。空头支付股息与按自然日计的借券费。SPY、IJR 和 IWM 均按同窗再入场，
      连续持有对照只买卖一次，股息留作现金。未计可借性、召回、税费及额外冲击。</p>
    <details className="br-more"><summary>对照每期净超额与 97.5% 区间 · 标准成本</summary>
      <div className="oos-scroll"><table aria-label="IWM 净超额区间">
        <thead><tr><th>每期平均差值</th><th>固定候选</th><th>年度模型</th></tr></thead>
        <tbody>{targets.map(k => <tr key={k}><th scope="row">相对{replicationBooks[k]}</th>
          {trialKeys.map(m => <td key={m}>{cell(r.intervals[m].returns[k])}</td>)}</tr>)}</tbody>
      </table></div>
      <p>平均差值按同窗期数等权，独立于累计复利。空白为未预设的比较。要求全部预设对照的净超额区间下界都高于零。</p>
    </details>
  </section>;
}

function Stability() {
  const slices = [
    { title: 'A 组', ...r.groups.A }, { title: 'B 组', ...r.groups.B },
    ...r.years.map(s => ({ ...s, title: String(s.year) })),
  ];
  const judgement = (m: Trial) => {
    const v = stableYears(r, m), test = r.gates[m];
    return <div key={m} className="oos-change">
      <h3>{methods[m]} · {test.passed ? '本次达到条件' : '未通过全部条件'}</h3>
      <div className="br-scores">
        <span><b>{v.direction} / {r.years.length} 年</b>看空与合计命中同时提高</span>
        <span><b>{v.ahead} / {r.years.length} 年</b>净回报同时超过三只 ETF</span>
      </div>
      <p>方向改善{test.improved ? '通过' : '未通过'}，持续超额{test.ahead ? '通过' : '未通过'}。</p>
    </div>;
  };
  return <section className="oos-card">
    <div className="oos-title"><h2>分组和年度稳定性</h2><span>标准成本 · 按判断日所属年份统计</span></div>
    <div className="br-cols">{trialKeys.map(judgement)}</div>
    <p>两项都至少需 6 年达标，A、B 两组各自通过，且满足覆盖、区间与累计回报条件。上方年度计数均与原规则或三只同窗 ETF 对照。
      A、B 公司的股票不同，但经历同一市场时期。</p>
    <div className="oos-scroll"><table aria-label="IWM 年度与分组稳定性">
      <thead><tr><th>范围</th><th>期数</th><th>看空数</th>
        {methodKeys.map(k => <th key={k}>{methods[k]}看空 / 合计</th>)}</tr></thead>
      <tbody>{slices.map(s => <tr key={s.title}><th scope="row">{s.title}</th><td>{s.dates}</td><td>{s.original.bear}</td>
        {methodKeys.map(k => <td key={k}>{pct(s[k].bearPrecisionPct, 2)} / {pct(s[k].accuracyPct, 2)}</td>)}</tr>)}</tbody>
    </table></div>
    <div className="oos-scroll"><table aria-label="IWM 年度与分组净回报">
      <thead><tr><th>净收益</th>{r.curvesOrder.map(k => <th key={k}>{replicationBooks[k]}</th>)}</tr></thead>
      <tbody>{slices.map(s => <tr key={s.title}><th scope="row">{s.title}</th>
        {r.curvesOrder.map(k => <td key={k}>{delta(s.capital[k], '%')}</td>)}</tr>)}</tbody>
    </table></div>
  </section>;
}

function Factors() {
  const keys = Object.keys(additional) as (keyof typeof additional)[];
  const { training } = r.audit;
  return <section className="oos-card">
    <div className="oos-title"><h2>四个新增量能否独立提高看空判断</h2>
      <span>8 项检验 · 99.375% 区间</span></div>
    <div className="oos-scroll"><table aria-label="IWM 新因子检验">
      <thead><tr><th>年度模型新增量</th><th>有效观测</th><th>下跌排序 AUC</th><th>保留因子的命中率增量</th><th>净增命中</th><th>证据</th></tr></thead>
      <tbody>{keys.map(k => {
        const x = r.evidence[k];
        return <tr key={k}><th scope="row">{additional[k]}</th><td>{number(x.n)}</td>
          <td>{pct(x.auc.point, 2)}<small>{pct(x.auc.low, 2)} 至 {pct(x.auc.high, 2)}</small></td>
          <td>{cell(x.effect)}</td><td>{delta(x.changedHits, ' 次', 0)}</td><td>{x.supported ? '满足条件' : '未确认'}</td></tr>;
      })}</tbody>
    </table></div>
    <p>按事前偏空方向计算 AUC，比较下跌股票能否排在未跌股票之前。再将对应系数单独置零，以相同名额重排名次。只有 AUC 下界高于 50% 且命中增量下界高于零，才认可该项增量。</p>
    <details className="br-more"><summary>核对 13 个输入、7 次年度拟合与样本隔离</summary>
      <p>旧名单 468 家中有 {training.companies} 家提供 {number(training.rows)} 条记录，{training.unknown} 条缺价不参与目标估计。
        仅以前年末已到期数据做等期加权岭回归，固定惩罚系数 1/3。将下跌符号和负收益横截面排名等权合成目标。
        未搜索超参数，未使用本组公司的未来标签。正系数增加偏空分，分数仅用于同组排序。</p>
      <p>波动按 63 日个股对 SPY 的日对数收益回归残差计算。极端上涨取最近 21 日最大日对数涨幅。
        财报相对弱势取 SEC 披露前后交易日相对 SPY 的负对数收益差，可能晚于首次业绩公告。
        回补天数先取 log(1+x)，再与前两个半月批次相比，至少滞后 15 自然日和 10 个交易日。缺失值排名记零。</p>
      <div className="oos-scroll"><table aria-label="年度模型权重">
        <thead><tr><th>训练数据</th>{r.years.map(y => <th key={y.year}>{y.year}</th>)}</tr></thead>
        <tbody>
          <tr><th scope="row">最晚到期</th>{r.years.map(y => <td key={y.year}>{r.models[y.year].end}</td>)}</tr>
          <tr><th scope="row">训练记录</th>{r.years.map(y => <td key={y.year}>{number(r.models[y.year].n)}</td>)}</tr>
          {(Object.keys(terms) as (keyof typeof terms)[]).map(k => <tr key={k}><th scope="row">{terms[k]}</th>
            {r.years.map(y => <td key={y.year}>{delta(r.models[y.year].weights[k], '', 4)}</td>)}</tr>)}
        </tbody>
      </table></div>
    </details>
  </section>;
}

function Failures() {
  const parts = [
    ['miss', '未下跌'], ['missInRally', '其中 SPY 上涨'], ['missButLag', '未跌却跑输 SPY'],
    ['hitButLoss', '已下跌但未盈利'], ['profit', '净盈利笔数'],
    ['meanPct', '平均做空净回报'], ['whenRightPct', '方向正确时平均净回报'], ['whenWrongPct', '方向错误时平均净回报'],
    ['breakevenPct', '按样本盈亏比反推的保本命中率'],
  ] as const;
  return <section className="oos-card">
    <div className="oos-title"><h2>看空错在哪，损益来自哪一侧</h2>
      <Link to={base + '&view=cases&result=missed&scope=complete'}>检查年度模型未跌股票 →</Link>
    </div>
    <div className="oos-split">
      <div className="oos-scroll"><table aria-label="IWM 看空损益">
        <thead><tr><th>按笔等权</th>{methodKeys.map(k => <th key={k}>{methods[k]}</th>)}</tr></thead>
        <tbody>{parts.map(([field, label]) => <tr key={field}><th scope="row">{label}</th>
          {methodKeys.map(k => <td key={k}>{field.endsWith('Pct') ? pct(r.shorts[k][field], 2) : number(r.shorts[k][field]!)}</td>)}
        </tr>)}
          <tr><th scope="row">盘中逆向上涨至少 10%</th>
            {methodKeys.map(k => <td key={k}>{number(r.pathRisk[k].spike.n)} 笔</td>)}</tr>
          <tr><th scope="row">这些窗口占空头亏损金额</th>
            {methodKeys.map(k => <td key={k}>{pct(r.pathRisk[k].spike.lossSharePct, 2)}</td>)}</tr>
        </tbody>
      </table></div>
      <div className="oos-change">
        <h3>每期总本金平均贡献</h3>
        <div className="oos-scroll"><table aria-label="IWM 多空分项贡献">
          <thead><tr><th>方法</th><th>看多</th><th>看空</th><th>合计</th></tr></thead>
          <tbody>{methodKeys.map(k => <tr key={k}><th scope="row">{methods[k]}</th>
            <td>{delta(r.contributions[k].bullish, '%')}</td><td>{delta(r.contributions[k].bearish, '%')}</td>
            <td>{delta(r.contributions[k].mean, '%')}</td></tr>)}</tbody>
        </table></div>
        <p>每期按多空总本金计算两侧贡献，再取各期算术平均。单笔盈亏和组合复利采用不同权重。</p>
      </div>
    </div>
    <p>错因标签可能重叠。市场同期涨跌和盘中最高价只用于事后分析。保本命中率按方向正确与错误两组的平均盈亏估算，不能用作下一期概率。</p>
    <Link to={route + '&panel=risk'}>查看特有波动与大幅盈亏的关系 →</Link>
  </section>;
}

function Data() {
  return <section className="oos-card">
    <h2>样本范围与可追溯性</h2>
    <p>来自 <a href="https://www.sec.gov/data-research/sec-markets-data/form-n-port-data-sets" target="_blank" rel="noreferrer">
      SEC N-PORT</a> 中 IWM 的 {r.audit.releases} 份原始申报。仅从披露次日起采用申报持仓，逐次将市值除以股数，与还原拆股后的期末单价比对，差异超过 2% 不纳入。
      代码映射、缺失退市记录和剔除旧样本公司可能引入偏差，样本不能代表完整罗素 2000 指数。</p>
    <details className="br-more"><summary>逐项核对纳入和排除的持仓窗口与文件指纹</summary>
      <div className="br-tags">{Object.entries(r.cover.reasons).sort((a, b) => b[1] - a[1]).map(([k, n]) =>
        <span key={k}>{industryReasons[k as keyof typeof industryReasons] ?? k} {number(n)}</span>)}</div>
      <p>SHA-256 值用于复算比对，无法提供第三方时间戳。</p>
      {[['研究方案', r.protocolSha], ['年度权重', r.modelSha], ['判断记录', r.ledgerSha], ['到期结果', r.outcomeSha]].map(([k, v]) =>
        <p key={k}>{k}　<code>{v}</code></p>)}
    </details>
  </section>;
}

export default function IwmReview({ navigation }: { navigation: ReactNode }) {
  const [query] = useSearchParams();
  const listing = query.get('view') === 'cases';
  const waiting = query.get('view') === 'waiting';
  const passed = trialKeys.some(k => r.gates?.[k].passed);
  return <>
    <div className="oos-summary">
      <div>
        <div className="oos-kicker"><FileCheck2 size={16} aria-hidden /> IWM 公开持仓子集 · {r.start} 至 {r.end}</div>
        <h2>{passed ? '补充复核有候选达到条件' : '补充复核未证实稳定优势'}</h2>
        <p>主检验完成后另行固定方案。公司全部留出，市场时期重叠。两种候选均未用于正式判断。</p>
      </div>
      <div className="oos-stamp"><b>{number(r.cover.issuers)}</b> 家可检验<span> / {number(r.cover.candidates)} 家候选</span>
        <small>{r.cover.completeDates} / {r.allDays} 期结果完整 · 次日开盘起持有 20 个交易日</small></div>
    </div>
    {navigation}
    {listing || waiting ? <>
      <div className="oos-title br-back"><Link to={base}>← 返回 IWM 复核结果</Link></div>
      <Suspense fallback={<p role="status">读取 IWM 复核明细…</p>}>
        {listing ? <Cases /> : <Waiting forecast={r.forward} />}
      </Suspense>
    </> : <>
      <Coverage />
      {r.all && <><Paired /><Returns /><Stability /><Failures /><Factors /></>}
      <Data />
    </>}
  </>;
}
