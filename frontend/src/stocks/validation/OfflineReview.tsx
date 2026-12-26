import { useEffect, useState } from 'react';
import { createRoot } from 'react-dom/client';
import { HashRouter, Link, useSearchParams } from 'react-router';
import '../../styles.css';
import '../../shared/controls.css';
import '../../shared/surfaces.css';
import '../../shared/tabs.css';
import { ValidationContent } from './ValidationPage';

// A file:// friendly, read-only entry point. Only source links leave this document.
function OfflineReview() {
  const [search] = useSearchParams();
  const [light, setLight] = useState(() => window.matchMedia('(prefers-color-scheme: light)').matches);
  const scope = [search.get('tab'), search.get('panel'), search.get('view')].join('.');
  useEffect(() => { document.documentElement.dataset.theme = light ? 'light' : 'dark'; }, [light]);
  useEffect(() => { window.scrollTo(0, 0); }, [scope]);
  return <main className="offline">
    <div className="offline-bar">
      <Link to="?tab=breadth">Richman　/　多空判断验证</Link>
      <button className="secondary-button" type="button" onClick={() => setLight(!light)}>{light ? '深色' : '浅色'}</button>
    </div>
    <ValidationContent />
    <footer>本地只读研究归档 · 2026-12-24 · 公开数据　外部资料链接需要网络，图表、筛选和导出可离线使用。</footer>
  </main>;
}

if (!location.hash) location.hash = '/stocks/research/validation?tab=breadth';
createRoot(document.getElementById('root')!).render(<HashRouter><OfflineReview /></HashRouter>);
