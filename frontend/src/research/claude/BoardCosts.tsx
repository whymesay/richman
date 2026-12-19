import { labelSymbol } from '../ui';
import { isCompany } from './api';
import { topics } from './topics';
import { BoardSources } from './BoardSources';
import { usd } from './CostLedger';
import { requestCount } from './SourceCatalog';
import type { BoardPlan, BoardTopic } from './contract';

export function BoardCosts({ plan, rows, scope, report }: { plan: BoardPlan; rows: BoardTopic[]; scope: string; report: (text: string) => void }) {
  const names = new Map(rows.map(({ id, packet }) => [id,
    (isCompany(packet.focus) ? labelSymbol(packet.subject) + ' · ' : '') + topics[packet.focus]]));
  const sources = plan.sources.flatMap(source => {
    const topicIds = source.topicIds.filter(id => names.has(id));
    return topicIds.length ? [{ ...source, topicIds, uses: topicIds.length }] : [];
  }).sort((a, b) => b.uses - a.uses);
  const ready = sources.filter(row => row.availability === 'ready');
  const minRequests = ready.reduce((total, row) => total + row.minRequests, 0);
  const maxRequests = ready.reduce((total, row) => total + row.maxRequests, 0);
  const uses = sources.reduce((total, row) => total + row.uses, 0);
  const fresh = rows.filter(row => row.state === 'available' || row.state === 'changed').length;
  const related = rows.filter(row => row.relatedClaims > 0);
  const reusable = rows.filter(row => row.state === 'reusable' || row.state === 'same_data').length;
  const blocked = rows.length - fresh - reusable;
  const { remainingRequests, remainingCalls, callLimitUsd } = plan;
  const reserve = callLimitUsd === null ? null : Math.round(callLimitUsd * 1e6) * fresh / 1e6;
  return <details className="research-details board-plan">
    <summary>当前筛选用量预估 · {sources.length} 个来源 · 可读同证据研报 {reusable} 份</summary>
    <p className="research-muted">查看当前 {rows.length} 个主题不消耗外部额度。以下分别估算用现有证据研判和手动同步两种操作。</p>
    <dl className="claude-budget">
      <div><dt>仅为新证据或无留档主题生成研判</dt>
        <dd>{fresh} 次{reserve !== null && ' · 需预留 ' + usd(reserve)}</dd></div>
      <div><dt>按日、月预算今日最多还可调用</dt><dd>{remainingCalls === null ? (plan.modelAvailable ? '未设固定次数' : '暂不可用') : remainingCalls + ' 次'}</dd></div>
      <div><dt>可同步的 {ready.length} 个来源各更新一次</dt><dd>{requestCount({ minRequests, maxRequests })} 次请求</dd></div>
      <div><dt>今日可用数据请求</dt><dd>{remainingRequests === null ? '记录异常' : remainingRequests + ' 次'}</dd></div>
    </dl>
    {remainingCalls !== null && fresh > remainingCalls && <p className="research-note">
      若逐个生成，今天还有 {fresh - remainingCalls} 个主题超出预算。可先查看下方指标与旧研报。</p>}
    {related.length > 0 && <p className="research-note">另有 {related.length} 个主题可先查阅其他研报中引用完全匹配的段落。
      原问题与本页不同，以上估算仍包含这些主题。</p>}
    {remainingRequests !== null && remainingRequests < maxRequests && <p className="research-note">
      {remainingRequests < minRequests ? '剩余请求不足以更新所有可同步来源。' : '若需回退到上一财季，剩余请求可能不足。'}</p>}
    <p className="research-muted">已排除同证据旧版、可复用研报和 {blocked} 个数据缺失或暂缓的主题。同步后证据可能变化，
      需重读归档。费用按每次完整预留计算，实际账单以网关或服务商为准。每次研判均需单独确认。</p>
    {sources.length > 0 && <>
      <h3>合并 {uses} 次来源引用 · 按覆盖主题数排序</h3>
      <BoardSources key={scope + ':' + rows.map(row => row.id).join(',')} sources={sources}
        remaining={remainingRequests} report={report} names={names} />
      <p className="research-muted">仅计本次读取的来源，含可选配对。冷却中和已停用的来源、单独提取的议息声明不计入请求预测。
        可同步仅表示允许手动更新，不表示已有新数据。</p>
    </>}
  </details>;
}
