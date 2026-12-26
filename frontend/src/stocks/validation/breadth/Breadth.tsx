import { lazy, Suspense } from 'react';
import type { ReactNode } from 'react';
import { Link, useSearchParams } from 'react-router';
import { FlaskConical } from 'lucide-react';
import { validatedChoice } from '../model';
import Results from './Results';
import { route, sections } from './model';
import type { PathRisk, Report, Row } from './model';
import raw from '../data/breadth/summary.json?raw';
import './breadth.css';

const study: Report = JSON.parse(raw);
const Failures = lazy(() => import('./Failures'));
const Factors = lazy(() => import('./Factors'));
const IwmReview = lazy(() => import('./IwmReview'));
const CurrentReview = lazy(() => import('./CurrentReview'));
const VolatilityReview = lazy(() => import('./VolatilityReview'));
const History = lazy(async () => {
  const archives = import.meta.glob<string>('../data/breadth/shorts-*.json', { query: '?raw', import: 'default' });
  const [{ default: Cases }, files, pathFile] = await Promise.all([
    import('./Cases'), Promise.all(Object.values(archives).map(load => load())), import('../data/breadth/paths.json?raw'),
  ]);
  const rows = files.flatMap(contents => JSON.parse(contents) as Row[]);
  const paths: Record<string, PathRisk> = JSON.parse(pathFile.default);
  return { default: () => <Cases data={rows} paths={paths} report={study} future={false} /> };
});
const Forward = lazy(async () => {
  const [{ default: Cases }, file] = await Promise.all([import('./Cases'), import('../data/breadth/snapshot.json?raw')]);
  const rows: Row[] = JSON.parse(file.default);
  return { default: () => <Cases data={rows} report={study} future /> };
});

export default function Breadth({ tabs }: { tabs: ReactNode }) {
  const [query] = useSearchParams();
  const panel = validatedChoice(query.get('panel'), sections, 'results');
  const { cover, audit } = study;
  const navigation = <>
    {tabs}
    <nav className="oos-switch br-switch" aria-label="等覆盖研究">
      {Object.entries(sections).map(([key, name]) =>
        <Link key={key} to={key === 'results' ? route : route + '&panel=' + key}
          aria-current={key === panel ? 'page' : undefined}>{name}</Link>)}
    </nav>
  </>;
  if (panel === 'replication') return <div className="br">
    <Suspense fallback={<p role="status">读取 IWM 公开持仓复核…</p>}>
      <IwmReview navigation={navigation} />
    </Suspense>
  </div>;
  if (panel === 'watch') return <div className="br">
    <Suspense fallback={<p role="status">读取封存研究清单…</p>}>
      <CurrentReview navigation={navigation} />
    </Suspense>
  </div>;
  if (panel === 'risk') return <div className="br">
    <Suspense fallback={<p role="status">读取波动与大幅盈亏…</p>}>
      <VolatilityReview navigation={navigation} />
    </Suspense>
  </div>;
  return <div className="br">
    <div className="oos-summary">
      <div>
        <div className="oos-kicker"><FlaskConical size={16} aria-hidden /> 等覆盖检验 · 历史小盘股 · 截至 {study.through}</div>
        <h2>{study.passed ? '通过本次检验' : '看空命中率未提高，扣费后落后双基准'}</h2>
        <p>新公司与旧样本无重叠，市场时期部分重合。固定规则一次检验，正式判断未切换。</p>
      </div>
      <div className="oos-stamp"><b>{cover.issuers}</b> 家可检验<span> / {cover.candidates} 家候选</span>
        <small>{audit.completeDates} / {study.allDays} 期结果完整 · {study.snapshotCount} 家待验证</small>
      </div>
    </div>
    {navigation}
    <Suspense fallback={<p role="status">加载相应研究记录…</p>}>
      {panel === 'failures' ? <Failures report={study} /> : panel === 'factors' ? <Factors report={study} /> :
        panel === 'cases' ? <History /> : panel === 'forward' ? <Forward /> : <Results report={study} />}
    </Suspense>
  </div>;
}
