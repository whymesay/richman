import { useId, useState } from 'react';
import { SearchField } from '../shared/search-field';
import { StatePanel } from '../shared/states';
import { Notice } from '../shared/surfaces';
import type { Instrument, SourceMeta } from '../stocks/contract';
import { instrumentMatch } from '../stocks/instrumentSearch';
import { writeResearch } from './api';
import type { Settings } from './contract';
import { DataTable, Feedback, Panel, sourceLabel, useResearchAction } from './ui';

export function WatchlistPanel({ settings, instruments }: { settings: Pick<Settings, 'instruments' | 'unknownInstruments'>; instruments: Instrument[] }) {
  const [query, setQuery] = useState('');
  const searchId = useId();
  const [checked, setChecked] = useState<{ id: string; source?: string } | null>(null);
  const task = useResearchAction();
  const search = query.trim();
  const matches = search ? instruments.filter((item) => instrumentMatch(item, search)) : [];
  return <Panel title="关注标的" action={<span className="research-tag" data-tone="quiet">{settings.instruments.length} 项</span>}>
    {settings.instruments.length > 0 ? <ul className="research-list research-chip-list" aria-label="当前关注">
      {settings.instruments.map((id) => <li key={id}><span className="research-tag" data-tone="quiet">{id}</span></li>)}
    </ul> : <p className="research-note">暂无关注标的。</p>}
    {settings.unknownInstruments.length > 0 && <Notice tone="error" announce="assertive">
      关注列表中的标的 {settings.unknownInstruments.join('、')} 未注册。
    </Notice>}
    <div className="research-field"><label htmlFor={searchId}>搜索标的</label>
      <SearchField id={searchId} value={query} onValueChange={setQuery} maxLength={120} placeholder="代码、名称或标的 ID" />
    </div>
    {search && (matches.length ? <DataTable caption="匹配的标的" labels={['标的', '交易所', '币种', '关注']}>
      {matches.map((item) => <tr key={item.id}>
        <th scope="row">{item.symbol} · {item.name}</th><td>{item.mic ?? '加密现货'}</td><td>{item.currency}</td>
        <td>{settings.instruments.includes(item.id) ? '已关注' : <button className="research-primary" type="button"
          aria-label={`${task.busy && checked?.id === item.id ? '正在验证' : '验证并添加'} ${item.symbol}`}
          aria-busy={task.busy && checked?.id === item.id} disabled={task.busy} onClick={() => void task.execute(async () => {
            setChecked({ id: item.id });
            const source = await writeResearch<SourceMeta>('/settings/watchlist', { instrumentId: item.id });
            await task.refresh();
            setChecked({ id: item.id, source: sourceLabel[source.source] ?? source.source });
          })}>{task.busy && checked?.id === item.id ? '正在验证…' : '验证并添加'}</button>}</td>
      </tr>)}
    </DataTable> : <StatePanel layout="compact" title="未找到已注册标的" announce="polite" />)}
    {task.busy ? <Notice announce="polite">正在验证行情来源…</Notice> :
      <Feedback message={checked?.source ? `已关注 ${checked.id}，行情来源为${checked.source}。` : undefined}
        problem={task.problem && checked ? `${checked.id} ${task.problem}` : undefined} />}
  </Panel>;
}
