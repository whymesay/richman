import { useEffect, useRef, useState } from 'react';
import { Link } from 'react-router';
import { syncCompany, updateJudgmentPrices } from '../research/company/api';
import type { QualityScreen } from '../research/company/contract';
import type { JudgmentBook, JudgmentRow } from './contract';

type Company = { id: string; symbol: string };
type Coverage = Company & { comparable: boolean; cash: boolean };
type Source = 'sec' | 'market';
const failures: Record<string, string> = {
  equity_history_disabled: '当前只读或未启用 Yahoo Finance',
  equity_history_quota: '公开资料额度不足或来源暂停',
  equity_history_unavailable: '未能取得完整日线，保留原归档',
  company_sync_wait: '一分钟内已请求',
  company_sec_config: '缺少 SEC 配置',
  company_sec_empty: '未找到可用报表',
  company_sec_unavailable: '未能获取报表',
  company_sec_quota: '公开资料额度不足或来源暂停',
  company_offline: '当前只读或处于样例模式',
  research_local_only: '仅限本地操作',
};

function useBoardUpdates(scope: string, stopped: boolean, refresh: () => void) {
  const active = useRef<AbortController | null>(null);
  const [report, setReport] = useState<{ message: string; issues: string[]; busy: boolean; scope: string; interrupted?: boolean }>();
  const busy = !!report?.busy;
  useEffect(() => { active.current?.abort(); }, [scope, stopped]);

  useEffect(() => {
    const pause = () => { if (document.hidden) active.current?.abort(); };
    document.addEventListener('visibilitychange', pause);
    return () => {
      document.removeEventListener('visibilitychange', pause);
      active.current?.abort();
      active.current = null;
    };
  }, []);

  async function run(eligible: Company[], source: Source) {
    if (active.current || stopped || !eligible.length || document.hidden) return;
    const controller = new AbortController();
    active.current = controller;
    let done = 0, added = 0, failed = false;
    const issues: string[] = [];
    // Keep the original page as the scope even if a quote changes its rank.
    // One request at a time, never retry quota or permission failures in a loop.
    for (const item of eligible) {
      if (controller.signal.aborted || document.hidden) break;
      setReport({ scope, message: '正在同步 ' + item.symbol + ' · ' + done + ' / ' + eligible.length, issues: [...issues], busy: true });
      try {
        const signal = AbortSignal.any([controller.signal, AbortSignal.timeout(source === 'market' ? 50_000 : 30_000)]);
        if (source === 'market') {
          const result = await updateJudgmentPrices(item.id, signal);
          added += Object.values(result).filter(Boolean).length;
        } else {
          const result = await syncCompany(item.id, signal);
          added += result.added;
        }
        if (controller.signal.aborted) break;
      } catch (error) {
        if (controller.signal.aborted) break;
        const code = error instanceof Error ? error.message : '';
        issues.push(item.symbol + ' · ' + (failures[code] ?? '请求未完成'));
        failed = !['company_sync_wait', 'company_sec_config', 'company_sec_empty'].includes(code);
      }
      done++;
      if (failed) break;
    }
    if (active.current !== controller) return;
    active.current = null;
    const status = failed || controller.signal.aborted || done < eligible.length ? '已停止' : '同步结束';
    setReport({ scope, busy: false, interrupted: controller.signal.aborted, issues, message: status + ' · 成功 ' + (done - issues.length) + ' / ' +
      eligible.length + ' 家' + (source === 'sec' ? ' · 新增 ' + added + ' 份报表版本' : ' · 更新 ' + added + ' 组日线') +
      (controller.signal.aborted ? '。已发出的请求仍可能完成。' : '') });
    refresh();
  }
  const status = <>
    {report && (report.scope === scope || report.interrupted) && <span role="status">
      {report.scope !== scope && '上一组公司 · '}{report.message}</span>}
    {report && report.scope === scope && report.issues.length > 0 && <span className="rb-fail">{report.issues.join('，')}</span>}
  </>;
  return { busy, report, status, run, stop: () => active.current?.abort() };
}

export function BoardFilingLookup({ coverage, screen, refresh, scope, stale }: {
  coverage: Coverage[]; screen: QualityScreen; refresh: () => void; scope: string; stale: boolean;
}) {
  const pending = coverage.filter(item => !item.comparable || !item.cash);
  const eligible = pending.filter(item => screen.secSyncIds?.includes(item.id));
  const { busy, report, status, run, stop } = useBoardUpdates(scope, screen.readOnly || screen.demo || stale, refresh);

  if (stale || !coverage.length && !report) return null;
  return <div className="rb-data">
    {coverage.length > 0 && <span>本页 {coverage.length} 家 · 经营可比 {coverage.filter(r => r.comparable).length}
      {' · '}现金流可比 {coverage.filter(r => r.cash).length}</span>}
    {busy ? <button className="text-link" type="button" onClick={stop}>停止同步</button> :
      !screen.readOnly && eligible.length > 0 && <button className="text-link" type="button" onClick={() => void run(eligible, 'sec')}
        title={'按页依次读取已配置的 SEC 申报 · ' + eligible.map(item => item.symbol).join('、')}>
        补齐本页 SEC 财报 · {eligible.length} 家
      </button>}
    {!busy && pending.length > eligible.length && !screen.readOnly &&
      <Link className="text-link" to="/settings?section=news">配置 SEC 联系信息及 CIK ↗</Link>}
    {screen.readOnly && <span>只读</span>}
    {status}
    {!busy && !screen.readOnly && eligible.length > 0 && <small>每家公司最多 1 次公开资料请求，仅同步有缺项的公司。</small>}
  </div>;
}

export function BoardJudgmentUpdates({ rows, book, refresh, scope }: {
  rows: { row: JudgmentRow; stock: { symbol: string } }[];
  book: JudgmentBook; refresh: () => void; scope: string;
}) {
  const { busy, report, status, run, stop } = useBoardUpdates(scope, book.demo || book.readOnly, refresh);
  if (book.demo || book.readOnly || (!rows.length && !report)) return null;
  const companies = rows.map(({ row, stock }) => ({ id: row.instrumentId, symbol: stock.symbol, row }));
  const prices = companies.filter(({ row }) => row.current?.sessionDate !== book.expected || row.benchmarkThrough !== book.expected);
  const cutoff = Date.parse(book.checkedAt) - 86_400_000;
  const reports = companies.filter(({ row }) => !row.syncedAt || Date.parse(row.syncedAt) < cutoff);
  const enabled = reports.filter(s => book.secSyncIds.includes(s.id));
  const show = (list: Company[]) => list.map(s => s.symbol).join('、');
  return <div className="cj-line cj-updates">
    {busy ? <button className="text-link" type="button" onClick={stop}>停止同步</button> : <>
      {!!prices.length && (book.canUpdatePrices ?
        <button type="button" className="text-link" title={show(prices) + '、SPY'} onClick={() => void run(prices, 'market')}>
          补齐本页长日线 · {prices.length} 家及 SPY
        </button> : <Link className="text-link" to="/settings?section=sources">启用 Yahoo Finance 日线 ↗</Link>)}
      {!!enabled.length && <button type="button" className="text-link" title={show(enabled)} onClick={() => void run(enabled, 'sec')}>
        同步本页 SEC 财报 · {enabled.length} 家
      </button>}
      {enabled.length < reports.length && <Link className="text-link" to="/settings?section=news">配置 SEC 联系信息及 CIK ↗</Link>}
      {(prices.length > 0 && book.canUpdatePrices || enabled.length > 0) && <small>
        仅请求未齐日线或超过 24 小时未同步的报表。逐家使用公开资料额度。
      </small>}
    </>}
    {status}
  </div>;
}
