import { lazy, Suspense } from 'react';
import { Link, useSearchParams } from 'react-router';
import { ArrowLeft, FlaskConical } from 'lucide-react';
import { PageHeading } from '../../shared/page-heading';
import { Transfer, replication } from './Transfer';
import { Results } from './Results';
import type { Study } from './model';
import { validatedChoice } from './model';
import raw from './data/report.json?raw';
import './validation.css';

const Samples = lazy(() => import('./Samples'));
const Breadth = lazy(() => import('./breadth/Breadth'));
const study: Study = JSON.parse(raw);
const tabs = { results: '验证结果', bears: '看空复盘', pool: '股票样本', external: '中盘股复核', breadth: '等覆盖检验' };
const base = '/stocks/research/validation';

export function ValidationPage() {
  return <>
    <PageHeading title="多空判断验证" leading={
      <Link className="icon-control" aria-label="返回综合判断" to="/stocks?view=judgment">
        <ArrowLeft size={18} aria-hidden />
      </Link>
    }>
      <Link className="secondary-button" to="/stocks?view=judgment">综合判断</Link>
    </PageHeading>
    <ValidationContent />
  </>;
}

export function ValidationContent() {
  const [query] = useSearchParams();
  const tab = validatedChoice(query.get('tab'), tabs, 'results');
  const mid = tab === 'external';
  const links = <nav aria-label="验证视图" className="oos-tabs">
    {Object.entries(tabs).map(([key, label]) => <Link key={key} to={key === 'results' ? base : '?tab=' + key}
      aria-current={tab === key ? 'page' : undefined}>{label}</Link>)}
  </nav>;
  return <div className="oos">
    {tab === 'breadth' ? <Suspense fallback={<p role="status">读取等覆盖检验…</p>}>
      <Breadth tabs={links} />
    </Suspense> : <>
      <div className="oos-summary">
        <div>
          <div className="oos-kicker"><FlaskConical size={16} aria-hidden />真实数据归档 · {study.through} 截止</div>
          <h2>{study.passed ? '通过本次样本外检验' : '尚无稳定跑赢基准的证据'}</h2>
          <p>原规则与实验模型独立对照。2022 年起的检验窗口不参与训练或调参，实验判断单独展示。</p>
        </div>
        <div className="oos-stamp">
          <b>{mid ? replication.fixed.full.issuers : study.full.issuers}</b> 家可检验
          <span> / {mid ? replication.pool : study.coverage.roster} 家候选</span>
          <small>{mid ? '与大盘股组无重叠 · 同一时期' : '其中 ' + (study.unseen?.issuers ?? 0) + ' 家属于训练前预留组'}</small>
        </div>
      </div>
      {links}
      {tab === 'results' ? <Results study={study} /> : tab === 'external' ? <Transfer study={study} /> :
        <Suspense fallback={<p role="status">读取归档明细…</p>}><Samples study={study} tab={tab} /></Suspense>}
    </>}
  </div>;
}
