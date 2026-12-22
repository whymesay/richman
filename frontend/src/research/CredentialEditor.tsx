import { clearRecentPrices } from '../stocks/recentQuotes';
import { useState } from 'react';
import type { FormEvent } from 'react';
import { ArrowUpRight } from 'lucide-react';
import { Link, useSearchParams } from 'react-router';
import { safeSourceUrl } from '../shared/display';
import { writeResearch } from './api';
import type { CredentialProvider, Settings } from './contract';
import { markets, providerIds, providers } from './feedCatalog';
import { Feedback, useResearchAction } from './ui';

function Guide({ provider, settings }: { provider: CredentialProvider; settings: Settings }) {
  const guide = providers[provider];
  const url = safeSourceUrl(guide.url);
  const routes = markets.flatMap(([key, name]) => {
    const index = settings.feedRoutes?.[key]?.indexOf(provider) ?? -1;
    return index < 0 ? [] : [name + (index ? ' · 第 ' + (index + 1) + ' 顺位' : ' · 首选')];
  });
  const adjustable = Object.values(settings.feedChoices ?? {}).some(choices => choices.includes(provider));
  return <section className="credential-guide" aria-label={guide.name + ' 接入说明'}>
    <div><strong>{guide.access}</strong>
      {url && <a className="text-link" href={url} target="_blank" rel="noreferrer">
        官方说明<ArrowUpRight size={14} aria-hidden="true" /></a>}
    </div>
    <p>{guide.description}{' '}{provider === 'openai' || provider === 'local_model' ?
      <Link className="text-link" to="/settings?section=models">设置模型</Link> :
      <Link className="text-link" to="/settings?section=sources">查看调用顺序</Link>}</p>
    {settings.dataMode === 'demo' ? <small>当前为样例模式，请勿输入真实密钥。</small> :
      routes.length ? <small>当前顺序 · {routes.join('、')}</small> :
      adjustable && <small>尚未加入调用顺序，可在数据源优先级中添加。</small>}
  </section>;
}

export function CredentialEditor({ settings }: { settings: Settings }) {
  const { credentials } = settings;
  const [query, setQuery] = useSearchParams();
  const provider = providerIds.find(id => id === query.get('provider')) ?? 'alpaca';
  const [clearing, setClearing] = useState(false);
  const task = useResearchAction();
  const configured = credentials.includes(provider);
  const alpaca = provider === 'alpaca';
  const path = `/settings/credentials/${provider}`;

  function save(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const form = event.currentTarget;
    const fields = new FormData(form);
    void task.execute(async () => {
      setClearing(false);
      await writeResearch(path, { key: fields.get('key'), ...(alpaca && { secret: fields.get('secret') }) }, 'PUT');
      clearRecentPrices();
      form.reset();
      await task.refresh();
    }, '凭据已保存。');
  }

  return <div className="research-form">
    <label className="research-field"><span>供应商</span><select value={provider} disabled={task.busy}
      onChange={(event) => {
        const next = new URLSearchParams(query);
        next.set('provider', event.currentTarget.value);
        setQuery(next, { replace: true, preventScrollReset: true });
        task.clearFeedback();
      }}>
      {providerIds.map((id) => <option value={id} key={id}>
        {providers[id].name} · {credentials.includes(id) ? '已配置' : '未配置'}
      </option>)}
    </select></label>
    <Guide provider={provider} settings={settings} />
    <form className="research-form" method="post" onSubmit={save} onChange={task.clearProblem}>
      <label className="research-field"><span>{alpaca ? 'API Key ID' : 'API Key'}</span>
        <input key={provider} name="key" type="password" autoComplete="new-password" required pattern={String.raw`.*\S.*`} disabled={task.busy} />
      </label>
      {alpaca && <label className="research-field"><span>API Secret</span>
        <input name="secret" type="password" autoComplete="new-password" required pattern={String.raw`.*\S.*`} disabled={task.busy} />
      </label>}
      <div className="research-actions">
        <button type="submit" className="research-primary" aria-busy={task.busy && !clearing} disabled={task.busy}>
          {task.busy && !clearing ? '正在保存凭据…' : configured ? '更新凭据' : '保存凭据'}</button>
        {configured && <button type="button" className="secondary-button" aria-busy={task.busy && clearing} disabled={task.busy} onClick={(event) => {
          const form = event.currentTarget.form;
          void task.execute(async () => {
            setClearing(true);
            await writeResearch(path, undefined, 'DELETE');
            clearRecentPrices();
            form?.reset();
            await task.refresh();
          }, '凭据已清除。');
        }}>{task.busy && clearing ? '正在清除凭据…' : '清除凭据'}</button>}
      </div>
      <Feedback {...task} />
    </form>
  </div>;
}
