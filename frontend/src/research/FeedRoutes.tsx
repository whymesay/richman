import { Fragment, useId, useRef, useState } from 'react';
import {
  ArrowDown, ArrowRight, ArrowUp, ArrowUpRight, ChevronRight, KeyRound, LockKeyhole, Plus, RotateCcw, SlidersHorizontal, X,
} from 'lucide-react';
import { Link } from 'react-router';
import { saveFeedOrder } from './api';
import { markets, providerIds, providers } from './feedCatalog';
import type { Settings } from './contract';
import { Feedback, sourceLabel, useResearchAction } from './ui';
import './feed-routes.css';

const optional = providerIds.filter(key => key !== 'openai' && key !== 'local_model');
const publicVendors = new Set(['coinbase', 'yfinance', 'okx', 'binance', 'frankfurter', 'polymarket', 'alphapilot']);

function access(vendor: string, settings: Settings) {
  if (vendor === 'demo') return { label: '样例', state: 'sample' };
  if (settings.credentials.some(name => name === vendor)) return { label: '已存密钥', state: 'key' };
  if (publicVendors.has(vendor) || (settings.dataMode === 'live' && vendor === 'fred')) {
    return { label: '公开', state: 'public' };
  }
  if (vendor === 'aihot' || vendor === 'sec_edgar') return settings.configured.includes(sourceLabel[vendor])
    ? { label: '已配置', state: 'key' } : { label: '待启用', state: 'off' };
  return { label: '缺密钥', state: 'off' };
}

function Vendor({ vendor, settings }: { vendor: string; settings: Settings }) {
  const { label, state } = access(vendor, settings);
  return <span className="feed-vendor" data-access={state}>
    <span>{sourceLabel[vendor] ?? vendor}</span>{state !== 'sample' && <small>{label}</small>}
  </span>;
}

function FeedEditor({ feed, title, settings }: { feed: string; title: string; settings: Settings }) {
  const dialog = useRef<HTMLDialogElement>(null);
  const [draft, setDraft] = useState<string[]>([]);
  const [previous, setPrevious] = useState<string[] | null>(null);
  const id = useId();
  const task = useResearchAction();
  const options = settings.feedChoices[feed];
  const saved = settings.feedRoutes[feed] ?? [];
  const name = `调整${title}优先级`;
  const available = options.filter(vendor => !draft.includes(vendor));
  const publicOnly = [...draft, ...available].filter(vendor =>
    publicVendors.has(vendor) || (settings.dataMode === 'live' && vendor === 'fred'));
  const ready = draft.some(vendor => access(vendor, settings).state !== 'off' || vendor === 'aihot' || vendor === 'sec_edgar');

  function open() {
    task.clearFeedback();
    setPrevious(settings.feedOverrides.includes(feed) ? saved : null);
    setDraft(saved);
    dialog.current?.showModal();
  }
  function move(index: number, offset: number) {
    const copy = [...draft];
    copy.splice(index + offset, 0, ...copy.splice(index, 1));
    setDraft(copy);
  }
  function save(vendors: string[] | null) {
    void task.execute(async () => {
      await saveFeedOrder(feed, { vendors, previous });
      await task.refresh();
      dialog.current?.close();
    });
  }

  return <>
    <button type="button" className="icon-control" title={name} aria-label={name} aria-haspopup="dialog" onClick={open}>
      <SlidersHorizontal size={16} aria-hidden="true" />
    </button>
    <dialog ref={dialog} className="ui-dialog feed-editor" aria-labelledby={id}
      onCancel={event => { if (task.busy) event.preventDefault(); }}>
      <header className="ui-dialog-head">
        <h2 id={id}>{name}</h2>
        <button type="button" disabled={task.busy} className="icon-control" aria-label="关闭优先级设置" onClick={() => dialog.current?.close()}>
          <X size={19} aria-hidden="true" />
        </button>
      </header>
      <div className="ui-dialog-body">
        <p className="research-note">从上到下依次尝试。缺少凭据的来源会被跳过，已配置的服务可能计入套餐用量。</p>
        {options.includes('alphapilot') && <p className="research-muted">
          添加 AlphaPilot 后，研究会读取美股财报和指数成分并计算选股分。首次使用会下载全市场文件，日线每年约 80 MB。保留 Yahoo Finance 可继续查看分时。
        </p>}
        <div className="feed-editor-line">
          <h3>调用顺序</h3>
          {publicOnly.length > 0 && <button type="button" className="text-link" onClick={() => setDraft(publicOnly)}
            disabled={task.busy}>只用公开来源</button>}
        </div>
        <ol className="feed-order">
          {draft.map((vendor, i) => {
            const provider = sourceLabel[vendor] ?? vendor;
            return <li key={vendor}>
              <span>{i + 1}</span>
              <Vendor vendor={vendor} settings={settings} />
              <div className="feed-editor-controls">
                <button type="button" className="icon-control" disabled={!i || task.busy} aria-label={`上移 ${provider}`}
                  onClick={() => move(i, -1)}><ArrowUp size={15} aria-hidden="true" /></button>
                <button type="button" className="icon-control" disabled={i === draft.length - 1 || task.busy} aria-label={`下移 ${provider}`}
                  onClick={() => move(i, 1)}><ArrowDown size={15} aria-hidden="true" /></button>
                <button type="button" className="icon-control" disabled={task.busy} aria-label={`移出 ${provider}`}
                  onClick={() => setDraft(draft.filter(item => item !== vendor))}><X size={15} aria-hidden="true" /></button>
              </div>
            </li>;
          })}
        </ol>
        {!draft.length ? <p className="feed-note">请至少选择一个来源。</p> :
          !ready && <p role="status" className="feed-note">当前顺序没有可用来源，请添加公开来源或先配置密钥。</p>}
        {available.length > 0 && <>
          <h3>添加备选</h3>
          <div className="feed-add">
            {available.map(vendor => <button key={vendor} type="button" className="secondary-button"
              disabled={task.busy} onClick={() => setDraft([...draft, vendor])}>
              <Plus size={14} aria-hidden="true" /><Vendor vendor={vendor} settings={settings} />
            </button>)}
          </div>
        </>}
        <p className="research-muted">{feed === 'prediction' ? '保存后需重启后端，预测市场才会使用新的顺序。' :
          '保存后对新请求生效。已生成的报告和已打开的推送连接保留原来源。'}</p>
        <Feedback {...task} />
      </div>
      <footer className="ui-dialog-actions">
        {previous && <button type="button" className="button-quiet" disabled={task.busy} onClick={() => save(null)}>
          <RotateCcw size={15} aria-hidden="true" />恢复默认
        </button>}
        <button type="button" className="research-primary" aria-busy={task.busy} disabled={!ready || task.busy}
          onClick={() => save(draft)}>{task.busy ? '正在保存…' : '保存顺序'}</button>
      </footer>
    </dialog>
  </>;
}

export function FeedRoutes({ settings, prioritiesOnly = false }: { settings: Settings; prioritiesOnly?: boolean }) {
  if (!settings.feedRoutes || !settings.feedChoices || !settings.feedOverrides || !settings.dataMode) {
    return <p className="research-muted">当前服务未提供数据源顺序。更新后端后即可调整。</p>;
  }
  const demo = settings.dataMode === 'demo';
  return <div className={prioritiesOnly ? 'source-routes priorities-only' : 'source-routes'}>
    <section className="research-panel route-priorities" aria-labelledby="route-title">
      <header className="research-panel-heading">
        <h2 id="route-title">数据源优先级</h2>
        <span className="research-tag" data-state={demo ? 'empty' : 'fresh'}>{demo ? '样例模式' : '真实数据模式'}</span>
      </header>
      <p className="research-note">{demo ? '样例模式下保留部署配置。启用真实数据模式后，可在此调整各类来源。'
        : '从左到右依次尝试，跳过未配置的来源。默认优先使用无需密钥的公开接口，日线按整组切换。'}</p>
      <ul className="route-list">
        {markets.map(([feed, title, Icon]) => {
          const route = settings.feedRoutes[feed] ?? [];
          return <li key={feed}>
            <div className="route-title"><Icon size={17} aria-hidden="true" /><strong>{title}</strong></div>
            <div className="route-vendors">{route.length ? route.map((vendor, i) => <Fragment key={vendor}>
              {i > 0 && <ArrowRight size={13} aria-hidden="true" />}
              <Vendor vendor={vendor} settings={settings} />
            </Fragment>) : <span className="research-muted">未启用</span>}</div>
            {settings.feedChoices[feed] ? <FeedEditor feed={feed} title={title} settings={settings} /> :
              <span className="feed-locked" title="由部署配置决定"><LockKeyhole size={14} aria-hidden="true" /><span className="sr-only">由部署配置决定</span></span>}
          </li>;
        })}
      </ul>
      <p className="research-muted route-explain">
        <LockKeyhole size={13} aria-hidden="true" />锁定项由部署配置管理。预测市场顺序重启后端后生效。密钥状态仅表示已保存。
      </p>
      <p className="research-muted">在<Link className="text-link" to="/settings?section=features">功能开关</Link>启用 AIHOT，在<Link className="text-link" to="/settings?section=news">新闻与披露</Link>设置查询词和 SEC EDGAR。</p>
    </section>
    {!prioritiesOnly && <section className="research-panel optional-feeds" aria-labelledby="optional-title">
      <header className="research-panel-heading">
        <h2 id="optional-title">可选 API</h2>
        <Link to="/settings#api-credentials" className="text-link">管理凭据<ArrowUpRight size={14} aria-hidden="true" /></Link>
      </header>
      <p className="research-note">点击供应商查看用途、权限和配置方式。</p>
      <ul>{optional.map(key => <li key={key}>
        <Link to={`/settings?provider=${encodeURIComponent(key)}#api-credentials`}>
          <KeyRound size={16} aria-hidden="true" />
          <span><strong>{providers[key].name}</strong><small>{providers[key].purpose}</small></span>
          {settings.credentials.includes(key) ? <span className="feed-configured">已保存</span> :
            <small className="feed-access">{providers[key].access}</small>}
          <ChevronRight size={15} aria-hidden="true" />
        </Link>
      </li>)}</ul>
    </section>}
  </div>;
}
