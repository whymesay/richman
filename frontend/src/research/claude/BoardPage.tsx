import { useState } from 'react';
import { Link, useLoaderData, useRevalidator, useSearchParams } from 'react-router';
import { RefreshCw, Star } from 'lucide-react';
import { UtcTime } from '../../shared/display';
import { PageHeading } from '../../shared/page-heading';
import { StatePanel } from '../../shared/states';
import { labelSymbol, Panel } from '../ui';
import { historyPath, isCompany, path, reviewPath } from './api';
import type { loadBoard } from './api';
import type { BoardTopic, PublicFact } from './contract';
import { highlightAmount, selectHighlights } from './Highlights';
import { directions, topics } from './topics';
import { BoardCosts } from './BoardCosts';
import { useBoardWatch } from './boardWatch';
import { RollingBoard } from './RollingBoard';
import { BundleTool } from './PublicTool';
import './claude.css';

const states = {
  reusable: '可复用', changed: '证据有变化', same_data: '同证据旧版',
  available: '仅有数据', missing: '暂无数据', blocked: '暂缓研判',
} as const;
const order: BoardTopic['state'][] = ['changed', 'reusable', 'same_data', 'available', 'blocked', 'missing'];

function metricPeriod(fact: PublicFact, showStart: boolean) {
  const monthly = ['fred:CPIAUCSL', 'fred:UNRATE', 'treasury_tic'].includes(fact.source);
  const date = (day: string) => monthly ? day.slice(0, 7) : day;
  return fact.start && showStart ? date(fact.start) + ' 至 ' + date(fact.date) : date(fact.date);
}

function TopicRow({ row, watch }: { row: BoardTopic; watch: ReturnType<typeof useBoardWatch> }) {
  const { packet, reference, state } = row;
  const company = isCompany(packet.focus);
  const query = new URLSearchParams({ focus: packet.focus });
  if (company) query.set('instrument', packet.subject);
  const href = path + '?' + query;
  const title = (company ? labelSymbol(packet.subject) + ' · ' : '') + topics[packet.focus];
  const watching = watch.marks.has(row.id);
  const changed = watch.status(row);
  const compare = state === 'changed' && reference;
  const aggregate = packet.focus === 'profitBridge' || packet.focus === 'perShare';
  const metrics = aggregate
    ? packet.facts.filter(f => f.label.endsWith('同比增减')).map(f => [f.label, f] as const)
    : selectHighlights(packet);
  const showStart = !company && !aggregate;
  const periods = new Set(metrics.flatMap(([, fact]) => fact ? [metricPeriod(fact, showStart)] : []));
  return <article className="board-row">
    <div>
      <div className="board-title">
        <button type="button" aria-label={'关注' + title} aria-pressed={watching}
          title={watching ? '取消关注' : '关注并记住当前证据版本'} onClick={() => watch.save(row, watching)}>
          <Star size={16} fill={watching ? 'currentColor' : 'none'} aria-hidden="true" />
        </button>
        <h3><Link className="text-link" to={href}>{title}</Link></h3>
      </div>
      <span className="research-tag" data-tone={state === 'changed' || state === 'blocked' ? 'warn' : undefined}>
        {states[state]}
      </span>
      {periods.size === 1 && <small>{[...periods][0]}</small>}
      {row.relatedClaims > 0 && <small><Link className="text-link" to={href + '#related'}>{row.relatedClaims} 段引用完全匹配</Link></small>}
      {row.feedState === 'unavailable' && <small>上次同步失败</small>}
      {row.feedState === 'refreshing' && <small>正在同步</small>}
      {changed && <div className="board-changes">
        <span className="research-tag" data-tone="warn">{changed}</span>
        {row.evidenceVersion && watch.canMark(row) && <button type="button" className="button-quiet"
          onClick={() => watch.save(row)}>标为已核对</button>}
      </div>}
    </div>
    {packet.facts.length ? <dl>
      {metrics.map(([label, fact]) => <div key={label}>
        <dt>{label}</dt>
        <dd>{fact ? highlightAmount(fact) : '—'}</dd>
        {fact && periods.size !== 1 && <small>{metricPeriod(fact, showStart)}</small>}
      </div>)}
    </dl> : <p className="research-muted">{state === 'blocked' ? '暂不列示，请打开主题核对证据状态。' : '打开主题查看所需数据源。'}</p>}
    <div className="board-actions">
      {compare && <Link className="text-link" to={href + '&compare=' + encodeURIComponent(reference.id) + '#claude-comparison'}>对照证据</Link>}
      {reference && <>
        <Link className="text-link" to={historyPath(reference.id)}>{state === 'reusable' ? '阅读原研报' : '上次研报'}</Link>
        <small>{reference.model}</small>
      </>}
      {row.promptBytes !== null && <small>{packet.facts.length} 项 · {row.promptBytes.toLocaleString()} 字节</small>}
    </div>
  </article>;
}

export function BoardPage() {
  const board = useLoaderData<typeof loadBoard>();
  const [query, setQuery] = useSearchParams();
  const revalidator = useRevalidator();
  const [summary, setSummary] = useState('');
  const watch = useBoardWatch(board.asOf);
  const area = Number(query.get('area') || 0);
  const group = directions[area - 1];
  const state = order.find(key => key === query.get('state'));
  const scope = query.get('watch');
  const watching = scope === 'saved' || scope === 'changed';
  const direction = board.topics.filter(r => !group || group[1].some(f => f === r.packet.focus));
  const saved = direction.filter(row => watch.marks.has(row.id));
  const changes = saved.filter(row => watch.status(row));
  const inGroup = scope === 'saved' ? saved : scope === 'changed' ? changes : direction;
  const rows = inGroup.filter(r => !state || r.state === state).sort((a, b) =>
    order.indexOf(a.state) - order.indexOf(b.state) || a.packet.subject.localeCompare(b.packet.subject, 'zh-CN'));
  function change(key: string, value: string, resetState = false) {
    if ((query.get(key) ?? '') === value && !resetState) return;
    const next = new URLSearchParams(query);
    if (resetState) next.delete('state');
    if (value) next.set(key, value);
    else next.delete(key);
    setQuery(next, { preventScrollReset: true, flushSync: true });
  }
  return <>
    <PageHeading title="投研速览" description="按主题查看公开指标和可复用的研报。读取本机归档，不触发外部请求。">
      <Link className="research-ghost-link" to="/workspace/radar">主动预警</Link>
      <Link className="research-ghost-link" to={reviewPath}>研判复核</Link>
      <Link className="research-ghost-link" to={path}>公开数据研判</Link>
    </PageHeading>
    <div className="research-stack claude-desk">
      <div className="research-actions board-filters">
        <label className="research-field">研究方向
          <select value={group ? String(area) : ''} onChange={event => change('area', event.currentTarget.value)}>
            <option value="">全部方向</option>
            {directions.map(([name], i) => <option key={name} value={i + 1}>{name}</option>)}
          </select>
        </label>
        {!board.demo && <label className="research-field">关注范围
          <select value={watching ? scope : ''} onChange={event => change('watch', event.currentTarget.value)}>
            <option value="">所有主题 {direction.length}</option>
            <option value="saved">已关注 {saved.length}</option>
            <option value="changed">关注有变化 {changes.length}</option>
          </select>
        </label>}
        <button type="button" className="secondary-button" disabled={revalidator.state !== 'idle'}
          onClick={() => void revalidator.revalidate()}><RefreshCw size={15} aria-hidden="true" />重读归档</button>
        <span className="research-muted">核对时间 <UtcTime value={board.asOf} /></span>
      </div>
      {board.demo ? <StatePanel title="演示模式" description="离线演示不读取真实数据或模型留档。" />
        : !board.consistent ? <StatePanel title="同步期间归档有变化" description="请在同步完成后重读归档。" />
        : <Panel title="研究主题">
          {!watch.saved && <p role="alert" className="research-note">无法读写浏览器存储，关注变更仅在当前页面有效。</p>}
          {(watching || changes.length > 0) && <p className="research-note">
            {changes.length > 0 && <>本方向有 {changes.length} 个关注主题待核对。{(scope !== 'changed' || state) &&
              <button type="button" className="button-quiet" onClick={() => change('watch', 'changed', true)}>查看变化</button>}</>}
            点击星标关注，仅在此浏览器记录主题、证据版本和核对时间。重读归档时对比，标为已核对后以当前证据为准。
          </p>}
          <div className="research-actions claude-topics board-states">
            <button type="button" className="secondary-button" aria-pressed={!state} onClick={() => change('state', '')}>全部 {inGroup.length}</button>
            {order.filter(key => key === state || inGroup.some(r => r.state === key)).map(key => <button key={key} type="button" className="secondary-button" aria-pressed={key === state}
              onClick={() => change('state', key)}>{states[key]} {inGroup.filter(r => r.state === key).length}</button>)}
          </div>
          <p className="research-muted">可复用表示当前证据、问题和模型配置命中留档。同证据旧版仍可免费阅读。
            数据分属不同期间，输入大小按公开 JSON 统计。</p>
          {summary && <p className="research-note" role="status">{summary}</p>}
          {board.plan && rows.length > 0 && <BoardCosts plan={board.plan} rows={rows}
            scope={board.asOf + query.toString()} report={setSummary} />}
          {!state && !watching && rows.length > 0 && <BundleTool board={board} area={group ? area : 0} />}
          <RollingBoard rows={rows} asOf={board.asOf} />
          {!rows.length && <p className="research-note">该筛选下暂无研究主题。</p>}
          {rows.map(row => <TopicRow key={row.id} row={row} watch={watch} />)}
        </Panel>}
    </div>
  </>;
}
