import { useState } from 'react';
import { issuerReports, isCompany } from './api';
import type { ClaudeResult, Packet, ResearchBoard } from './contract';

function toolTopic({ demo, facts, focus, subject }: Packet) {
  if (demo || !facts.length || facts.some(row => row.source === 'sec_edgar')) return null;
  if (!isCompany(focus)) return focus;
  if (!issuerReports.includes(subject)) return null;
  return subject.slice(5) + (focus === 'quality' ? '' : '.' + focus);
}

function ToolArguments({ value }: { value: string }) {
  const [message, setMessage] = useState('');
  async function copy() {
    try {
      await navigator.clipboard.writeText(value);
      setMessage('已复制参数');
    } catch {
      setMessage('请直接选择上方参数复制');
    }
  }
  return <>
    <pre className="claude-prompt" aria-label="public_snapshot 工具参数">{value}</pre>
    <div className="research-actions">
      <button type="button" className="secondary-button" onClick={() => void copy()}>复制 MCP 参数</button>
      <span role="status" className="research-muted">{message}</span>
    </div>
  </>;
}

export function BundleTool({ board, area }: { board: ResearchBoard; area: number }) {
  const topic = (['all', 'macro', 'capital', 'earnings'] as const)[area];
  const version = board.mcpChecks?.[topic];
  if (!version || !/^[a-f0-9]{64}$/.test(version)) return null;
  const args = JSON.stringify({ topic, view: 'check', version });
  return <details className="research-details claude-tool">
    <summary>用 Claude Code 批量核对版本 · 只生成 MCP 参数</summary>
    <p className="research-note">将下方参数交给已连接 richman-public 的客户端，用 public_snapshot 一次核对
      {['全部主题', '宏观与政策', '资金与持仓', '财报分析'][area]}。仅比较公开输入，不包含历史补录、模型结论和账户信息。</p>
    <ToolArguments key={args} value={args} />
    <p className="research-muted">unchanged 表示公开输入未变，仍需留意 issues 中的同步异常。
      changed 时用同一 topic 和 index 视图查看各主题版本，再按需取数。此处不调用模型，外部客户端单独计费。</p>
  </details>;
}

export function PublicTool({ packet, prompt, result }: { packet: Packet; prompt: string; result?: ClaudeResult | null }) {
  const [refs, select] = useState<string[]>([]);
  const [version, setVersion] = useState<string | null>(null);
  const topic = toolTopic(packet);
  if (!topic || !prompt) return null;

  async function digest() {
    if (version !== null) return;
    try {
      const hash = await crypto.subtle.digest('SHA-256', new TextEncoder().encode(prompt));
      setVersion(Array.from(new Uint8Array(hash), v => v.toString(16).padStart(2, '0')).join(''));
    } catch {
      setVersion('');
    }
  }
  const args = JSON.stringify(refs.length ? { topic, view: 'select', version, refs } : { topic, view: 'check', version });
  return <details className="research-details claude-tool" onToggle={event => {
    if (event.currentTarget.open) void digest();
  }}>
    <summary>在 Claude Code 中核对公开证据 · 只生成 MCP 参数</summary>
    <p className="research-muted">适用于已接入 richman-public 的客户端。未选编号时只查版本，最多选择 16 条。
      此处不会打开客户端或调用模型。外部客户端的模型费用单独计算。</p>
    <div className="research-actions claude-topics">
      <button type="button" className="secondary-button" aria-pressed={!refs.length} onClick={() => select([])}>仅查版本</button>
      {result && ([
        ['主要观察', result.reading.observation], ['反向解释', result.reading.counterpoint], ['后续核查', result.reading.nextCheck],
      ] as const).map(([label, claim]) => <button key={label} type="button" className="secondary-button"
        onClick={() => select(claim.refs)}>选取{label}引用</button>)}
    </div>
    <div className="research-actions claude-topics" role="group" aria-label="选取 MCP 证据编号">
      {packet.facts.map((fact, i) => {
        const ref = 'E' + (i + 1);
        const on = refs.includes(ref);
        return <button type="button" key={ref} aria-pressed={on} className="secondary-button"
          disabled={!on && refs.length >= 16} title={fact.label + ' · ' + fact.date}
          onClick={() => select(on ? refs.filter(code => code !== ref) : refs.concat(ref))}>{ref}</button>;
      })}
    </div>
    <p className="research-note">{refs.length ? '已选 ' + refs.length + ' 条 · ' + refs.map(ref =>
      ref + ' ' + packet.facts[Number(ref.slice(1)) - 1].label).join('、') : '只核对证据版本，不取数值。'}</p>
    {version ? <ToolArguments key={args} value={args} /> : version === '' ?
      <p role="alert">浏览器无法核对公开输入版本，请使用本机安全连接。</p> : null}
    <p className="research-muted">用 public_snapshot 查询当前公开缓存。若返回 changed，请重新查看证据表。
      新版的编号可能不同，原留档仍可在此查阅。</p>
  </details>;
}
