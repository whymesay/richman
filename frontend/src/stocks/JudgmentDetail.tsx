import { useEffect, useRef, useState } from 'react';
import { Link, useSearchParams } from 'react-router';
import { ExternalLink, RefreshCw } from 'lucide-react';
import { syncCompany, updateJudgmentPrices } from '../research/company/api';
import { FixtureBadge, UtcTime } from '../shared/display';
import { formatPrice } from '../shared/price';
import type { JudgmentHorizon, JudgmentPage, Overview } from './contract';
import { directionLabels } from './EquitySignal';
import { DownsideCheck } from './DownsideCheck';
import { JudgmentEvidence, JudgmentMethod } from './JudgmentEvidence';
import { JudgmentForward } from './JudgmentForward';
import { JudgmentReview } from './JudgmentReview';
import { JudgmentScenarios } from './JudgmentScenarios';
import { fraction, pct, regimes } from './judgmentMetrics';

const failure: Record<string, string> = {
  equity_history_disabled: '只读模式或 Yahoo Finance 未启用。',
  equity_history_quota: '公开数据额度不足或来源暂停。',
  equity_history_unavailable: '长历史不完整或上游不可用，保留原归档。',
  company_sec_quota: '申报请求额度不足或来源暂停。',
  company_sync_wait: '一分钟内已请求过这家公司的申报。',
  company_sec_empty: '未找到合格的 10-K 或 10-Q 报表。',
  company_sec_unavailable: '暂时无法连接 SEC，保留已有申报。',
  research_local_only: '仅限本机页面操作。',
};

function Updates({ page, reload }: { page: JudgmentPage; reload: () => void }) {
  const id = page.row.instrumentId;
  const [message, setMessage] = useState('');
  const [pending, setPending] = useState(false);
  const active = useRef<AbortController | null>(null);
  useEffect(() => () => { active.current?.abort(); }, []);
  if (page.demo || page.readOnly) return null;
  const sec = page.secSyncIds.includes(id);
  async function run(source: 'market' | 'sec') {
    if (active.current) return;
    const controller = new AbortController();
    active.current = controller;
    setPending(true);
    const signal = AbortSignal.any([controller.signal, AbortSignal.timeout(50_000)]);
    let text = '';
    try {
      if (source === 'market') {
        const status = await updateJudgmentPrices(id, signal);
        text = Object.values(status).some(Boolean) ? '个股与 SPY 日线已核对。' : '两组日线均在 6 小时内更新过，已复用。';
      } else {
        const result = await syncCompany(id, signal);
        text = 'SEC 同步完成，新增 ' + result.added + ' 条记录。';
      }
    } catch (error) {
      text = failure[error instanceof Error ? error.message : ''] ?? '未能完成更新，请稍后重试。';
    } finally {
      active.current = null;
      if (!controller.signal.aborted) {
        setPending(false);
        setMessage(text);
        reload();
      }
    }
  }
  return <div className="cj-update">
    <div className="cj-links">
      {page.canUpdatePrices ? <button type="button" className="secondary-button" disabled={pending}
        onClick={() => void run('market')}><RefreshCw size={13} aria-hidden /> 更新个股与 SPY 日线</button> :
        <Link className="text-link" to="/settings?section=sources">核对只读状态与行情来源</Link>}
      {sec ? <button type="button" className="secondary-button" disabled={pending} onClick={() => void run('sec')}>同步 SEC 财报</button>
        : <Link className="text-link" to="/settings?section=news">核对 SEC 联系信息与 CIK</Link>}
      {(pending || message) && <span role="status">{pending ? '正在更新…' : message}</span>}
    </div>
    <small>行情与财报分别更新，沿用公开数据额度。日线使用 Yahoo Finance，财报只用可核实披露日的 SEC 申报。</small>
  </div>;
}

export default function JudgmentDetail({ page, busy, horizon, choose, overview, different, reload, onInspect }: {
  page: JudgmentPage; busy: boolean; horizon: JudgmentHorizon; choose: (n: JudgmentHorizon) => void;
  overview: Overview; different: boolean; reload: () => void;
  onInspect: (day: string, source: HTMLButtonElement) => void;
}) {
  const { row, validation } = page;
  const { current: call, financials: report } = row;
  const { symbol, id } = overview.instrument;
  const direction = call?.direction;
  const [query] = useSearchParams();
  const period = query.get('cohort');
  const span = period === 'recent' || period === 'early' ? period : 'full';
  const same = direction && direction !== 'neutral' && !busy ? validation?.[span][direction] : null;
  return <div aria-label="综合研究" role="region">
    <div className="cj-line">
      <h3>{symbol} · {page.readOnly ? '归档收盘研判' : '收盘研判'}</h3>
      {page.demo ? <FixtureBadge /> :
        <a className="text-link" href={'https://finance.yahoo.com/quote/' + encodeURIComponent(symbol.replaceAll('.', '-')) + '/history/'}
          target="_blank" rel="noopener noreferrer">Yahoo Finance <ExternalLink aria-hidden size={12} /></a>}
      <small>{call ? call.sessionDate + ' · ' + formatPrice(call.close) + ' USD' : '待补行情'} · SPY {row.benchmarkThrough ?? '缺失'}</small>
      <Link className="text-link cj-push" to={'/stocks?view=judgment' + (horizon === 20 ? '' : '&horizon=' + horizon) +
        (span === 'recent' ? '&cohort=recent' : '')}>比较其他公司</Link>
    </div>
    {page.readOnly ? <p className="cj-warning">只读归档，按 {page.expected} 收盘复核。后续行情和财报未纳入。</p>
      : different && <p className="cj-warning">长历史与上方行情的日期、状态或收盘价不同。本区独立使用上列收盘，未混用盘中报价。</p>}
    {same && direction && <p className="cj-current">{symbol} 以往{directionLabels[direction]}后 {page.horizon} 日命中 {fraction(same)}
      {same.count > 0 && '（' + pct(same.ratePct) + '）'} · {regimes[span]}。{same.count < 20 && '同方向样本不足 20 段，需独立复核。'}</p>}
    {call && call.issue !== 'stale' && <JudgmentEvidence call={call} report={report} id={id} />}
    {row.residualVol63Pct != null && <p className="cj-current">
      <strong>63 日特有波动 {row.residualVol63Pct.toFixed(2)}%</strong>　按日计算，已剔除 SPY 的线性影响。
      较高读数提示双向波动风险，不改变综合方向。
      <Link className="text-link" to="/stocks/research/validation?tab=breadth&panel=risk">核对历史盈亏分布 →</Link>
    </p>}
    {row.experiment && <DownsideCheck trial={row.experiment} original={direction} />}
    {!!page.scenarios.length && call?.operations &&
      <JudgmentScenarios key={row.version} cases={page.scenarios} operations={call.operations} />}
    {!page.demo && <p>{page.readOnly && '只读归档 · '}长历史起点 {row.priceStart ?? '—'} · 价格采集 <UtcTime value={row.fetchedAt} /> · SEC 同步 <UtcTime value={row.syncedAt} /></p>}
    <Updates page={page} reload={reload} />
    <JudgmentMethod demo={page.demo} />
    <JudgmentForward key={row.version} page={page} busy={busy} reload={reload} />
    {!!call && <section className="cj-review" aria-label="综合判断历史检验">
      <div className="cj-line">
        <h3>历史方向检验</h3>
        <div className="segmented-control" role="group" aria-label="综合检验周期">
          {([5, 20, 60] as const).map(h => <button type="button" className="segmented-option" aria-pressed={horizon === h}
            key={h} onClick={() => choose(h)}>{h} 日</button>)}
        </div>
        <small>次日开盘 → 第 {horizon} 个交易日收盘</small>
      </div>
      {busy ? <p role="status">正在核对历史窗口…</p> :
        validation && <JudgmentReview key={row.version} current={call} review={validation} filings={page.filings}
          overview={overview} onInspect={onInspect} />}
    </section>}
  </div>;
}
