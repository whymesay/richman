import { useState } from 'react';
import { Calculator } from 'lucide-react';
import { statements, stress } from './cashScenario';
import type { RadarEvent } from './contract';

const format = (value: number) => (value / 1e8).toLocaleString('zh-CN', {
  minimumFractionDigits: 2, maximumFractionDigits: 2,
});
const pct = (value: number) => (value * 100).toFixed(1) + '%';

export function CashStress({ event }: { event: RadarEvent }) {
  const [drop, setDrop] = useState(20);
  const [extra, setExtra] = useState(10);
  const rows = statements(event);
  if (!rows) return null;
  const [base, prior] = rows;
  const state = stress(base, drop, extra);
  const previous = stress(prior, 0, 0);
  const original = stress(base, 0, 0);
  if (!state || !previous || !original) return null;
  const nv = event.cash?.principal != null;

  return <section className="signal-cash">
    <h3><Calculator size={16} aria-hidden />扩产后的现金余量</h3>
    <p>截至 {base.end} 的单季经营现金流为 {format(base.operating)} 亿美元，
      减去购置支出 {format(base.purchases)} 亿{nv && '及本金偿还 ' + format(base.principal) + ' 亿'}，
      余下 <strong>{format(base.free)} 亿美元</strong>。上年同期为 {format(prior.free)} 亿美元。</p>
    {original.conversion != null && <p>占本季净利润的 {pct(original.conversion)}
      {previous.conversion != null && '，上年同期为 ' + pct(previous.conversion)}。</p>}
    <details>
      <summary>模拟回款和扩产变化 · 仅本机</summary>
      <div>
        <label>经营现金流下降
          <select value={drop} onChange={e => setDrop(Number(e.target.value))}>
            {[0, 10, 20, 30, 50, 70].map(n => <option key={n} value={n}>{n}%</option>)}
          </select>
        </label>
        <label>购置支出增加
          <select value={extra} onChange={e => setExtra(Number(e.target.value))}>
            {[0, 10, 20, 30, 50, 100].map(n => <option key={n} value={n}>{n}%</option>)}
          </select>
        </label>
      </div>
      <p role="status">情景现金余量 <strong>{format(state.remaining)} 亿美元</strong>。
        {state.breakEven == null ? '在此支出水平下，原经营现金流已不足以覆盖支出。'
          : '在此支出水平下，经营现金流较原值下降 ' + pct(state.breakEven) + ' 时余量归零。'}</p>
      <p className="signal-caption">假设其他项目不变。{nv ? '含固定资产和无形资产支出，本金偿还固定。' :
        '使用购置固定资产支出总额，可能与发行人的调整后自由现金流不同。'}不含分红、回购与融资。此处仅做压力测试。</p>
    </details>
  </section>;
}
