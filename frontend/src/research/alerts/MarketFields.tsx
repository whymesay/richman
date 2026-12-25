import { useEffect, useState } from 'react';
import { Link } from 'react-router';
import { FixtureBadge } from '../../shared/display';
import { Notice } from '../../shared/surfaces';
import type { MarketSummary } from '../../prediction-markets/contract';
import { useTitles } from '../../prediction-markets/Translation';
import { readAlertMarkets } from './api';

export function MarketFields() {
  const [markets, setMarkets] = useState<MarketSummary[] | null>(null);
  const [failed, setFailed] = useState(false);
  const [attempt, setAttempt] = useState(0);
  const [condition, setCondition] = useState('');
  useEffect(() => {
    const controller = new AbortController();
    void readAlertMarkets(controller.signal).then((items) => {
      if (controller.signal.aborted) return;
      setMarkets(items.filter((item) => item.tradingStatus === 'open' &&
        (!item.marketEndUtc || Date.parse(item.marketEndUtc) > Date.now())));
    }).catch(() => {
      if (!controller.signal.aborted) setFailed(true);
    });
    return () => controller.abort();
  }, [attempt]);
  const { display } = useTitles(markets ?? []);
  const market = markets?.find((item) => item.conditionId === condition);
  return <>
    <label className="research-field"><span>预测合约</span>
      <select name="market" required value={condition} onChange={(event) => setCondition(event.currentTarget.value)}>
        <option value="">{failed ? '加载失败' : !markets ? '正在加载合约…' : markets.length ? '选择开放合约' : '暂无开放合约'}</option>
        {markets?.map((item) => <option key={item.conditionId} value={item.conditionId}>{display(item).question}</option>)}
      </select>
    </label>
    {failed && <Notice tone="error" announce="assertive">暂时无法读取合约。
      <button type="button" className="button-quiet" onClick={() => { setFailed(false); setAttempt(attempt + 1); }}>重试</button>
    </Notice>}
    {markets?.length === 0 && <Notice>当前来源没有可用的未到期合约。<Link to="/prediction-markets" className="text-link">查看预测市场</Link></Notice>}
    {market && <>
      <div className="research-meta">{market.source === 'demo' && <FixtureBadge />}{display(market).question}</div>
      <label className="research-field"><span>合约结果</span>
        <select name="outcome" required key={condition}>
          {market.outcomeLabels.map((label) => <option key={label}>{label}</option>)}
        </select>
      </label>
    </>}
  </>;
}
