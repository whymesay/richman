import { Link, useSearchParams } from 'react-router';
import { activityPath, marketListPath } from './contract';
import type { ActivityTab } from './contract';

const tabs = { trades: '大额交易', flow: '资金流向', history: '历史流向', wallets: '聪明钱', consensus: '共识信号', movers: '异动排行榜' } as const;

export function ActivityTabs({ active }: { active?: ActivityTab }) {
  const [params] = useSearchParams();
  return <nav className="activity-tabs" aria-label="预测市场视图">
    <Link to={marketListPath} aria-current={!active ? 'page' : undefined}>市场目录</Link>
    {(Object.keys(tabs) as ActivityTab[]).map(tab => {
      const next = new URLSearchParams({ tab });
      if (active && active !== 'consensus' && ['trades', 'flow', 'history'].includes(tab)) {
        if (active === 'history') next.set('minutes', '1440');
        for (const key of ['conditionId', 'minutes', 'minimum', 'wallet']) {
          const value = params.get(key);
          if (value) next.set(key, value);
        }
      }
      return <Link key={tab} to={activityPath + '?' + next} aria-current={active === tab ? 'page' : undefined}>{tabs[tab]}</Link>;
    })}
  </nav>;
}
