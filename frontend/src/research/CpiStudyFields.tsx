import { useState } from 'react';
import { Link } from 'react-router';
import type { CpiStudyRequest } from './contract';

export const cpiMetricLabel = {
  headline_mom: '总体环比（季调）', headline_yoy: '总体同比（未季调）',
  core_mom: '核心环比（季调）', core_yoy: '核心同比（未季调）',
};
export const cpiModeLabel = {
  strict_archive: '严格 · 历史重建', as_operated: '严格 · 本机已采集', exploratory: '探索 · 含未验证预期',
};
export const cpiKindLabel = { consensus: '市场一致预期', nowcast: '模型即时预测' };

export function cpiRequest(data: FormData): CpiStudyRequest {
  const asOf = String(data.get('asOf') ?? '');
  return {
    // A datetime-local control has no offset. The form explicitly asks for UTC.
    asOf: asOf ? `${asOf}Z` : null,
    rolling36: data.has('rolling36'),
    startMonth: String(data.get('startMonth') ?? '2023-11'), endMonth: String(data.get('endMonth')) || null,
    metric: data.get('metric') as CpiStudyRequest['metric'],
    mode: data.get('mode') as CpiStudyRequest['mode'],
    expectationKind: data.get('expectationKind') as CpiStudyRequest['expectationKind'],
    provider: String(data.get('provider')).trim(),
  };
}

export function CpiStudyFields({ query, providers }: { query: URLSearchParams; providers: string[] }) {
  const [rolling, setRolling] = useState(query.get('rolling36') === 'true');
  return <>
    <p className="research-muted">比较 CPI 公告前后 SOXX 和 QQQ 的表现。<Link className="text-link" to="/sources">同步公告与查看数据源</Link></p>
    <label className="research-muted"><input type="checkbox" name="rolling36" checked={rolling}
      onChange={(event) => setRolling(event.target.checked)} /> 按结束月回看 36 个月</label>
    <div className="research-fields">
      <label className="research-field"><span>起始参考月</span>
        <input type="month" name="startMonth" disabled={rolling} required key={String(rolling)} defaultValue={rolling ? '' : query.get('startMonth') ?? '2023-11'} placeholder="YYYY-MM" /></label>
      <label className="research-field"><span>结束参考月（可选）</span>
        <input type="month" name="endMonth" defaultValue={query.get('endMonth') ?? ''} placeholder="YYYY-MM" /></label>
      <label className="research-field"><span>CPI 指标</span><select name="metric" defaultValue={query.get('metric') ?? 'headline_mom'}>
        {Object.entries(cpiMetricLabel).map(([id, label]) => <option key={id} value={id}>{label}</option>)}
      </select></label>
      <label className="research-field"><span>回放模式</span><select name="mode" defaultValue={query.get('mode') ?? 'strict_archive'}>
        {Object.entries(cpiModeLabel).map(([id, label]) => <option key={id} value={id}>{label}</option>)}
      </select></label>
      <label className="research-field"><span>预期类型</span><select name="expectationKind" defaultValue={query.get('expectationKind') ?? 'consensus'}>
        {Object.entries(cpiKindLabel).map(([id, label]) => <option key={id} value={id}>{label}</option>)}
      </select></label>
      <label className="research-field"><span>预期来源 ID</span>
        <input name="provider" list="cpi-providers" required maxLength={64} pattern="[A-Za-z0-9_.:\-]+" defaultValue={query.get('provider') ?? 'manual_verified'} />
        <datalist id="cpi-providers">{providers.map((provider) => <option key={provider} value={provider} />)}</datalist>
      </label>
    </div>
    <label className="research-field"><span>观察截止时间（UTC，留空用当前时间）</span>
      <input name="asOf" type="datetime-local" step="1" defaultValue={query.get('asOf')?.replace(/Z$/, '') ?? ''} /></label>
    <p className="research-muted">历史重建接受能证明公告前已公开的档案。本机模式还要求当时已采集。缺少预期仍可统计全部公告的收益。</p>
    {!!providers.length && <p className="research-muted">已归档来源 · {providers.join('、')}</p>}
  </>;
}
