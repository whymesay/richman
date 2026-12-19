import type { ArchivedReading } from './contract';
import { usd } from './CostLedger';

function download({ result, receipt }: ArchivedReading) {
  if (!receipt) return;
  const data = {
    id: result.id, createdAt: result.createdAt, reportedModel: result.model,
    estimatedUsd: result.estimatedUsd, inputTokens: result.inputTokens, outputTokens: result.outputTokens,
    ...(result.agent && {
      tools: result.agent.steps,
      observations: result.agent.evidence.map(({ ref, topic, fact: { url: _url, ...data } }) => ({ ref, topic, ...data })),
    }),
    ...receipt,
  };
  const url = URL.createObjectURL(new Blob([JSON.stringify(data, null, 2)], { type: 'application/json' }));
  const link = document.createElement('a');
  link.href = url;
  link.download = 'richman-receipt-' + result.id + '.json';
  link.click();
  window.setTimeout(() => URL.revokeObjectURL(url), 1000);
}

export function Receipt({ archive }: { archive: ArchivedReading }) {
  const { result, receipt } = archive;
  if (!receipt) return <p className="research-note">此留档缺少可核对的原请求版本。仅展示当时的结论与证据。</p>;
  const recorded = receipt.origin === 'recorded';
  return <details className="research-details claude-receipt">
    <summary>核对模型请求 · {recorded ? '原始记录' : '版本匹配重建'}</summary>
    <p className="research-note">{recorded
      ? '已核对本机保存的证据、结论与请求记录的校验值。'
      : '早期留档未单独保存请求。仅当配置模型、接入方式、系统提示、问题、数据、来源链接与输出格式共同匹配原缓存键时重建。'}
      这里只列 Richman 提交给 Claude Code 的研究内容。模型和费用以 CLI 回执为准，网关最终计费可能不同。</p>
    <dl className="research-metrics">
      <div><dt>{receipt.profile === 'local_gateway' ? '本机网关' : '直接登录'} · 配置模型</dt><dd>{receipt.configuredModel}</dd></div>
      <div><dt>CLI 报告模型</dt><dd>{result.model}</dd></div>
      <div><dt>单次预留 / CLI 估算</dt><dd>{receipt.callLimitUsd == null ? (receipt.periodLimitUsd ? '按剩余额度 ' + usd(receipt.periodLimitUsd) : '不限') : usd(receipt.callLimitUsd)} / {usd(result.estimatedUsd)}</dd></div>
      <div><dt>公开输入</dt><dd>{new TextEncoder().encode(receipt.prompt).length.toLocaleString()} 字节</dd></div>
      {recorded && <>
        <div><dt>缓存读入 / 写入 tokens</dt><dd>{receipt.cacheReadTokens ?? '—'} / {receipt.cacheWriteTokens ?? '—'}</dd></div>
        <div><dt>CLI 耗时</dt><dd>{receipt.durationMs == null ? '—' : (receipt.durationMs / 1000).toFixed(2) + ' 秒'}</dd></div>
      </>}
    </dl>
    <p className="research-muted">公开输入 SHA-256 · <code>{receipt.promptSha256}</code></p>
    <p>系统提示</p><pre className="claude-prompt">{receipt.instructions}</pre>
    <p>公开输入</p><pre className="claude-prompt">{receipt.prompt}</pre>
    <details className="research-details">
      <summary>输出格式约束</summary><pre className="claude-prompt">{receipt.responseSchema}</pre>
    </details>
    <button className="secondary-button" type="button" onClick={() => download(archive)}>导出请求记录 JSON</button>
  </details>;
}
