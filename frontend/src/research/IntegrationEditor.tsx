import { useEffect, useRef, useState } from 'react';
import type { FormEvent } from 'react';
import { LockKeyhole, X } from 'lucide-react';
import { Link } from 'react-router';
import { UtcTime } from '../shared/display';
import { RefreshNotice, usePageRefresh } from '../shared/pageRefresh';
import { Notice } from '../shared/surfaces';
import { SearchField } from '../shared/search-field';
import { readModelHistory, saveIntegrations, writeResearch } from './api';
import type { IntegrationEdit, IntegrationField, Integrations, ModelDiagnostic, ReportSummary, Settings } from './contract';
import { reportPath } from './researchActions';
import { Feedback, modelDiagnosticLabel, Panel, periodLabel, useResearchAction } from './ui';

interface Field {
  key: string;
  label: string;
  type?: 'url' | 'json' | 'seconds' | 'tokens' | 'switch' | 'derivatives' | 'claude-profile';
  placeholder?: string;
  hint?: string;
  restart?: boolean;
  wide?: boolean;
}

interface Group {
  title: string;
  description: string;
  fields: Field[];
}

const groups: Record<string, Group> = {
  features: {
    title: '功能开关',
    description: '保存后应用到新请求和后台任务。关闭功能会停止后续调度，已开始的任务会完成。',
    fields: [
      { key: 'researchAuto', label: '后台自动研究', type: 'switch',
        hint: '自动采集行情、新闻和财报，生成研究报告。配置兼容研究模型后，系统还会根据新证据自主选题和复核，可能立即产生多次调用。可在「自动研究任务」单独暂停。' },
      { key: 'researchDerivatives', label: '加密衍生品', type: 'derivatives', wide: true,
        hint: '启用后读取 BTC 和 ETH 永续标记价格、资金费率与未平仓量。' },
      { key: 'equityDirectory', label: '扩展美股目录', type: 'switch',
        hint: '仅在真实数据模式下搜索并添加目录外的美股。' },
      { key: 'claudeEnabled', label: 'Claude 研究', type: 'switch',
        hint: '允许 Claude 研究模型参与公开研判和公司研究。' },
      { key: 'claudeProfile', label: 'Claude 连接方式', type: 'claude-profile',
        hint: 'direct 使用已安装的 Claude，local_gateway 使用本机 Claude 网关。' },
      { key: 'claudeModel', label: 'Claude 模型路由', placeholder: '例如 claude-sonnet-4-5',
        hint: '留空使用本机 Claude 配置中的默认模型。' },
      { key: 'claudeAcpCommand', label: 'Claude ACP 适配器', placeholder: 'claude-agent-acp',
        hint: '留空自动查找 claude-agent-acp。' },
      { key: 'claudeAcpArgs', label: 'ACP 参数', placeholder: '按 shell 语法填写', wide: true },
      { key: 'companyAgent', label: '公司自动研究', type: 'switch',
        hint: '自动跟踪持仓、自选和固定公司，可能消耗已配置模型的调用额度。' },
      { key: 'quoteAlertsEnabled', label: '最新价提醒', type: 'switch', wide: true,
        hint: '正式版仅对已启用的最新价规则查询报价。每轮结束 60 秒后再检查，美股限常规交易时段，加密资产全天。关闭网页后仍运行，可能占用行情源额度。仅记录站内提醒。' },
      { key: 'radarEnabled', label: '主动预警', type: 'switch',
        hint: '按主动预警页的计划和额度采集公开信号、生成预警。该页可单独暂停采集。' },
      { key: 'newsArchiveEnabled', label: '新闻正文归档', type: 'switch', wide: true,
        hint: '正式版将公开原文归档在本机。持续自主研究可在正文入库后跟进相关标的，并向配置的模型发送摘录。关闭后停止采集和补采，旧版本仍可检索。' },
      { key: 'aihotEnabled', label: 'AIHOT 官方订阅', type: 'switch', wide: true,
        hint: '需开启主动预警。使用预警的数据额度采集美联储、美国能源信息署、英伟达、Google Cloud 和 Azure 的官方订阅。关闭后保留历史记录。' },
    ],
  },
  models: {
    title: '研究模型',
    description: '自部署服务需兼容 OpenAI Chat Completions。填写地址和模型名后，研究报告与工作台会向该服务发送研究证据。',
    fields: [
      { key: 'localModelUrl', label: '自部署服务地址', type: 'url', placeholder: 'http://127.0.0.1:11434/v1',
        hint: '默认信任回环地址和 host.docker.internal。其他主机须在部署环境中授权。' },
      { key: 'localModel', label: '自部署模型名', placeholder: '例如 qwen3:8b', hint: '模型需支持 JSON 输出。清空地址与模型名可停用解读。' },
      { key: 'localModelReviewer', label: '自主研究复核模型', placeholder: '留空时沿用研究模型', wide: true,
        hint: '可选。填写同一服务的另一模型名，沿用地址和凭据。仅用于自主研究及多轮验收的反证复核。两阶段须返回不同模型名，否则暂停发布。' },
      { key: 'localModelTimeoutSeconds', label: '请求超时（秒）', type: 'seconds',
        hint: '从发出请求到收到完整回复的总时限。填写大于 0 的秒数。超时的研究报告会采用本地规则。' },
      { key: 'localModelMaxTokens', label: '生成上限（Token）', type: 'tokens',
        placeholder: '默认不限',
        hint: '留空时不设置输出上限。填写正整数对应 max_tokens，仅限制单次回复。模型服务仍有自身的上下文和输出限制。' },
      { key: 'openaiModel', label: 'OpenAI 模型名', hint: '仅用于单标的云端解读，需要 OpenAI 凭据。', wide: true },
    ],
  },
  news: {
    title: '新闻与披露',
    description: 'AIHOT 从本机已采集的官方订阅中匹配标的新闻。SEC EDGAR 与公开 RSS 订阅为研究报告提供公告与资讯。',
    fields: [
      { key: 'newsDailyLimit', label: '正文每日请求上限', type: 'tokens',
        hint: '每天 1 至 5000 次，按 UTC 计数。重定向与重试均计入。' },
      { key: 'newsIntervalSeconds', label: '正文采集间隔（秒）', type: 'tokens',
        hint: '每轮处理一篇，间隔 3 至 3600 秒。订阅自带的正文直接归档。' },
      { key: 'aihotQueries', label: 'AIHOT 查询词', type: 'json', placeholder: '{"XNAS:MU":"Micron"}',
        hint: '可选。将标的 ID 映射到 2 至 200 个字符的查询词，匹配近七天的已发布标题。查询词仅在本机使用。' },
      { key: 'secUserAgent', label: 'SEC User-Agent', placeholder: 'Richman contact@example.com',
        hint: '填写应用名称与联系邮箱，使用英文字符。' },
      { key: 'secCiks', label: 'SEC 公司编号（CIK）', type: 'json', placeholder: '{"XNAS:MU":"723125"}',
        hint: '最多 6 家公司。CIK 为 1 至 10 位正整数，留空默认使用 AAPL 和 MU。' },
      { key: 'researchRss', label: 'RSS / Atom 订阅', type: 'json', wide: true,
        placeholder: '[{"name":"Micron IR","url":"https://investors.micron.com/rss/pressrelease.aspx","nature":"official","instruments":["XNAS:MU"]}]',
        hint: '最多 6 个公网地址，不得含凭据。nature 可填 official（官方）、report（媒体）或 rumor（传闻）。instruments 可选。' },
    ],
  },
  prediction: {
    title: '预测市场',
    description: '指定研究报告默认跟踪的 Polymarket 二元市场。单个任务仍可选择其他市场。',
    fields: [
      { key: 'researchPolymarketCondition', label: '默认条件 ID', placeholder: '0x 开头的完整条件 ID', wide: true,
        hint: '使用 0x 加 64 位十六进制字符。' },
      { key: 'researchPolymarketAssociations', label: '市场与标的关联', type: 'json', wide: true,
        placeholder: '{"0x…":{"instruments":["CRYPTO:BTC-USD"],"reason":"以 BTC 价格结算","status":"confirmed"}}',
        hint: '以完整条件 ID 为键。status 填 confirmed（已确认）或 candidate（候选），可选填 topic。仅已确认且未截止的市场会关联到信号。' },
      { key: 'polymarketWebhookUrl', label: '行情提醒 Webhook', restart: true, wide: true,
        hint: '仅在真实 Polymarket 来源启用时发送行情摘要。填写一个获准接收通知的 HTTP(S) 地址。' },
    ],
  },
  notifications: {
    title: '通知渠道',
    description: '使用 Apprise 向已授权的渠道推送。多个地址用空格分隔，留空保留已有地址。保存后仅显示配置状态。',
    fields: [
      { key: 'researchNotificationUrls', label: '研究任务通知地址', wide: true,
        hint: '自动任务触发通知时发送研究信号和报告链接。' },
      { key: 'briefNotificationUrls', label: '单标的解读通知地址', wide: true,
        hint: '生成解读后发送完成提醒。' },
      { key: 'researchAppUrl', label: '报告访问地址', type: 'url', wide: true,
        hint: '填写接收者能打开的 Richman 网址，请勿添加查询参数或凭据。' },
    ],
  },
  research: {
    title: '研究与调度',
    description: '设置日常研究使用的基础关注列表。',
    fields: [
      { key: 'researchInstruments', label: '基础关注列表', placeholder: 'XNAS:MU,CRYPTO:BTC-USD', wide: true,
        hint: '用英文逗号分隔已注册的标的 ID，不可重复。留空恢复默认列表，单独添加的关注项会保留。' },
    ],
  },
};

function FieldEditor({ spec, field, draft, busy, invalid, onChange }: {
  spec: Field; field: IntegrationField; draft: string | null | undefined;
  busy: boolean; invalid: boolean; onChange: (value: string | null | undefined) => void;
}) {
  const { key, label, type, placeholder, hint, restart, wide } = spec;
  const locked = field.source === 'environment';
  const saved = field.source === 'settings';
  const clearing = draft === null;
  const id = `integration-${key}`;
  const input = {
    id, name: key, disabled: locked || busy, 'aria-invalid': invalid,
    'aria-describedby': `${id}-info`,
    value: draft === undefined ? field.value ?? '' : draft ?? '',
    onChange: (event: FormEvent<HTMLInputElement | HTMLSelectElement | HTMLTextAreaElement>) =>
      onChange(event.currentTarget.value),
  };
  const numeric = type === 'tokens' || type === 'seconds';
  return <div className="research-field integration-field" data-wide={wide}>
    <div className="integration-label">
      <label htmlFor={id}>{label}</label>
      {locked ? <span><LockKeyhole size={12} aria-hidden="true" />环境变量锁定</span> :
        saved ? <button type="button" className="text-link" disabled={busy} aria-label={`${clearing ? '撤销清除' : '清除'}${label}`}
          onClick={() => onChange(clearing ? undefined : null)}>
          {clearing ? '撤销清除' : field.secret ? '清除地址' : '恢复默认'}
        </button> : field.value && <span>默认</span>}
    </div>
    {type === 'switch' || type === 'derivatives' || type === 'claude-profile' ? <select {...input}>
      {type === 'derivatives' ? <><option value="">停用</option><option value="binance">Binance USDⓈ-M</option></> :
        type === 'claude-profile' ? <><option value="direct">Claude CLI</option><option value="local_gateway">本机网关</option></> :
        <>{clearing && <option value="">恢复默认</option>}<option value="1">开启</option><option value="0">关闭</option></>}
    </select> : type === 'json' && !field.secret ?
      <textarea {...input} rows={3} spellCheck={false} placeholder={locked ? '已在部署环境中配置' : placeholder} /> :
      <input {...input} type={field.secret ? 'password' : numeric ? 'number' : type === 'url' ? 'url' : 'text'}
        min={type === 'tokens' ? 1 : type === 'seconds' ? 0 : undefined} step={type === 'seconds' ? 'any' : undefined}
        autoComplete={field.secret ? 'new-password' : 'off'} spellCheck={false}
        placeholder={clearing ? '保存后清除' : locked ? '已在部署环境中配置' :
          field.secret ? saved ? '已配置，输入新地址可替换' : '尚未配置' : placeholder} />}
    <div id={`${id}-info`} className="integration-info">
      {hint && <p>{hint}</p>}
      {restart && <strong>重启后端后生效</strong>}
      {locked && <code>{field.env}</code>}
    </div>
  </div>;
}

function ModelHistory() {
  const refresh = usePageRefresh<ReportSummary[] | null>(null, (_, signal) => readModelHistory(signal), 60_000, 'models');
  const reports = refresh.data ?? [];
  const timeouts = reports.filter(item => item.modelDiagnostic?.status === 'timeout').length;
  const used = reports.filter(item => item.method === 'local_model').length;
  return <>
    {refresh.failed && <RefreshNotice subject="报告生成记录" refresh={refresh} />}
    {reports.length > 0 && <details className="integration-help model-history">
      <summary>最近 {reports.length} 份报告 · {used} 份采用模型{timeouts > 0 && ` · ${timeouts} 次超时`}</summary>
      {timeouts > 0 && <p className="research-note">请核对服务响应时间和请求超时。样例测试只发送一条模拟报价，正式报告包含更多材料。</p>}
      <ol className="research-list">{reports.map(report => <li className="research-list-item" key={report.id}>
        <Link className="text-link" to={reportPath(report.id)}>{periodLabel[report.period]} · <UtcTime value={report.createdAt} /></Link>
        <div>{report.modelDiagnostic?.model && <>{report.modelDiagnostic.model} · </>}
          {report.method === 'local_model' ? '采用模型研判' : '采用本地规则'}
          {report.modelDiagnostic && report.modelDiagnostic.status !== 'ok' && <> · {modelDiagnosticLabel(report.modelDiagnostic)}</>}
        </div>
      </li>)}</ol>
    </details>}
  </>;
}

export function IntegrationEditor({ section, integrations, settings }: {
  section: string; integrations: Integrations; settings: Settings;
}) {
  const group = groups[section];
  const [draft, setDraft] = useState<IntegrationEdit['changes']>({});
  const [invalid, setInvalid] = useState('');
  const [test, setTest] = useState<{ diagnostic: ModelDiagnostic; seconds: string } | null>(null);
  const [testing, setTesting] = useState(false);
  const task = useResearchAction();
  const { fields, revision } = integrations;
  const changes: IntegrationEdit['changes'] = {};
  for (const [key, value] of Object.entries(draft)) {
    const saved = fields[key];
    const trimmed = value?.trim() || null;
    if (saved.source === 'environment' || (saved.secret && value !== null && !trimmed)) continue;
    if (trimmed ? trimmed !== saved.value : saved.source === 'settings') changes[key] = trimmed;
  }
  const changeCount = Object.keys(changes).length;
  const dirty = changeCount > 0;
  const switchedOn = (key: string) => (draft[key] === undefined ? fields[key]?.value : draft[key]) === '1';

  function edit(key: string, value: string | null | undefined) {
    task.clearFeedback();
    setInvalid('');
    setTest(null);
    const next = { ...draft };
    if (value === undefined || value === (fields[key].value ?? '')) delete next[key];
    else next[key] = value;
    setDraft(next);
  }

  function save(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!dirty) return;
    const restart = group.fields.some(field => field.restart && field.key in changes);
    void task.execute(async () => {
      try {
        await saveIntegrations({ revision, changes });
      } catch (error) {
        if (error instanceof Error && error.message === 'integrations_changed') {
          await task.refresh();
        }
        if (error instanceof Error && error.message.startsWith('invalid_')) {
          const key = error.message.slice('invalid_'.length);
          if (key in fields) setInvalid(key);
          throw new Error('invalid_integration');
        }
        throw error;
      }
      setDraft({});
      await task.refresh();
    }, restart ? '配置已保存。标注需重启的项目将在后端重启后生效。' : '配置已保存。');
  }

  function testModel() {
    setTest(null);
    setTesting(true);
    void task.execute(async () => {
      try {
        const start = performance.now();
        const diagnostic = await writeResearch<ModelDiagnostic>('/settings/model-test');
        setTest({ diagnostic, seconds: ((performance.now() - start) / 1000).toFixed(2) });
      } finally {
        setTesting(false);
      }
    });
  }

  const badField = group.fields.find(field => field.key === invalid);
  const result = useRef<HTMLDivElement>(null);
  useEffect(() => {
    if (task.busy) return;
    if (badField && task.problem) {
      const field = document.getElementById(`integration-${badField.key}`);
      field?.focus({ preventScroll: true });
      field?.scrollIntoView({ block: 'center' });
    } else {
      result.current?.scrollIntoView({ block: 'nearest' });
    }
  }, [badField, task.busy, task.problem, task.message]);
  return <Panel title={group.title} action={
    section === 'models' ? <Link className="text-link" to="/settings?provider=local_model#api-credentials">管理模型凭据</Link> :
    section === 'research' ? <Link className="text-link" to="/settings?section=subscriptions">管理关注标的</Link> :
    section === 'notifications' ? <Link className="text-link" to="/settings?section=prediction">Polymarket 行情提醒</Link> :
      <Link className="text-link" to="/settings?section=sources">数据源优先级</Link>}>
    <p className="research-note">{group.description}</p>
    {section === 'features' && <>
      {settings.dataMode === 'demo' && <p className="research-note">本地样例只保存选择，不启动正式版的行情、预警和新闻采集。</p>}
      {settings.dataMode === 'live' && <p className="research-note">
        <Link className="text-link" to="/workspace/radar?view=feeds#aihot-feeds">预警采集与额度</Link> ·{' '}
        <Link className="text-link" to="/intelligence/news">正文归档进度</Link> ·{' '}
        <Link className="text-link" to="/alerts">管理价格提醒</Link>
      </p>}
    </>}
    {section === 'models' && <p className="research-note">
      {settings.localModel ? `当前研究模型 · ${settings.localModel}` : settings.modelConfigError
        ? <>配置无效，使用本地规则。请检查 <code>{settings.modelConfigError}</code>。</> : '当前使用本地规则。'}
    </p>}
    {(section === 'models' || section === 'features') && !dirty && <p className="research-note">
      <Link className="text-link" to="/agents#agent-automation">查看自主研究状态与多轮验收 →</Link>
    </p>}
    {section === 'models' && <ModelHistory />}
    {section === 'models' && settings.credentials.includes('local_model') && <Notice tone="warning">
      已保存自部署模型密钥。模型请求会将此密钥发送到所填地址。切换服务前，请先
      <Link className="text-link" to="/settings?provider=local_model#api-credentials">核对或清除密钥</Link>。
    </Notice>}
    {section === 'news' && <p className="research-note">在<Link className="text-link" to="/settings?section=features">功能开关</Link>启用新闻正文归档，前往<Link className="text-link" to="/intelligence/news">新闻档案</Link>检索、查阅版本和补采。官方订阅使用单独的主动预警额度，可查看
      <Link className="text-link" to="/workspace/radar?view=feeds#aihot-feeds">AIHOT 采集状态</Link>。</p>}
    {section === 'news' && fields.aihotQueries.source !== 'default'
      && !settings.configured.includes('AIHOT') && <Notice tone="warning">
        正式版请在<Link className="text-link" to="/settings?section=features">功能开关</Link>开启主动预警和 AIHOT 官方订阅，并将 AIHOT 加入标的新闻的来源顺序。
      </Notice>}
    {settings.dataMode === 'demo' && (section === 'notifications' || section === 'prediction') &&
      <p className="research-note">当前为样例模式，请勿填写真实通知地址或密钥。</p>}
    {section === 'notifications' && <details className="integration-help">
      <summary>查看 Apprise 地址格式</summary>
      <p>Telegram <code>tgram://BOT_TOKEN/CHAT_ID</code></p>
      <p>飞书 <code>feishu://WEBHOOK_TOKEN</code></p>
      <p>Discord <code>discord://WEBHOOK_ID/WEBHOOK_TOKEN</code></p>
      <p>也支持 Slack、邮件、JSON Webhook 等远程渠道。请勿使用本地文件或命令插件。</p>
    </details>}
    <form method="post" className="research-form integration-editor" onSubmit={save}>
      <div className="research-fields">
        {group.fields.map(spec => <FieldEditor key={spec.key} spec={spec} field={fields[spec.key]}
          draft={draft[spec.key]} invalid={invalid === spec.key} busy={task.busy} onChange={value => edit(spec.key, value)} />)}
      </div>
      {section === 'features' && switchedOn('aihotEnabled') && !switchedOn('radarEnabled') &&
        <Notice tone="warning" announce="polite">主动预警已关闭，AIHOT 官方订阅暂不采集。可保留当前选择，待开启主动预警后自动采集。</Notice>}
      <div className="research-actions" data-sticky={Boolean(dirty || task.message || task.problem || (task.busy && !testing))}>
        <button type="submit" className="research-primary" aria-busy={task.busy && !testing}
          disabled={task.busy || !dirty}>{task.busy && !testing ? '正在保存…' : '保存配置'}</button>
        {Object.keys(draft).length > 0 && <button type="button" className="secondary-button" disabled={task.busy}
          onClick={() => { setDraft({}); setInvalid(''); task.clearFeedback(); }}>撤销修改</button>}
        {section === 'models' && settings.localModel && <button className="secondary-button" type="button" aria-busy={testing}
          disabled={task.busy || dirty} onClick={testModel}>{testing ? '正在测试…' : '测试连接与输出'}</button>}
        {dirty && <span role="status" className="integration-dirty">{changeCount} 项修改未保存</span>}
        {(task.message || task.problem) && <div className="integration-result" ref={result}>
          <Feedback message={task.message} problem={badField ? `请检查「${badField.label}」。` : task.problem} />
          <button type="button" className="icon-control" aria-label="关闭配置提示" onClick={task.clearFeedback}>
            <X size={16} aria-hidden="true" />
          </button>
        </div>}
      </div>
      {test && <Notice tone={test.diagnostic.status === 'ok' ? 'success' : 'warning'} announce="polite">
        {modelDiagnosticLabel(test.diagnostic)}样例测试往返耗时 {test.seconds} 秒。
      </Notice>}
    </form>
  </Panel>;
}

const deployment = [
  ['RICHMAN_DATA_MODE', '行情数据模式（demo / live）'],
  ['RICHMAN_LOCAL_MODEL_TRUSTED_HOSTS', '额外受信任的模型主机名或 IP，用英文逗号分隔'],
  ['RICHMAN_RESEARCH_DB', '研究归档文件及关联凭据的存储位置'],
  ['RICHMAN_MASSIVE_CACHE', 'Massive 行情缓存文件'],
  ['RICHMAN_POLYMARKET_ALERTS_DB', 'Polymarket 提醒记录文件'],
  ['RICHMAN_CPI_LIVE_FILE', 'CPI 预期数据文件'],
  ['RICHMAN_CPI_LIVE_PROVIDER', 'CPI 预期数据提供方'],
  ['RICHMAN_CPI_LIVE_AUTHORIZED', 'CPI 数据使用授权'],
  ['RICHMAN_MCP_LOCAL_DATA', '允许只读 MCP 客户端访问真实归档'],
  ['RICHMAN_PORT', '本地访问端口及报告链接的默认端口'],
  ['RICHMAN_API_TARGET', 'Vite 的后端代理地址'],
];

const feedVariables = [
  ['RICHMAN_EQUITY_VENDORS', '美股日线'],
  ['RICHMAN_NEWS_VENDORS', '标的新闻'],
  ['RICHMAN_CRYPTO_VENDORS', '加密日线'],
  ['RICHMAN_FX_VENDORS', '美元汇率'],
  ['RICHMAN_MACRO_VENDORS', '宏观指标'],
  ['RICHMAN_FILINGS_VENDORS', '公司披露'],
  ['RICHMAN_PREDICTION_VENDORS', '预测市场'],
];

export function DeploymentReference({ integrations }: { integrations: Integrations }) {
  const [search, setSearch] = useState('');
  const query = search.trim().toLowerCase();
  const variables = [
    ...deployment.map(([env, label]) => ({ env, label, section: '' })),
    ...feedVariables.map(([env, label]) => ({ env, label, section: 'sources' })),
    ...Object.entries(groups).flatMap(([section, group]) => group.fields.map(({ key, label }) =>
      ({ env: integrations.fields[key].env, label, section }))).filter(item => item.env),
  ].filter(({ env, label }) => `${env} ${label}`.toLowerCase().includes(query));
  return <Panel title="部署环境">
    <p className="research-note">数据源、凭据、路径和额度等部署变量优先于页面设置。功能开关始终读取系统设置，不接受环境变量覆盖。</p>
    <SearchField aria-label="查找环境变量" value={search} onValueChange={setSearch} placeholder="搜索变量名或用途" />
    <dl className="settings-reference">
      {variables.map(({ env, label, section }) => <div key={env}>
        <dt><code>{env}</code></dt>
        <dd>{section ? <Link to={`/settings?section=${section}`} className="text-link">{label} ↗</Link> : label}</dd>
      </div>)}
    </dl>
    {!variables.length && <p className="research-muted" role="status">没有匹配的环境变量。</p>}
  </Panel>;
}
