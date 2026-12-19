import { useLayoutEffect, useMemo, useRef, useState } from 'react';
import { Link, useRevalidator } from 'react-router';
import { UtcTime } from '../../shared/display';
import { DataTable } from '../ui';
import { isCompany, path, syncBoardSource } from './api';
import { availability, requestCount, sourceNames } from './SourceCatalog';
import { syncPlans } from './syncPlans';
import type { BoardSource, SyncReceipt } from './contract';

const outcomes = { verified: '核验通过', unchanged: '原文未变', failed: '同步失败', superseded: '已有更新的同步' };

export function BoardSources({ sources, remaining, report, names }: {
  names: Map<string, string>;
  sources: (BoardSource & { uses: number })[];
  remaining: number | null;
  report: (text: string) => void;
}) {
  const plans = useMemo(() => syncPlans(sources, remaining), [sources, remaining]);
  const [choice, setChoice] = useState(0);
  const plan = plans[choice] ?? plans[0];
  const [selected, setSelected] = useState<string[]>([]);
  const [running, setRunning] = useState('');
  const [stopping, setStopping] = useState(false);
  const pending = useRef<{ controller: AbortController; stop: boolean } | null>(null);
  const revalidator = useRevalidator();
  useLayoutEffect(() => () => {
    if (pending.current) {
      pending.current.controller.abort();
      report('已停止后续同步。当前来源可能仍会完成，请稍后重读归档核对用量。');
    }
  }, [report]);
  const chosen = sources.filter(s => s.refreshId && selected.includes(s.refreshId));
  const matches = plan && chosen.length === plan.selected.length
    && plan.selected.every(source => selected.includes(source.refreshId));
  const max = chosen.reduce((total, s) => total + s.maxRequests, 0);
  const affordable = remaining !== null && remaining >= max;
  const locked = !!running || revalidator.state !== 'idle';

  async function sync() {
    if (pending.current || !chosen.length || !affordable || locked) return;
    const run = { controller: new AbortController(), stop: false };
    pending.current = run;
    const { signal } = run.controller;
    const receipts: SyncReceipt[] = [];
    const notes: string[] = [];
    report('同步进行中。离开本页或切换筛选会停止后续请求，当前来源可能仍会完成。');
    for (const source of chosen) {
      if (signal.aborted) return;
      if (run.stop) break;
      const name = sourceNames[source.provider];
      setRunning((receipts.length + 1) + ' / ' + chosen.length + ' · ' + name);
      try {
        const receipt = await syncBoardSource(source, signal);
        if (signal.aborted) return;
        notes.push(name + ' ' + outcomes[receipt.outcome]);
        receipts.push(receipt);
        if (receipt.outcome !== 'verified' && receipt.outcome !== 'unchanged') break;
      } catch (error) {
        if (signal.aborted) return;
        notes.push(name + (error instanceof Response && error.status === 409
          ? ' 来源状态或预算已变，未发起下载' : ' 未获取回执，请核对用量'));
        break;
      }
    }
    const requests = receipts.reduce((sum, r) => sum + r.requests, 0);
    const bytes = receipts.reduce((sum, r) => sum + r.bodyBytes, 0);
    const skipped = chosen.length - notes.length;
    report('本次回执合计 ' + requests + ' 次请求 · ' + bytes.toLocaleString() + ' 字节 · ' + notes.join('，')
      + (skipped ? '。另有 ' + skipped + ' 个来源未执行。' : '。'));
    setRunning('');
    setStopping(false);
    setSelected([]);
    pending.current = null;
    void revalidator.revalidate();
  }

  return <>
    {plan && <details className="research-details board-options">
      <summary>按请求预算比较来源组合</summary>
      <p className="research-muted">先选研究方向或关注列表，再比较覆盖数。一个主题在本表所有可勾选来源都入选时才计一次。
        冷却、停用或须单独操作的来源不参与。覆盖不保证发布了新值，也不保证数据齐全。</p>
      <label className="research-field">请求上限与最多覆盖主题
        <select value={plan.maxRequests} disabled={locked}
          onChange={e => setChoice(e.currentTarget.selectedIndex)}>
          {plans.map(p => <option key={p.maxRequests} value={p.maxRequests}>
            最多 {p.maxRequests} 次 · 覆盖 {p.ids.length} 个主题
          </option>)}
        </select>
      </label>
      <p>预计 {requestCount(plan)} 次请求 · {plan.selected.map(s => sourceNames[s.provider]).join('、')}</p>
      <p className="research-muted">{plan.ids.map(id => names.get(id)).join('，')}</p>
      <div className="research-actions">
        <button className="button-quiet" type="button" disabled={locked || matches}
          onClick={() => setSelected(plan.selected.map(s => s.refreshId))}>按此组合替换勾选</button>
        <span className="research-muted" aria-live="polite">{matches
            ? '下表勾选与组合一致。核对后在表格下方确认同步。'
            : '只改变下表选择。核对后另行确认同步。'}</span>
      </div>
    </details>}
    <DataTable caption="按筛选去重的公开数据来源" stickyFirst numericColumns={[1, 3]}
      labels={['前往来源', '涉及主题', '最近观测', '请求次数', '同步状态']}>
      {sources.map(source => {
        const { refreshId, provider } = source;
        return <tr key={provider + source.subject}>
          <th scope="row">
            {refreshId && source.availability === 'ready' && <input type="checkbox" aria-label={'选择' + sourceNames[provider]}
              checked={selected.includes(refreshId)} disabled={locked}
              onChange={event => setSelected(event.currentTarget.checked
                ? [...selected, refreshId] : selected.filter(id => id !== refreshId))} />}
            <Link className="text-link" to={path + '?' + new URLSearchParams(isCompany(source.focus)
              ? { focus: source.focus, instrument: source.subject } : { focus: source.focus })}>
              {sourceNames[provider]}{provider === 'sec' && ' · ' + source.subject}</Link>
          </th>
          <td className="table-number">{source.uses}</td>
          <td>{source.latestDates.join('、') || '—'}</td>
          <td className="table-number">{source.availability === 'ready' ? requestCount(source) : '—'}</td>
          <td>{availability[source.availability]}
            {source.availability === 'cooldown' && source.nextAttempt && <div><UtcTime value={source.nextAttempt} /></div>}</td>
        </tr>;
      })}
    </DataTable>
    {sources.some(s => s.refreshId) && <>
      <p className="research-muted">勾选后按表中顺序逐个下载，遇错停止。只访问公开来源，不调用模型。SEC 需在主题页单独同步。</p>
      {!!chosen.length && <div className="research-actions board-sync">
        {running ? <>
          <span role="status">正在同步 {running}</span>
          <button type="button" className="secondary-button" disabled={stopping} onClick={() => {
            if (pending.current) pending.current.stop = true;
            setStopping(true);
          }}>{stopping ? '等待当前来源完成' : '停止后续同步'}</button>
        </> : <>
          <span>已选 {chosen.length} 个 · 最多 {max} 次请求</span>
          <button type="button" className="secondary-button" disabled={!affordable || locked} onClick={sync}>确认同步所选来源</button>
          <button type="button" className="button-quiet" disabled={locked} onClick={() => setSelected([])}>清空选择</button>
          {!affordable && <span role="alert">剩余额度不足以覆盖最大请求数，请减少选择。</span>}
        </>}
      </div>}
    </>}
  </>;
}
