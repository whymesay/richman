import { useSyncExternalStore } from 'react';
import { clearRecentPrices } from '../stocks/recentQuotes';
import { browserFlag } from './preferences';
import './quote-display.css';

const display = browserFlag('richman.dashboard.quotes', true, enabled => {
  if (!enabled) clearRecentPrices();
});

export function useQuoteDisplay() {
  return useSyncExternalStore(display.subscribe, display.snapshot);
}

export const setQuoteDisplay = display.set;

export function QuoteDisplayControl({ checked, onChange }: {
  checked: boolean; onChange: (next: boolean) => void;
}) {
  return <label className="preference-quotes">
    <span><strong>显示最新报价</strong>
      <small>同步更新行情、个股、数字资产、自选、筛选、持仓市值、浮动盈亏和净资产。报告、日线和历史快照保留原始数据。</small>
    </span>
    <input type="checkbox" aria-label="显示最新报价" role="switch" checked={checked}
      onChange={event => onChange(event.target.checked)} />
  </label>;
}

export function QuoteDisplaySetting() {
  const checked = useQuoteDisplay();
  return <section className="quote-display-setting" aria-label="本机行情显示">
    <QuoteDisplayControl checked={checked} onChange={setQuoteDisplay} />
    <p>此浏览器的所有标签页立即生效。后台采集按系统设置运行。</p>
  </section>;
}

export function QuoteDisplayNotice() {
  return <div className="quote-display-notice">
    <span>本浏览器已关闭最新报价，当前仅显示归档数据。</span>
    <button type="button" className="text-link" onClick={() => setQuoteDisplay(true)}>恢复最新报价</button>
  </div>;
}
