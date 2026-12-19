import { usd } from './usd';
import { useEffect, useState } from 'react';
import { useSearchParams } from 'react-router';
import { loadUsage } from './api';
import { sourceNames } from './SourceCatalog';
import { downloadCsv } from '../downloadCsv';
import { DataTable } from '../ui';
import { topics } from './topics';
import type { MonthUsage, SourceCard, TopicUsage, UsageDetail } from './contract';

export { usd } from './usd';

function download(usage: MonthUsage) {
  downloadCsv('research-usage-' + usage.month,
    ['日期 UTC', '数据请求数', '已读正文字节', '模型调用数', '成功数', '费用未知次数', '保守占用美元', '已知估算美元'],
    usage.days.map(row => [row.day, row.requests, row.bytesRead, row.calls, row.successes,
      row.unpriced, row.reservedUsd, row.estimatedUsd]), [0]);
}

export function CostLedger({ usage }: { usage: MonthUsage }) {
  const calls = usage.days.reduce((sum, d) => sum + d.calls, 0);
  const unpriced = usage.days.reduce((sum, d) => sum + d.unpriced, 0);
  const requests = usage.days.reduce((sum, d) => sum + d.requests, 0);
  return <>
    <dl className="claude-budget">
      {usage.limitUsd == null ? <div><dt>每月模型预算</dt><dd>不限</dd></div> :
        <div><dt>本月预算占用</dt><dd>{usd(usage.reservedUsd)} / {usd(usage.limitUsd)}</dd></div>}
      <div><dt>本月 CLI 估算</dt><dd>{usd(usage.estimatedUsd)}{unpriced > 0 && ' · 另有 ' + unpriced + ' 次费用未知'}</dd></div>
    </dl>
    {usage.days.length > 0 && <details className="research-details">
      <summary>{usage.month} 用量 · 数据 {requests} 次 · 模型 {calls} 次</summary>
      <DataTable caption="按 UTC 日期汇总的本月公开研判用量" labels={['日期', '数据', '模型', '未知费用', '已知估算']}
        numericColumns={[1, 2, 3, 4]} stickyFirst>
        {usage.days.map(row => <tr key={row.day}>
          <th scope="row">{row.day.slice(5)}</th>
          <td className="table-number">{row.requests}</td>
          <td className="table-number">{row.calls}</td>
          <td className="table-number">{row.unpriced}</td>
          <td className="table-number">{usd(row.estimatedUsd)}</td>
        </tr>)}
      </DataTable>
      <p className="research-muted">只列有记录的日期。费用未知的调用仍占用额度。导出包含请求次数、已读字节与成功次数。</p>
      <button className="button-quiet" type="button" onClick={() => download(usage)}>导出本月用量 CSV</button>
    </details>}
    <Breakdown usage={usage} />
  </>;
}

function sourceLabel(name: string) {
  if (name === 'chips') return 'Yahoo Finance · 半导体与纳斯达克 100';
  if (name === 'funding') return '纽约联储与联储理事会 · SOFR 与 IORB';
  if (name === 'eia930') return 'EIA · PJM 用电';
  if (name === 'aihot') return 'AIHOT · 官方订阅';
  return Object.hasOwn(sourceNames, name) ? sourceNames[name as SourceCard['provider']] : '其他来源';
}

function downloadDetail(detail: UsageDetail) {
  downloadCsv('research-breakdown-' + detail.month,
    ['UTC 月份', '类型', '来源或实际模型', '请求次数', '响应正文字节', '成功', '输入 tokens', '输出 tokens', '用量不完整次数',
      '保守占用美元', '已知估算美元', '费用未知次数', '超单次预留次数'],
    [
      ...detail.models.map(row => [detail.month, '模型', row.model ?? '未确认', row.calls, null, row.successes,
        row.inputTokens, row.outputTokens, row.incompleteTokens, row.reservedUsd, row.unpriced === row.calls ? null : row.estimatedUsd, row.unpriced, row.overLimit]),
      ...detail.sources.map(row => [detail.month, '数据', sourceLabel(row.source), row.requests, row.bytesRead,
        null, null, null, null, null, null, null, null]),
    ], [0, 1, 2]);
}

const outcomes: Record<TopicUsage['outcome'], string> = {
  saved: '已留档', expired: '未完成已过期', pending: '进行中', timeout: '调用超时', invalid: '格式无效',
  citations: '引用无效', login: '需要登录', limit: '单次额度不足', unavailable: '服务不可用',
  unreadable: '留档无法核对', other: '其他未确认',
};

function downloadTopics(detail: UsageDetail) {
  downloadCsv('research-topic-usage-' + detail.month,
    ['UTC 月份', '研究主题', '调用结果', '调用次数', '保守占用美元', '已知估算美元', '费用未知次数', '超单次预留次数',
      '已知输入 tokens', '已知输出 tokens', '输入输出缺项次数', '已知缓存读取 tokens', '已知缓存写入 tokens', '缓存缺项次数'],
    detail.topics.map(row => [detail.month, row.focus ? topics[row.focus] : null, outcomes[row.outcome],
      row.calls, row.reservedUsd, row.unpriced === row.calls ? null : row.estimatedUsd, row.unpriced, row.overLimit, row.inputTokens, row.outputTokens,
      row.incompleteTokens, row.cacheReadTokens, row.cacheWriteTokens, row.incompleteCache]), [0, 1, 2]);
}

function TopicCosts({ detail }: { detail: UsageDetail }) {
  const pending = detail.topics.filter(r => r.outcome !== 'saved');
  const count = pending.reduce((total, row) => total + row.calls, 0);
  const reserved = pending.reduce((total, row) => total + row.reservedUsd, 0);
  return <details className="research-details">
    <summary>按主题与结果核对 · {count ? count + ' 次无可核对留档，占用 ' + usd(reserved) : '全部调用可核对'}</summary>
    <p className="research-muted">与模型汇总为同一批调用，请勿相加。财报按问题跨公司合计。无可用研判也可能产生费用，缺少主题的旧记录只列调用结果。</p>
    <DataTable caption="按研究主题与结果汇总的实际用量" stickyFirst numericColumns={[1, 2, 3, 4, 5, 6, 7]}
      labels={['主题或结果', '调用', '占用', '已知估算', '未报价', '输入 / 输出', '缓存读 / 写', '缓存缺项']}>
      {detail.topics.map(row => <tr key={row.focus + '/' + row.outcome}>
        <th scope="row">{row.focus ? topics[row.focus] : outcomes[row.outcome]}
          {row.focus && row.outcome !== 'saved' && <div className="research-muted">{outcomes[row.outcome]}</div>}
        </th>
        <td className="table-number">{row.calls}</td>
        <td className="table-number">{usd(row.reservedUsd)}</td>
        <td className="table-number">{row.unpriced === row.calls ? '—' : usd(row.estimatedUsd)}</td>
        <td className="table-number">{row.unpriced}</td>
        <td className="table-number">{row.inputTokens?.toLocaleString() ?? '—'} / {row.outputTokens?.toLocaleString() ?? '—'}
          {row.incompleteTokens > 0 && <div>缺项 {row.incompleteTokens} 次</div>}</td>
        <td className="table-number">{row.cacheReadTokens?.toLocaleString() ?? '—'} / {row.cacheWriteTokens?.toLocaleString() ?? '—'}</td>
        <td className="table-number">{row.incompleteCache}</td>
      </tr>)}
    </DataTable>
    <p className="research-muted">Token 分列累计 CLI 已知值。缺项次数表示输入输出或缓存读写至少一项未返回。
      缓存指模型服务报告的缓存。直接打开本地留档不计调用。</p>
    <button className="button-quiet" type="button" onClick={() => downloadTopics(detail)}>导出主题用量 CSV</button>
  </details>;
}

function Breakdown({ usage }: { usage: MonthUsage }) {
  const [query, setQuery] = useSearchParams();
  const selected = query.get('usageMonth');
  const month = selected && /^\d{4}-(0[1-9]|1[012])$/.test(selected) && selected <= usage.month ? selected : usage.month;
  const [expanded, expand] = useState(!!selected);
  const [detail, setDetail] = useState<UsageDetail | null>(null);
  const [failed, fail] = useState(false);
  useEffect(() => {
    if (!expanded) return;
    const pending = new AbortController();
    fail(false);
    setDetail(null);
    loadUsage(month, pending.signal).then(data => {
      if (pending.signal.aborted) return;
      if (data.month !== month) fail(true);
      else setDetail(data);
    }).catch(() => { if (!pending.signal.aborted) fail(true); });
    return () => pending.abort();
  }, [expanded, month, usage]);

  function choose(value: string) {
    if (!value || value > usage.month) return;
    const updated = new URLSearchParams(query);
    if (value === usage.month) updated.delete('usageMonth');
    else updated.set('usageMonth', value);
    setQuery(updated, { preventScrollReset: true });
  }
  return <details className="research-details" open={expanded} onToggle={event => expand(event.currentTarget.open)}>
    <summary>按实际模型和数据来源核账</summary>
    <div className="research-actions">
      <label className="research-field">月份 UTC
        <input type="month" min="0001-01" max={usage.month} value={month} onChange={event => choose(event.currentTarget.value)} />
      </label>
      {month !== usage.month && <button type="button" className="button-quiet" onClick={() => choose(usage.month)}>回到本月</button>}
    </div>
    {failed ? <p role="alert">读取费用明细失败，收起后重新展开可重试。</p> :
      !detail || detail.month !== month ? <p>读取本地用量…</p> :
      !detail.models.length && !detail.sources.length ? <p>该月暂无计量记录。</p> : <>
        {detail.models.map(model => <section key={model.model ?? ''}>
          <p className="claude-model">{model.model ?? '未确认模型'}</p>
          <dl className="claude-budget">
            <div><dt>调用 / 成功</dt><dd>{model.calls} / {model.successes}</dd></div>
            <div><dt>已知估算 / 占用</dt><dd>{usd(model.unpriced === model.calls ? null : model.estimatedUsd)} / {usd(model.reservedUsd)}</dd></div>
            <div><dt>已知输入 / 输出 tokens</dt><dd>{model.inputTokens?.toLocaleString() ?? '—'} / {model.outputTokens?.toLocaleString() ?? '—'}</dd></div>
          </dl>
          {(model.unpriced > 0 || model.incompleteTokens > 0 || model.overLimit > 0) && <p className="research-note">
            费用未知 {model.unpriced} 次 · token 记录不全 {model.incompleteTokens} 次 · 超出单次预留 {model.overLimit} 次
          </p>}
        </section>)}
        {!!detail.topics?.length && <TopicCosts detail={detail} />}
        {!!detail.sources.length && <DataTable caption="各来源月度实际数据用量" labels={['来源', '请求', '正文 KiB']} numericColumns={[1, 2]} stickyFirst>
          {detail.sources.map(row => <tr key={row.source}>
            <th scope="row">{sourceLabel(row.source)}</th>
            <td className="table-number">{row.requests}</td>
            <td className="table-number">{(row.bytesRead / 1024).toFixed(1)}</td>
          </tr>)}
        </DataTable>}
        <p className="research-muted">按 CLI 返回的模型名称分组。多模型仅按一次调用合计。未确认模型的记录仍占额度。未报告的用量不计入已知值。</p>
        <button className="button-quiet" type="button" onClick={() => downloadDetail(detail)}>导出核账明细 CSV</button>
      </>}
  </details>;
}
